#!/usr/bin/env bash
set -Eeuo pipefail
umask 022
volume_id=${1:?volume id}
region=${2:?Bedrock region}
hours=${3:?maximum session hours}
name=${4:?hostname}
enable_ergo=${5:-false}
legacy_paid=${6:-false}
monthly_hours=${7:-60}
[[ "$legacy_paid" == "true" || "$legacy_paid" == "false" ]] || exit 1
[[ "$enable_ergo" == "true" || "$enable_ergo" == "false" ]] || exit 1
export DEBIAN_FRONTEND=noninteractive
exec > >(tee -a /var/log/dev-bootstrap.log) 2>&1
bootstrap_phase=initialization
recovery_mode=${CLOUDDEV_RECOVERY:-0}
bootstrap_exit() {
  local rc="$1" line="$2"
  if ((rc != 0)); then
    printf 'failed %s line %s exit %s\n' "$bootstrap_phase" "$line" "$rc" > /var/lib/dev-platform-failed
    printf 'Bootstrap failed: %s (line %s, exit %s)\n' "$bootstrap_phase" "$line" "$rc" >&2
  fi
}
trap 'bootstrap_exit "$?" "$LINENO"' EXIT
rm -f /var/lib/dev-platform-ready /var/lib/dev-platform-failed
if [[ "$recovery_mode" == 1 ]]; then
  [[ "$legacy_paid" == true && -f /var/lib/dev-runtime/usage.json ]] || { echo "Recovery requires the existing runtime ledger"; exit 1; }
  mountpoint -q /srv/dev || { echo "Recovery requires the existing mounted workspace"; exit 1; }
fi

