# Phone-first installation preview

The installer is generated locally from reviewed source; currently no live
AWS validation has been run. Use only an isolated V2 test installation, with
an explicit spending limit and authorization. It does not modify V1.

## One-time setup

1. Download `clouddev2-bootstrap.json` from the project's reviewed immutable
   GitHub Release to the phone's Files app. The source-generated preview in
   `installer/` can install a sandbox, but intentionally has signed updates
   disabled until a publisher key is pinned.
2. Sign in to AWS in Safari, open CloudFormation and choose the desired region
   (the initial intended target is Europe (London), eu-west-2).
3. Create stack → with new resources → Upload a template file → choose the JSON
   from Files. The template is larger than the inline TemplateBody limit;
   CloudFormation's upload flow can use an S3 template object.
4. Use a distinct stack name, e.g. `clouddev2-test`, and enter your invitation
   and cost-alert email. Leave AllowBedrock enabled if you want optional AWS
   model access (no inference is called just by installing). Turn it off if
   you only want external providers. Installation ID, Ubuntu 24.04 x64 AMI
   are selected automatically. The published installer already pins the trusted
   publisher public key; no AWS signing key or key parameter is needed.
5. Review all IAM capabilities, resource creation and estimated costs before
   submitting. This creates persistent billable EBS storage, a DynamoDB table,
   small private release staging bucket and other serverless services even before creating EC2.
   AWS Budgets emails are alerts, not hard spending caps.
6. Wait for CREATE_COMPLETE. Open Outputs → ControllerURL. Complete the Cognito
   invitation, temporary password change and authenticator-app MFA enrollment.
   Safari → Share → Add to Home Screen. No AWS keys or passwords are entered
   into the controller.

## Workspace

Open Settings to configure optional features, review costs, copy connection
addresses and choose compute/storage/provider settings. See [Settings and cost-conscious operation](settings-and-costs.md). Review the plan and approve it. Choose Install,
approve and leave the controller open or close it; the scheduled runner
continues. Bootstrap normally takes several minutes. The instance is not
accessible until private enrollment.

In the Tailscale admin console create a separate `tag:clouddev2-server` and
narrow grants allowing your account to reach TCP 22 and 8445–8451 on that tag.
Configure Tailscale SSH rules for the intended local user `dev`, not root or
an unrestricted group. Enable MagicDNS and HTTPS certificates if required.
Generate a short-lived, one-use, tagged auth key. Enter it directly in the
controller's Workspace enrollment form, never in chat or source control.
The key is sent over HTTPS to SSM SecureString, retrieved only by the host's
fixed enrollment task and removed after use. Revoke unused keys if pairing
fails. Do not enable Tailscale Funnel.

After pairing, Development Hub, OpenCode, VS Code and Files private links appear if installed. The host generates
independent tool passwords; use Shellfish or another private SSH client
(hostname shown in the controller, port 22, user dev), then read
`~/.config/dev-platform/web.env` in the terminal. Do not share these values.
The Files browser (port 8447) uses username dev and OPENCODE_PASSWORD;
it is restricted to the workspace directory, with downloads, folder creation,
uploads up to 32 MiB without overwrite, and individual file deletion. For
rename, large transfers, recursive operations or browsing other user-owned
directories, use Shellfish/SFTP where supported by your tailnet. No passwords
are exposed by the management API. Run a health check from Workspace to see
service activity and root/workspace disk utilisation. GitHub CLI is installed on the development host but login is
optional and unrelated to provisioning.

This build supports instance-type, budget and grow-only workspace sizing
changes while stopped. Some bootstrap-time settings need compute teardown
followed by a fresh install. The monthly runtime ledger survives compute
destruction. Budgets and AWS telemetry may be delayed.

## Mobile development

See [Development Hub](development-hub.md) for Git, isolated worktrees, Codex browser sign-in and approvals, four private previews, idle/cost controls and optional SNS completion email. Existing V2 installations require the reviewed new template update once to introduce the new fixed SSM documents and permissions.

## Backups and recovery

Stop compute before requesting a consistent snapshot. Optional scheduled backups are disabled by default; set an interval of at least 24 hours and a snapshot-count pause limit in Settings. The scheduler only snapshots a stopped workspace and never deletes old snapshots or starts an instance. Existing snapshots remain billable. Emergency stop queues a stop during an active provisioning or power operation; it takes effect on the next runner tick. Destroy compute takes
a required snapshot, detaches the workspace disk and retains the controller,
database, budget settings and workspace disk. Root-disk content outside the
workspace is lost. Restore requires no existing compute, creates a new
encrypted data volume from a known snapshot, and leaves the previous volume
and snapshots in AWS. Retained resources remain billable. Review and explicitly
approve deletion of a listed backup or retained disk from Maintenance
when you no longer need it; the active data disk cannot be selected.

If a runner fails, view its job/status and the separate V2 CloudWatch logs.
Do not delete V1 resources or retry an ambiguous installation by hand. The
built-in controller is always available at `/recovery` for rollback of a
bad signed UI release or rollback of a prior backend Lambda version. The recovery API is separate from the updatable API alias. Full removal of the management stack and retained
resources is deliberately a separate AWS console recovery action.

