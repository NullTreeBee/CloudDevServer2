"""Apply only a fixed, validated optional-service policy. Retain files and credentials."""
import base64
import hashlib
import fcntl
import os
import pwd
import stat
import socket
import tempfile
import time


def feature_atomic(value, path=None):
    path=path or POLICY
    path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as out:
            os.fchmod(out.fileno(), 0o644)
            json.dump(value, out, sort_keys=True, separators=(",", ":"))
        os.replace(name, path)
    finally:
        if os.path.exists(name): os.unlink(name)


def feature_active(unit):
    return subprocess.run(["systemctl", "is-active", "--quiet", unit], timeout=10).returncode == 0


def feature_busy():
    if not feature_active("dev-files.service"):
        return False
    # Legacy Files has no hub tasks. Once the hub is installed, refuse a
    # disruptive restart if its heartbeat is missing, stale or busy.
    if not Path("/etc/systemd/system/dev-files.service.d/50-hub.conf").exists():
        return False
    try:
        fd = os.open("/srv/dev/home/.local/share/clouddev2/hub/activity.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != pwd.getpwnam("dev").pw_uid or info.st_size > 4096:
                return True
            data = json.loads(stream.read(4096))
        return not 0 <= time.time() - data["at"] <= 60 or bool(data["agents"] or data["previews"] or data["git_busy"])
    except (OSError, ValueError, TypeError, KeyError):
        return True


def feature_units(value):
    flags = effective(value)
    units = {
        "dev-opencode.service": flags["opencode"],
        "dev-code-server.service": flags["vscode"],
        "dev-files.service": flags["files"] or flags["hub"],
    }
    for unit in ("clouddev-ai.service", "clouddev-ai-token.timer"):
        if Path("/etc/systemd/system", unit).is_file():
            enabled = flags["managed_ai"]
            if unit.endswith(".timer") and enabled:
                try: enabled = "bedrock" in json.loads(Path("/etc/clouddev2-ai/gateway.json").read_text())["config"]["providers"]
                except (OSError, ValueError, KeyError, TypeError): enabled = False
            units[unit] = enabled
    return units


DOCKER_SERVICE=("runuser","-u","dev","--","env","HOME=/srv/dev/home","XDG_RUNTIME_DIR=/run/user/2000",
                "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/2000/bus","systemctl","--user")

def feature_docker(enabled):
    feature_command(*DOCKER_SERVICE,"enable" if enabled else "disable","--now","docker.service")
    status=subprocess.run([*DOCKER_SERVICE,"is-active","--quiet","docker.service"],timeout=10).returncode
    if status!=(0 if enabled else 3):raise ValueError("Rootless Docker service did not reconcile")

def feature_services(value, restart_hub=False):
    feature_docker(effective(value)["docker"])
    units = feature_units(value)
    # Stop disabled units before restoring enabled ones. No SSH, tailscaled,
    # runtime guard, SSM, security or user files are changed.
    for unit, enabled in units.items():
        if not enabled:
            feature_command("systemctl", "disable", "--now", unit)
            if feature_active(unit): raise ValueError("Service still active")
    if "clouddev-ai-token.timer" in units and not units["clouddev-ai-token.timer"]:
        feature_command("systemctl","stop","clouddev-ai-token.service")
        Path("/run/clouddev2-ai/bedrock-token").unlink(missing_ok=True)
    for unit, enabled in units.items():
        if enabled:
            if unit == "clouddev-ai-token.timer" and not feature_active(unit):
                feature_command("systemctl","start","clouddev-ai-token.service")
            feature_command("systemctl", "enable", "--now", unit)
            if unit == "dev-files.service" and restart_hub:
                feature_command("systemctl", "restart", unit)
            if not feature_active(unit): raise ValueError("Service did not start")


def feature_listeners(value):
    ports={target for target in routes(value).values() if target is not None}
    if feature_units(value).get("clouddev-ai.service"):ports.add(8091)
    deadline=time.monotonic()+25
    for port in sorted(ports):
        while True:
            try:
                with socket.create_connection(("127.0.0.1",port),timeout=1):pass
                break
            except OSError:
                if time.monotonic()>=deadline:raise ValueError("Enabled local listener not ready")
                time.sleep(0.5)


def apply_features(value):
    value = validate_features(value)
    if os.geteuid() != 0 or not Path("/var/lib/dev-platform-ready").is_file():
        raise ValueError("Workspace not ready")
    feature_command("mountpoint", "-q", "/srv/dev")
    old = read_policy()
    applied_path=POLICY.with_name("features-applied.json")
    try:previous_verified=validate_features(json.loads(applied_path.read_text()))
    except (FileNotFoundError,ValueError):previous_verified=None
    # Any hub-specific change can interrupt a turn or preview. Refuse rather
    # than kill a managed task; the operator can stop it and retry.
    hub_keys = ("hub", "files", "projects", "codex", "previews", "github_login", "max_parallel_agents", "cost_insights", "vscode", "docker")
    restart = any(old[k] != value[k] for k in hub_keys)
    # If SSM was interrupted after writing policy but before restarting the
    # listener, a replay must not mistake the policy file for applied state.
    if POLICY.exists() and (previous_verified is None or any(previous_verified[k]!=value[k] for k in hub_keys)):
        restart=True
    if restart and feature_busy(): raise ValueError("Development Hub is busy or its activity is unknown")
    try:
        feature_atomic(value)
        feature_services(value, restart)
        feature_listeners(value)
        feature_routes(value)
        feature_atomic(value,applied_path)
    except Exception:
        # Best effort restoration. Caller never records a successful application
        # unless all service and private-route operations completed.
        try:
            previous=previous_verified or old
            feature_atomic(previous)
            feature_services(previous, restart)
            feature_listeners(previous)
            feature_routes(previous)
            feature_atomic(previous,applied_path)
        except Exception:
            pass
        raise
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


if __name__ == "__main__":
    try:
        encoded = os.environ["SSM_Settings"]
        if len(encoded)>4096: raise ValueError("Settings too large")
        with open("/run/clouddev2-features.lock","a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            print("features " + apply_features(json.loads(base64.b64decode(encoded, validate=True))))
    except Exception:
        print("Feature application failed or hub busy; review service health and retry")
        raise SystemExit(1)