bootstrap_phase=safety
echo "Bootstrap stage: safety"
# Start fixed session timer before installing anything; this is not idle detection.
cat >/etc/systemd/system/dev-autostop.service <<'UNIT'
[Unit]
Description=Stop EC2 after maximum session length
[Service]
Type=oneshot
ExecStart=/usr/sbin/shutdown -h +1 "Development session limit reached"
UNIT
cat >/etc/systemd/system/dev-autostop.timer <<UNIT
[Unit]
Description=Development session limit
[Timer]
OnBootSec=${hours}h
AccuracySec=1min
Unit=dev-autostop.service
[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now dev-autostop.timer

# The persistent meter starts before package installation. If its ledger is
# missing/corrupt after initialization, or the allowance is spent, stop EC2.
runtime_requires=""
if [[ "$legacy_paid" == "true" ]]; then
  install -d -o root -g root -m 0700 /var/lib/dev-runtime
  if ! python3 -I /usr/local/sbin/dev-runtime.py "$monthly_hours" --initialize; then
    systemctl --no-block poweroff
    exit 1
  fi
  cat >/etc/systemd/system/dev-runtime-stop.service <<'UNIT'
[Unit]
Description=Stop EC2 after monthly runtime guard failure
[Service]
Type=oneshot
ExecStart=/usr/bin/systemctl --no-block poweroff
UNIT
  cat >/etc/systemd/system/dev-runtime-check.service <<UNIT
[Unit]
Description=Check cumulative development runtime
OnFailure=dev-runtime-stop.service
Before=dev-opencode.service dev-code-server.service user@2000.service
[Service]
Type=oneshot
User=root
UMask=0077
ExecStart=/usr/bin/python3 -I /usr/local/sbin/dev-runtime.py $monthly_hours
UNIT
  cat >/etc/systemd/system/dev-runtime-check.timer <<'UNIT'
[Unit]
Description=Check monthly runtime every minute
[Timer]
OnBootSec=1s
OnUnitActiveSec=60s
AccuracySec=1s
Unit=dev-runtime-check.service
[Install]
WantedBy=timers.target
UNIT
  systemctl daemon-reload
  systemctl enable --now dev-runtime-check.timer
  systemctl start dev-runtime-check.service
  runtime_requires=$(printf 'Requires=dev-runtime-check.service\nAfter=dev-runtime-check.service')
fi

# SSM fallback normally preinstalled on Canonical EC2 images.
if ! systemctl list-unit-files | grep -E '(^|/)amazon-ssm-agent.service|snap.amazon-ssm-agent.amazon-ssm-agent.service' >/dev/null; then
  snap install amazon-ssm-agent --classic
fi
if systemctl list-unit-files | grep '^snap.amazon-ssm-agent.amazon-ssm-agent.service' >/dev/null; then
  systemctl enable --now snap.amazon-ssm-agent.amazon-ssm-agent.service
else
  systemctl enable --now amazon-ssm-agent.service
fi

bootstrap_phase=workspace
echo "Bootstrap stage: workspace"
# Wait for separate EBS attachment. Identify by serial, never a guessed disk name.
serial=${volume_id//-/}
device=""
for ((i=0; i<180; i++)); do
  device=$(lsblk -dnpo NAME,SERIAL | awk -v serial="$serial" '$2 == serial {print $1; exit}')
  [[ -b "$device" ]] && break
  sleep 5
done
[[ -b "$device" ]] || { echo "Workspace EBS volume not found" >&2; exit 1; }
if ! blkid -p "$device" >/dev/null 2>&1; then
  [[ "$recovery_mode" != 1 ]] || { echo "Recovery refuses to format any filesystem"; exit 1; }
  [[ -z "$(wipefs -n --noheadings -o TYPE "$device")" ]] || exit 1
  mkfs.ext4 -L dev-workspace "$device"
fi
[[ $(blkid -s TYPE -o value "$device") == ext4 ]] || { echo 'Unexpected filesystem'; exit 1; }
uuid=$(blkid -s UUID -o value "$device")
install -d -m 0755 /srv/dev
if ! grep -qE '[[:space:]]/srv/dev[[:space:]]' /etc/fstab; then
  printf 'UUID=%s /srv/dev ext4 defaults,nofail,x-systemd.device-timeout=30s 0 2\n' "$uuid" >> /etc/fstab
fi
systemctl daemon-reload
mountpoint -q /srv/dev || mount /srv/dev
[[ $(findmnt -n -o UUID /srv/dev) == "$uuid" ]] || exit 1
# Enlarge the ext4 filesystem safely after an approved EBS growth.
cat >/etc/systemd/system/dev-workspace-grow.service <<'GROW'
[Unit]
Description=Grow CloudDev workspace filesystem
RequiresMountsFor=/srv/dev
ConditionPathIsMountPoint=/srv/dev
Before=dev-opencode.service dev-code-server.service
[Service]
Type=oneshot
ExecStart=/bin/bash -c 'resize2fs "$(findmnt -n -o SOURCE /srv/dev)"'
[Install]
WantedBy=multi-user.target
GROW
systemctl daemon-reload
systemctl enable --now dev-workspace-grow.service

bootstrap_phase=base-tools
echo "Bootstrap stage: base-tools"
# Developer is unprivileged: no sudo and no rootful Docker socket access.
if ! id dev >/dev/null 2>&1; then
  useradd -u 2000 -U -m -d /srv/dev/home -s /bin/bash dev
fi
[[ $(id -u dev) == 2000 && $(getent passwd dev | cut -d: -f6) == /srv/dev/home ]] || exit 1
home=/srv/dev/home
install -d -o dev -g dev -m 0700 "$home" "$home/.config" "$home/.local" "$home/.local/bin" "$home/workspace" "$home/.aws"
run_dev() { runuser -u dev -- env HOME="$home" PATH="$home/.local/bin:$home/.opencode/bin:/usr/local/bin:/usr/bin:/bin" "$@"; }
apt-get update
apt-get install -y ca-certificates curl git gh jq tmux unzip python3 python3-venv python3-pip python3-boto3 build-essential dotnet-sdk-8.0 uidmap dbus-user-session slirp4netns fuse-overlayfs iptables openssh-client unattended-upgrades
# Never run an inbound OpenSSH service. Optional Tailscale SSH is configured
# after enrollment; emergency administration still uses SSM.
systemctl disable --now ssh.service ssh.socket 2>/dev/null || true
systemctl enable --now apt-daily-upgrade.timer

# Prevent non-root development processes, including rootless container network
# helpers, from using the metadata service even when Ergo access is enabled.
# SSM and other trusted root processes retain IMDSv2 access.
cat >/usr/local/sbin/dev-imds-guard <<'GUARD'
#!/usr/bin/env bash
set -euo pipefail
rule=(-d 169.254.169.254/32 -m owner ! --uid-owner 0 -j REJECT)
iptables -C OUTPUT "${rule[@]}" 2>/dev/null || iptables -I OUTPUT 1 "${rule[@]}"
GUARD
chmod 0700 /usr/local/sbin/dev-imds-guard
cat >/etc/systemd/system/dev-imds-guard.service <<UNIT
[Unit]
Description=Restrict EC2 metadata access for development processes
Before=user@2000.service dev-opencode.service dev-code-server.service
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/dev-imds-guard
RemainAfterExit=yes
[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now dev-imds-guard.service

bootstrap_phase=docker
echo "Bootstrap stage: docker"
# Official signed Docker apt repository. Use rootless Docker.
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
cat >/etc/apt/sources.list.d/docker.sources <<'APT'
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: noble
Components: stable
Architectures: amd64
Signed-By: /etc/apt/keyrings/docker.asc
APT
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin docker-ce-rootless-extras
systemctl disable --now docker.service docker.socket containerd.service
install -d /etc/systemd/system/user@2000.service.d
cat >/etc/systemd/system/user@2000.service.d/workspace.conf <<UNIT
[Unit]
$runtime_requires
RequiresMountsFor=/srv/dev
Requires=dev-imds-guard.service
After=dev-imds-guard.service
ConditionPathIsMountPoint=/srv/dev
UNIT
systemctl daemon-reload
loginctl enable-linger dev
systemctl start user@2000.service
if [[ "$recovery_mode" != 1 ]] || ! run_dev env XDG_RUNTIME_DIR=/run/user/2000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/2000/bus systemctl --user is-active --quiet docker.service; then
  run_dev env XDG_RUNTIME_DIR=/run/user/2000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/2000/bus dockerd-rootless-setuptool.sh install
fi
run_dev env XDG_RUNTIME_DIR=/run/user/2000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/2000/bus systemctl --user enable --now docker.service
cat >/etc/profile.d/dev-platform.sh <<'PROFILE'
if [ "$(id -un)" = dev ]; then
  export PATH="$HOME/.local/bin:$HOME/.opencode/bin:$PATH"
  export DOCKER_HOST=unix:///run/user/2000/docker.sock
  export AWS_EC2_METADATA_DISABLED=true
fi
PROFILE

bootstrap_phase=tailscale
echo "Bootstrap stage: tailscale"
# Tailscale enrollment deliberately interactive; no auth key in Terraform state.
curl -fsSL https://tailscale.com/install.sh -o /tmp/dev-tailscale-install.sh
bash /tmp/dev-tailscale-install.sh
rm -f /tmp/dev-tailscale-install.sh
systemctl enable --now tailscaled
hostnamectl set-hostname "$name"

bootstrap_phase=opencode
echo "Bootstrap stage: opencode"
# Reviewed tool versions. OS security updates and signed apt repositories
# stay enabled; bump these only after testing the replacement.
opencode_version=2.6.7
code_server_version=4.151.0
opencode_version_matches() {
  local expected="$1" actual
  # OpenCode v2 prefixes its version with the program name and "v".
  # Strip only terminal SGR styling, then match the entire pinned version.
  actual=$(printf '%s' "$2" | sed -E $'s/\x1b\\[[0-9;]*m//g')
  case "$actual" in
    "$expected"|"v$expected"|"opencode $expected"|"opencode v$expected") return 0 ;;
    *) printf 'Expected OpenCode %s; got %q\n' "$expected" "$actual" >&2; return 1 ;;
  esac
}
if [[ "$recovery_mode" != 1 ]] || ! existing_opencode=$(run_dev bash -c 'command -v opencode') || ! existing_version=$(run_dev env NO_COLOR=1 TERM=dumb "$existing_opencode" --version) || ! opencode_version_matches "$opencode_version" "$existing_version"; then
  run_dev bash -c 'curl -fsSL https://opencode.ai/v2/install -o "$HOME/.local/install-opencode.sh" && bash "$HOME/.local/install-opencode.sh" --version "$1" --no-modify-path && rm "$HOME/.local/install-opencode.sh"' _ "$opencode_version"
fi
opencode=$(run_dev bash -c 'command -v opencode') || { echo "OpenCode executable not found" >&2; exit 1; }
[[ -x "$opencode" ]] || { echo "OpenCode executable is not executable" >&2; exit 1; }
actual_opencode=$(run_dev env NO_COLOR=1 TERM=dumb "$opencode" --version)
opencode_version_matches "$opencode_version" "$actual_opencode"
echo "Verified OpenCode $opencode_version"
bootstrap_phase=code-server
echo "Bootstrap stage: code-server"
# On Ubuntu the reviewed installer installs a Debian package. Verify its exact
# installed package version rather than the human-oriented CLI banner.
code_server_package_matches() {
  [[ "$(dpkg-query -W -f='${Status} ${Version}' code-server 2>/dev/null)" == "install ok installed $1" ]]
}
if [[ "$recovery_mode" != 1 ]] || ! code_server_package_matches "$code_server_version"; then
  curl -fsSL https://code-server.dev/install.sh -o /tmp/dev-code-server-install.sh
  HOME=/root bash /tmp/dev-code-server-install.sh --version "$code_server_version"
  rm -f /tmp/dev-code-server-install.sh
fi
code_server_package_matches "$code_server_version" || { echo "Expected installed code-server package $code_server_version" >&2; exit 1; }
code_server=/usr/bin/code-server
[[ -x "$code_server" ]] || { echo "Missing code-server executable" >&2; exit 1; }
HOME=/root NO_COLOR=1 TERM=dumb "$code_server" --version
echo "Verified code-server package $code_server_version"

bootstrap_phase=ergo
echo "Bootstrap stage: ergo"
# Ergo's official OpenAI-compatible API. Do not expose the EC2 role to dev.
# The root-owned token service signs a short-lived Bedrock-only API key
# (IMDSv2 credentials never leave root). Never put it in the dev home or state.
ergo_unit_requires=""
ergo_env=""
if [[ "$enable_ergo" == "true" ]]; then
  install -d -o root -g root -m 0700 /opt/dev-ergo-token
  python3 -m venv /opt/dev-ergo-token
  /opt/dev-ergo-token/bin/python -m pip install --isolated --disable-pip-version-check --index-url https://pypi.org/simple --only-binary=:all: 'aws-bedrock-token-generator==1.1.0'
  [[ -f /usr/local/sbin/dev-ergo-token.py && ! -L /usr/local/sbin/dev-ergo-token.py ]] || exit 1
  chmod 0700 /usr/local/sbin/dev-ergo-token.py
  cat >/etc/systemd/system/dev-ergo-token.service <<UNIT
[Unit]
Description=Generate short-lived Ergo Bedrock bearer token
After=network-online.target dev-imds-guard.service
Wants=network-online.target
Requires=dev-imds-guard.service
Before=dev-opencode.service
[Service]
Type=oneshot
User=root
Group=root
UMask=0077
Environment=HOME=/root
Environment=AWS_REGION=$region
ExecStart=/opt/dev-ergo-token/bin/python -I /usr/local/sbin/dev-ergo-token.py $region
RemainAfterExit=yes
UNIT
  # Ergo uses Bedrock implicit prompt caching on this endpoint: do not add
  # unsupported cache flags or warm the cache with billable bootstrap requests.
  # Model costs below are USD per million tokens, for OpenCode estimates only.
  # Write as dev, not root, so a developer-controlled symlink cannot replace
  # system files. Avoid overwriting an existing user configuration.
  run_dev install -d -m 0700 "$home/.config/opencode"
  if [[ ! -e "$home/.config/opencode/opencode.json" ]]; then
    run_dev tee "$home/.config/opencode/opencode.json" >/dev/null <<JSON
{
  "\$schema": "https://opencode.ai/config.json",
  "autoupdate": false,
  "provider": {
    "bedrock-runtime": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "Amazon Bedrock",
      "options": {
        "baseURL": "https://bedrock-runtime.$region.amazonaws.com/openai/v1",
        "apiKey": "{env:AWS_BEARER_TOKEN_BEDROCK}"
      },
      "models": {
        "global.amazon.ergo-1.0": {
          "name": "Ergo 1.0",
          "limit": { "context": 128000, "output": 8192 },
          "cost": { "input": 1, "output": 3, "cache_read": 0.03, "cache_write": 1.25 },
          "options": { "reasoningEffort": "medium" }
        }
      }
    }
  },
  "model": "bedrock-runtime/global.amazon.ergo-1.0"
}
JSON
    run_dev chmod 0600 "$home/.config/opencode/opencode.json"
  else
    echo "Existing OpenCode configuration preserved; verify its model using docs/ergo.md"
  fi
  ergo_unit_requires=$(printf 'Requires=dev-ergo-token.service\nAfter=dev-ergo-token.service')
  ergo_env="EnvironmentFile=/run/dev-ergo/token.env"