## Codex from a phone

After core workspace bootstrap the controller attempts optional Codex CLI setup
using the official Linux x64 full package for version 0.180.0. The SHA-256 is
pinned to the official OpenAI release asset; the separate fixed SSM task runs
the installer as dev, not root. A failed download does not stop installation
of the rest of the workspace. Retry from **Workspace → Codex**.
The pinned package uses the upstream standalone layout, including its helper
binaries. The persistent home keeps verified versions and CLI history on
the encrypted workspace disk. Backups may contain cached access tokens;
keep snapshots private and revoke credentials if a disk is exposed.

In ChatGPT security settings, enable device-code login if available. In
Shellfish or the VS Code terminal as dev run:

```sh
codex login --device-auth
```

Complete the official OpenAI authorization page on your phone. Never share a
device or pairing code, access token or auth.json. ChatGPT subscription usage
and separately billed API usage are distinct. Start a reconnectable terminal:

```sh
tmux new -As clouddev -c "$HOME/workspace"
codex
```

Detach with Ctrl+B then D and reconnect to the same named tmux session.
After EC2 stops or reboots the process ends; run `codex resume --last` to resume a
persisted conversation. Use the Codex sandbox and review command approvals;
do not use unrestricted permissions. GitHub credentials are optional.

OpenAI's [CLI reference](https://learn.chatgpt.com/docs/developer-commands)
documents experimental remote-control management. You can opt in privately
after authenticating, try `codex remote-control start` and then
`codex remote-control pair`. If the native ChatGPT app offers a compatible
manual-pairing field, enter the short-lived code there; do not send it through
the controller or chat. Stop the feature with `codex remote-control stop`.
This project does not automatically enable remote control or expose a port.
The [current general mobile setup guide](https://learn.chatgpt.com/docs/remote-connections)
still describes Mac/Windows hosts; headless Linux-to-phone pairing is
experimental and has not been validated on a live instance.

The **Overview** shows an estimated time until the earliest runtime limit or
scheduled stop. Choose a 15/30/60/120 minute shutdown from the phone, or cancel
it. The scheduled runner applies the stop on a reconciliation tick even when
the controller is closed. This never extends the hard limits and will
interrupt running work. Diagnostics refresh while running (RAM, load, disks
and service health) and show when the last report arrived. The private file
browser can filter the current folder, copy its path, and open it in VS Code
through the existing private Tailscale origin.

## AI providers — no laptop or GitHub required

With a running workspace, open **AI → Connect or edit provider**. Choose
Amazon Bedrock, Google Gemini, OpenAI, Anthropic, OpenRouter, Mistral or
DeepSeek. For external providers obtain a restricted API key from that
provider's own portal, enter it privately in the controller, then review and
approve. Never paste it into chat or commit it. Bedrock uses the scoped
instance signing role and a short-lived bearer token; do not enter AWS keys.

Connect with an empty model list if unsure, then tap **Discover models**,
choose the desired model ID, check its context and output limits, and review
the changes. A provider's list can include models that do not support
Chat Completions or coding tool calls; select a compatible model. Choose the
default model in AI. The fixed localhost gateway talks to the provider's
OpenAI-compatible API using the selected model and protected credential.
The public OpenCode config contains only a local placeholder key; user-added
direct provider logins are outside this gateway's controls. Disconnecting a
provider removes its managed key, but does not revoke it at the provider.

The AI page sets simultaneous requests, requests per minute and conservative
reserved tokens per minute. Upstream 429 responses trigger a temporary
cooldown. These are local request limits, not agent task counts, precise
provider quotas or hard spending caps. The controller refreshes gateway
usage while the workspace is running. Token totals are based on reported
usage, may omit requests without usage fields, and local history can be lost
on compute replacement. AWS Budgets are account-level alerts; external
providers bill separately. Configure their own provider-side limits as well.
No automatic cross-provider fallback is enabled.

## Signed software and infrastructure releases

GitHub Releases is the distribution channel, not a runtime dependency. The
publisher generates one RSA-3072/4096 signing identity and safeguards the
private key outside the development workspace. The release builder embeds only
the public key in the installation template and signs versioned package
manifests. There is no dedicated KMS key or AWS publisher IAM policy.

**One-time publisher preparation** (not required per installation):

1. Enable release immutability in the repository's GitHub settings.
2. Provision a publisher RSA private key in a trusted environment, not a
   workspace or agent-writable checkout. For the optional manual Actions
   workflow, save the PEM as the protected repository secret
   `CLOUDDEV2_RELEASE_SIGNING_KEY`. Do not print or commit it. Restrict write
   and workflow access to trusted publishers; protect main if available.
3. Run **Prepare signed release** on main from the phone with the chosen
   semantic version. It tests the source, generates the signed assets and
   matching installer, then creates a *draft* GitHub Release with a fixed
   tag. Review and publish it with immutability enabled. It does not deploy AWS.
   If publication preparation fails after tag creation, review the tag and
   draft before retrying; do not overwrite an existing version.

A trusted publisher may also prepare assets without GitHub Actions:

```sh
python3 tools/publish-release.py --version 2.1.0 --key /secure/path/publisher.pem
```

The first command is a dry run; the second creates the local signed catalogue,
controller/API/runner packages and installer in `dist/github-release/`.
Attach the produced JSON files to the reviewed immutable release `v2.1.0`.
No AWS APIs are used. Use `--manifest release.json` for custom component
entries; for example:

```json
{"version":"2.1.0","releases":[
  {"component":"controller","summary":"Updated mobile controller"},
  {"component":"api","summary":"Management API improvements"},
  {"component":"runner","summary":"Lifecycle worker improvements"},
  {"component":"infrastructure","summary":"Retain logs for 30 days","settings":{"log_retention_days":30,"api_rate":10,"api_burst":20}}
]}
```

For OpenCode, VS Code or Codex, use component `opencode`, `code-server` or
`codex` with `tool_version` and verified lowercase SHA-256 of the exact upstream
Linux x64 archive (Codex: `codex-package-x86_64-unknown-linux-musl.tar.gz`
from the exact `rust-vVERSION` release). Do not sign a hash you have not verified.

**Phone updates:** for a private repository, create a fine-grained, expiring token
scoped to the release repository with **Contents: Read-only**. Save it under
Maintenance → Private GitHub release access. It lives only in standard
encrypted Parameter Store and can be removed there. Never use the developer
workspace's GitHub token, a classic broad PAT, or an AWS access key. The API
validates repository access before saving but cannot independently determine
every permission you selected. For a public release repository no token is needed.

Use **Maintenance → Check for updates → Review update → Approve plan**. The
controller downloads the latest immutable stable release catalogue from the
installer-pinned repository, rejects mismatched tag, checksum or publisher
signature, and stages only the selected signed bundle. The staged package is
verified again before activation and retained for rollback. Manual signed file
import works without GitHub. Already installed applications do not contact
GitHub when opened. Removing GitHub access or losing connectivity does not
stop the controller or EC2 controls.

Existing preview installations need a separately reviewed stack update using
the published installer. The old AWS KMS resource was deliberately retained,
so removal from the template does not automatically delete it or stop its
billing; inspect existing signed releases and recoverability before scheduling
old key deletion. Old releases signed with a different key cannot be reused
without a verified transition. Do not modify a deployed stack or old key
without explicit review. Publisher key rotation also needs a reviewed installer
update; the application never accepts a new trust key from an ordinary package.

The one-minute lifecycle worker wakes the separate updater only for active
update jobs (including expiry of old review plans). The backend updater
publishes versioned API/runner candidates, performs health
checks and switches aliases; recovery provides rollback. Workspace tool
updates verify the upstream archive hash, restart the tool and attempt
rollback on failure. Compute rebuild installs bundled OpenCode/VS Code versions; Codex preserves the verified selection in the persistent home. New Codex versions are selected atomically for new CLI sessions; the current running CLI/daemon may need to exit or restart to use them. A prior signed Codex release can reselect its retained package.

Infrastructure packages currently manage log retention and default API
rate/burst on fixed existing resources. They check for drift before changes
and verify the result; rollback restores settings, not expired logs.
Routine EC2 sizing, storage growth and budgets are managed through Settings.
Arbitrary CloudFormation changes, new IAM permissions, new resource types,
network/region changes and updates to the immutable recovery/updater plane
still require a separately authorized AWS stack change. This explicit boundary
prevents arbitrary account-wide changes by controller or coding agents.

## Live acceptance gate (not run yet)

- CloudFormation validate-template / create in a distinct V2 installation; confirm
  resource policies, IAM conditions, Cognito email invitation and MFA.
- Sign in from iPhone, add to Home Screen, test logout/token expiry, start/stop,
  configure a stopped host, and verify state after closing/reopening the app.
- Install, verify exact AMI/instance profile/tag, encrypted disk, no inbound
  security group rule, IMDS restrictions, unprivileged dev, SSM health and
  Tailscale private links. Check both web tools and SSH from the phone.
- Confirm budgets, Gemini and Bedrock model discovery, real streaming tool calls, credential isolation, rate limiting and UTC runtime/session stop.
- Test snapshot, compute destroy, reinstall, restore, original-volume retention.
- Test signed-release import for each component, rejection of tampered packages, candidate health and rollback from the recovery API; test actual upstream tool archives.
- Test the private Hub, Codex sandbox and device login, GitHub device flow, parallel worktrees, review and approvals, HTTP/WebSocket previews, SNS and idle recheck.
- Test private file operations, storage diagnostics and confirmed deletion of disposable retained resources.
- Test restart during each operation, expired plan, duplicate requests and
  ambiguous AWS responses. Review cost, quotas and permissions before daily
  usage. Do not expose development tools to the public internet.