else
  run_dev install -d -m 0700 "$home/.config/opencode"
  if [[ ! -e "$home/.config/opencode/opencode.json" ]]; then
    run_dev tee "$home/.config/opencode/opencode.json" >/dev/null <<'JSON'
{"$schema":"https://opencode.ai/config.json","autoupdate":false}
JSON
    run_dev chmod 0600 "$home/.config/opencode/opencode.json"
  fi
fi

bootstrap_phase=services
echo "Bootstrap stage: services"
# Separate generated credentials; never print them to bootstrap logs.
install -d -o dev -g dev -m 0700 "$home/.config/dev-platform"
if [[ ! -f "$home/.config/dev-platform/web.env" ]]; then
  run_dev bash -c 'umask 077; p=$(openssl rand -hex 24); printf "OPENCODE_PASSWORD=%s\nOPENCODE_SERVER_PASSWORD=%s\nPASSWORD=%s\n" "$p" "$p" "$(openssl rand -hex 24)" > "$HOME/.config/dev-platform/web.env"'
fi
install -d -o root -g root -m 0755 /opt/clouddev2 /opt/clouddev2/versions
ln -sfn "$opencode" /opt/clouddev2/opencode-current
ln -sfn "$code_server" /opt/clouddev2/code-server-current
cat >/etc/systemd/system/dev-opencode.service <<UNIT
[Unit]
Description=Private OpenCode server
$runtime_requires
$ergo_unit_requires
After=network-online.target
Wants=network-online.target
Requires=dev-imds-guard.service
After=dev-imds-guard.service
RequiresMountsFor=/srv/dev
ConditionPathIsMountPoint=/srv/dev
[Service]
Type=simple
User=dev
Group=dev
WorkingDirectory=$home/workspace
Environment=HOME=$home
Environment=PATH=$home/.local/bin:$home/.opencode/bin:/usr/local/bin:/usr/bin:/bin
Environment=AWS_EC2_METADATA_DISABLED=true
Environment=AWS_REGION=$region
Environment=AWS_DEFAULT_REGION=$region
Environment=DOCKER_HOST=unix:///run/user/2000/docker.sock
EnvironmentFile=$home/.config/dev-platform/web.env
$ergo_env
ExecStart=/opt/clouddev2/opencode-current serve --hostname 127.0.0.1 --port 4096
Restart=on-failure
RestartSec=5
[Install]
WantedBy=multi-user.target
UNIT
cat >/etc/systemd/system/dev-code-server.service <<UNIT
[Unit]
Description=Private VS Code browser server
$runtime_requires
After=network-online.target
Wants=network-online.target
Requires=dev-imds-guard.service
After=dev-imds-guard.service
RequiresMountsFor=/srv/dev
ConditionPathIsMountPoint=/srv/dev
[Service]
Type=simple
User=dev
Group=dev
Environment=HOME=$home
Environment=PATH=$home/.local/bin:$home/.opencode/bin:/usr/local/bin:/usr/bin:/bin
Environment=AWS_EC2_METADATA_DISABLED=true
Environment=AWS_REGION=$region
Environment=DOCKER_HOST=unix:///run/user/2000/docker.sock
EnvironmentFile=$home/.config/dev-platform/web.env
ExecStart=/opt/clouddev2/code-server-current --bind-addr 127.0.0.1:8080 --auth password $home/workspace
Restart=on-failure
RestartSec=5
[Install]
WantedBy=multi-user.target
UNIT
install -o root -g root -m 0644 /usr/local/sbin/dev-files.py /opt/clouddev2/files.py
cat >/etc/systemd/system/dev-files.service <<UNIT
[Unit]
Description=Private CloudDev workspace files
RequiresMountsFor=/srv/dev
ConditionPathIsMountPoint=/srv/dev
After=dev-imds-guard.service
Requires=dev-imds-guard.service
[Service]
User=dev
Group=dev
EnvironmentFile=$home/.config/dev-platform/web.env
ExecStart=/usr/bin/python3 -I /opt/clouddev2/files.py
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=$home/workspace
Restart=on-failure
[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now dev-opencode.service dev-code-server.service dev-files.service
for port in 4096 8080 8090; do
  healthy=false
  for ((i=0; i<30; i++)); do
    if curl -s --max-time 2 -o /dev/null "http://127.0.0.1:$port/"; then healthy=true; break; fi
    sleep 2
  done
  [[ "$healthy" == true ]] || { echo "Local service port $port did not respond" >&2; exit 1; }
done
systemctl is-active --quiet dev-opencode.service
systemctl is-active --quiet dev-code-server.service
touch /var/lib/dev-platform-ready
rm -f /var/lib/dev-platform-failed
echo 'Bootstrap finished. Enroll Tailscale via SSM; see README.'
