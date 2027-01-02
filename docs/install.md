# Phone-first installation preview

The installer is generated locally from reviewed source; currently no live
AWS validation has been run. Use only an isolated V2 test installation, with
an explicit spending limit and authorization. It does not modify V1.

## One-time setup

1. Download [clouddev2-bootstrap.json](../installer/clouddev2-bootstrap.json)
   from the reviewed main branch or a published immutable release to the
   phone's Files app. No release preparation, terminal, GitHub CLI login in AWS,
   OpenSSL or signing key is required for installation.
2. Sign in to AWS in Safari, open CloudFormation and choose the desired region
   (the initial intended target is Europe (London), eu-west-2).
3. Create stack → with new resources → Upload a template file → choose the JSON
   from Files. The template is larger than the inline TemplateBody limit;
   CloudFormation's upload flow can use an S3 template object.
4. Use a distinct stack name, e.g. `clouddev2-test`, and enter your invitation
   and cost-alert email. Leave AllowBedrock enabled if you want optional AWS
   model access (no inference is called just by installing). Turn it off if
   you only want external providers. Installation ID, Ubuntu 24.04 x64 AMI
   are selected automatically. The installer already pins the trusted
   GitHub repository identity; no signing key or key parameter is needed.
5. Review all IAM capabilities, resource creation and estimated costs before
   submitting. This creates persistent billable EBS storage, a DynamoDB table,
   small private release staging bucket and other serverless services even before creating EC2.
   Budget monitoring is reviewed in the controller; the stack itself no longer creates account-wide AWS budgets.
6. Wait for CREATE_COMPLETE. Open Outputs → ControllerURL. Complete the Cognito
   invitation, temporary password change and authenticator-app MFA enrollment.
   The controller opens the Cognito sign-in screen automatically when needed; a
   valid browser session opens the dashboard directly. Sign-out clears the local
   session and returns to Cognito. If authentication is interrupted, use the retry
   control. Safari → Share → Add to Home Screen. No AWS keys or passwords are entered
   into the controller. The controller includes a branded Home Screen icon;
remove and re-add an existing shortcut if iOS retains the old icon.

## Workspace

On Overview, select **Continue setup**. Review **Machine & storage**,
**Runtime & backups**, **Tools & features**, and **Costs**. These match the
Settings categories; each Edit button opens just the corresponding controls.
The new-install defaults are ready to use: balanced t3a.large (8 GiB RAM),
24 GiB system disk, the provisioned workspace disk (normally 40 GiB), two-hour
sessions, 60 hours per month, and idle stop after 30 minutes when inactivity
can be confirmed. Budgets are workspace-only alerts ($25 total, $8 Bedrock);
snapshots are manual by default. Codex and other development tools are enabled,
private previews are off, and no AI model is automatically selected.
If updating an existing controller before installing compute, select
**Use recommended settings**, review the proposed changes, and confirm
**Save recommended settings**. This does not start EC2 or resize storage.
Edit the machine settings to choose a preset or compare exact sizes and their
estimated compute prices. Review the already-provisioned workspace disk and
choose the hard runtime allowances before installing. Leave advanced settings
alone unless needed. Review and approve any changes, then return to Workspace
setup. No preset starts the EC2 instance. See [Settings and cost-conscious operation](settings-and-costs.md).
Select **Review installation**, then **Install workspace** on the review card to create and start EC2.
Installation progress and emergency stop are available during setup, and the
scheduled runner continues if you close the controller. Bootstrap normally
takes several minutes. Once installation finishes, continue setup for private
Tailscale enrollment and (if enabled) an AI provider. Server control is for an
existing workspace; use Workspace setup again after destroying compute.
Unrelated operations are shown in Activity and do not appear as setup steps.
The installation ID is available under **Settings → Infrastructure** for troubleshooting.

### Configure Tailscale (once per tailnet)

**Recommended: automatic setup.** On **Workspace → Private connections → Automatic
Tailscale setup**, create a one-day **API access token** (not an auth key) in
[Tailscale Settings → Keys](https://login.tailscale.com/admin/settings/keys).
Paste it into the controller and enter your exact sign-in email. Select **Review
automatic setup**. Verify the proposed tag, ports, SSH rule, MagicDNS and HTTPS
changes, and approve. Existing rules and comments are preserved; existing broad
grants are not removed. HTTPS certificate names are publicly logged. A new server
receives a one-use, one-hour tagged auth key; an already-enrolled matching server
can retry without another key. Only opt into retagging when the reviewed device
name and IP are yours. The controller does not approve unrelated devices.

The administrative API token is used in the HTTPS setup requests only, never
stored or sent to EC2. Revoke it in Tailscale after setup. If a request fails
partway through, review again: completed network changes are not undone. If the
server already appears in Machines, **Retry existing connection without a key**
repairs private routes after correcting tags/approval/HTTPS.

**Optional: future enrollment without keys.** Use the latest management stack
template and controller/API/lifecycle worker versions. In AWS IAM → Account
settings, enable outbound identity federation (one account-wide opt-in; not
performed automatically). In the automatic Tailscale form select **Enable
automatic future enrollment**. The app creates an OIDC trust for the exact
lifecycle role ARN and installation-specific audience, with only the Tailscale
`auth_keys` scope and the dedicated server tag. Future installed running
workspaces are enrolled automatically, once per instance; a failure can be
retried with **Enroll using AWS identity**. No long-lived OAuth client secret
is stored. If disabling the feature, also revoke the matching CloudDev2 trust
credential under [Tailscale Trust credentials](https://login.tailscale.com/admin/settings/trust-credentials).
Existing private connections are not removed.

An older installation can use ordinary automatic setup and no-key retry with
controller/API updates alone. The new scoped federation IAM permission and
detailed SSM enrollment diagnostics require an **in-place CloudFormation stack
update** with the release's `clouddev2-bootstrap.json` using the existing
parameters. Review the change set first; do not create a second installation or
replace the encrypted workspace volume. The older manual workflow remains below.

#### Manual setup

The controller includes the full guide under **Workspace → Private connections →
Tailscale setup instructions**. Before installation, use **Prepare Tailscale
first (optional)** from the setup review to configure the network without paying
for a running EC2 instance. Generate the secret key only when ready to enroll.

1. Open [Access controls](https://login.tailscale.com/admin/acls). In the Visual
   editor, go to **Tags → Create tag**. If the V2 tag already exists, reuse it.
   - **Tag name:** `clouddev2-server` (without the `tag:` prefix).
   - **Tag owner:** select your own signed-in Tailscale administrator account.
   - Save. The full saved tag is `tag:clouddev2-server`; use that exact value
     in the following rules and auth-key selector, not the V1 tag.
2. In **Visual editor → General access rules → Add rule**, use:

   | Field | Value |
   | --- | --- |
   | Source | Your own Tailscale sign-in identity (select it from the list). |
   | Destination | `tag:clouddev2-server` |
   | Port and protocol | `tcp:22` and `tcp:8445-8451` as two separate entries |
   | Advanced options | Leave blank |

   Remove an existing `tcp:*` or all-ports chip from this new rule before
   adding the entries. If the picker accepts only individual ports, add TCP 22,
   8445, 8446, 8447, 8448, 8449, 8450 and 8451 separately. Save the grant.
   SSH uses 22; the private web tools and previews use 8445–8451. Review
   existing broad grants as well; adding a narrow grant does not override
   another permissive grant. Do not overwrite rules belonging to other devices.
3. In **Visual editor → Tailscale SSH → Add rule**, use:

   | Field | Value |
   | --- | --- |
   | Source | Your own Tailscale sign-in identity |
   | Destination | `tag:clouddev2-server` |
   | As destination user | `dev` |
   | Check mode | On |
   | Check period | 12h |

   Save the SSH rule. Do not allow root or all non-root users.
   When Tailscale requires periodic identity verification, complete it in the
   browser. See the [Visual editor reference](https://tailscale.com/docs/reference/visual-editor).
4. Open [DNS](https://login.tailscale.com/admin/dns). Enable MagicDNS and HTTPS
   Certificates; acknowledge the certificate-name disclosure if acceptable.
   Certified hostnames can appear in the public certificate ledger, but access
   remains restricted by Tailscale. Do not enable Funnel.
   Install [Tailscale](https://tailscale.com/download) on your phone, sign into
   the same tailnet and activate the VPN.

### Create the auth key and enroll

Once the workspace is installed and running:

1. Open [Settings → Keys](https://login.tailscale.com/admin/settings/keys) →
   **Generate auth key**.

   | Field | Value |
   | --- | --- |
   | Description | Dev Workshop |
   | Reusable | Off |
   | Expiration | 1 day |
   | Ephemeral | Off (retain the server identity when stopped) |
   | Pre-approved | On, if device approval is enabled and the option is available |
   | Tags | On; select the full `tag:clouddev2-server` |

2. Select **Generate key**. Copy the secret beginning `tskey-auth-`, not the tag
   name or a Tailscale API key. Paste the secret into **Workspace → Tailscale auth
   key (not the tag)** and select **Enroll workspace**. Never share the secret in
   chat, screenshots, source control or logs.
3. Wait for enrollment. This key is sent over HTTPS to SSM SecureString,
   retrieved only by the host's fixed enrollment task and removed after use.
   The one-day auth-key expiry does not disconnect an enrolled server.

If pairing fails, check the intended V2 machine on the
[Machines page](https://login.tailscale.com/admin/machines) for the correct tag
and any outstanding device approval. If it is already enrolled but missing the
tag, use Edit tags on that machine to add the V2 tag. Check HTTPS, MagicDNS and
the access rules. Revoke unused incorrect keys, then retry without a key if already connected; generate a replacement only if
needed. See Tailscale's [auth-key documentation](https://tailscale.com/docs/features/access-control/auth-keys).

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
changes while stopped (budget alerts can also be changed while running). Some bootstrap-time settings need compute teardown
followed by a fresh install. The monthly runtime ledger survives compute
destruction. Budgets and AWS telemetry may be delayed. See the [billing setup and migration guide](settings-and-costs.md#workspace-budget-monitoring) for tag activation and shared-account operation.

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

The installer retains data on normal stack deletion and replacement, but newly created resources are cleaned up during a failed creation rollback. For older installer versions, check for retained disks and other resources before retrying a failed stack.

If a runner fails, view its job/status and the separate V2 CloudWatch logs.
Do not delete V1 resources or retry an ambiguous installation by hand. The
built-in controller is always available at `/recovery` for rollback of a
bad UI release or rollback of a prior backend Lambda version. The recovery API is separate from the updatable API alias. Full removal of the management stack and retained
resources is deliberately a separate AWS console recovery action. Before deleting the management stack, disable budget monitoring and wait for the controller to confirm removal of its two alerts. If the stack is already gone, delete only the two precisely named installation budgets described in the billing guide.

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
on compute replacement. AWS Budgets default to installation-tagged cost alerts, not hard caps; external providers bill separately. Configure their own provider-side limits as well.
No automatic cross-provider fallback is enabled.

**If provider setup fails:** use Workspace → Run health check. The updated
lifecycle worker reports the failed stage (credential storage, Bedrock
authorization/token, gateway initialization/health, or OpenCode restart)
without exposing credentials. The management-stack template includes the
updated fixed provider and diagnostic SSM documents. Update the existing
CloudFormation stack using the same parameters rather than reinstalling EC2.

For an older deployment affected by the first-install directory permission
bug, an AWS administrator can use Systems Manager Run Command
(`AWS-RunShellScript`, select only this workspace) to run:

```sh
for dir in /opt/clouddev2-ai /etc/opencode; do
  if [ -d "$dir" ] && [ ! -L "$dir" ] && [ "$(stat -c %u "$dir")" = 0 ]; then
    chmod 0755 "$dir"
  fi
done
```

Then retry provider configuration in the controller. Do not change permissions
on `/etc/clouddev2-ai` (which holds encrypted-at-rest, protected credentials
on the server) or on the usage ledger.

## Software and infrastructure releases

GitHub Releases is the optional distribution channel, not a runtime dependency.
There is no custom signing key, GitHub release secret or AWS publisher IAM role.
The installer pins the repository name and numeric ID.

**Publish an update from your phone:**

1. Enable release immutability in the repository's GitHub settings (once).
2. Run **Publish release** on main in GitHub Actions with a new version (e.g.
   `2.1.0`). It tests the source, builds the installer and packages, uploads all
   assets to a draft and publishes automatically using GitHub's built-in token.
   No separate publish click, AWS credentials or personal token are required.
   Run it only after reviewing the source on main. A failed validation prevents
   publication; a failed upload leaves a draft. If failure occurs after tag
   creation, inspect the draft and tag before retrying; never overwrite a
   published immutable version. The workflow checks immutability after
   publication; if disabled, the controller will refuse the mutable release.

The workflow also compares each package against the last verified immutable
release, rebuilding it with its previous version for an exact comparison.
Unchanged packages keep their previous digest and component version, so the
controller only offers components that actually changed. The latest release
still contains a complete catalogue and every referenced package: installations
can skip intermediate releases. Fresh installations report the corresponding
per-component versions. If the previous release cannot be verified, all
components are rebuilt from reviewed source.

Alternatively, a publisher can prepare assets locally:

```sh
python3 tools/publish-release.py --version 2.1.0
```

This creates the catalogue, component packages and installer in
`dist/github-release/`. Attach the JSON files to the reviewed immutable
release `v2.1.0`.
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
from the exact `rust-vVERSION` release). Do not publish a hash you have not verified.

**Phone updates:** for a private repository, create a fine-grained, expiring token
scoped to the release repository with **Contents: Read-only**. Save it under
Maintenance → Advanced & recovery → Private GitHub release access. It lives only in standard
encrypted Parameter Store and can be removed there. Never use the developer
workspace's GitHub token, a classic broad PAT, or an AWS access key. The API
validates repository access before saving but cannot independently determine
every permission you selected. For a public release repository no token is needed.

Open **Maintenance**, which checks for updates on the first visit. You can also
select **Check for updates** at any time. Each component has one row showing the
installed version and any available release. Select **Update all** and confirm
the listed versions to queue every eligible software update, or select
**Queue update** in individual rows, even while an earlier update runs. Waiting
updates can be removed from the queue. They run serially in AWS and continue
when the phone is closed or EC2 is stopped (workspace-tool updates require a
running workspace). An eligible batch orders API, lifecycle worker, tools and
controller; previously queued requests keep their FIFO position. Failed jobs
report their error and independent queued updates continue. Infrastructure
settings always require separate review and explicit approval.

Existing installations must install the queue-capable Management API and
Lifecycle worker once through **Review update → Install update**, using the
older controller or the automatic legacy fallback in the new one. After the
worker's next scheduled tick, Update all is available. New installations support
the queue directly. No stack update or new AWS resource is needed.

Progress, failure and reload actions appear in the same row; hashes and
internal steps are under Technical details.
Backups and rebuild are collapsed separately from Advanced & recovery, which
contains rollback controls, recovery access and private repository settings.
Updates require a recent administrator sign-in (within 15 minutes); if prompted,
sign in again and retry the review. Reload the controller after its update
completes. API and worker software versions are reported by the executing
release; older installations may show a Lambda number or a release digest
when their software version cannot be established. The controller downloads the latest immutable stable release catalogue from the
installer-pinned repository, checks the tag, GitHub asset SHA-256 and
catalogue metadata, and stages only the selected immutable components. Each approved queued
component keeps its verified plan and may wait up to 24 hours; the worker
revalidates the configuration and starts its preparation timer at promotion.
The worker checks the approved digest again before activation; cached packages are retained for
rollback. Arbitrary local package uploads are not accepted. Normal controller
and EC2 operations, including rollback of staged packages, need no GitHub access.

**Trust boundary:** this relies on GitHub HTTPS metadata, immutable release
assets, the pinned repository identity and management-plane IAM, not an
independently managed publisher signature. Keep repository administration and
release publication limited to trusted people; review changes and releases.
No additional release key, credentials or AWS resources are needed.

Existing installations using the old signed-package format need a reviewed
transition: first roll back an active custom controller to the built-in UI,
finish all update jobs and back up the workspace. Then replace the V2 stack
template once and use new-format releases. Old signed-package files cannot
be reactivated by the new format. Use the built-in recovery view if needed.
Retained legacy KMS keys may still incur charges; review dependencies before
scheduling deletion. A fresh installation needs none of this migration.

The one-minute lifecycle worker wakes the separate updater only for active
update jobs (including expiry of old review plans). The backend updater
publishes versioned API/runner candidates, performs health
checks and switches aliases; recovery provides rollback. Workspace tool
updates verify the upstream archive hash, restart the tool and attempt
rollback on failure. Compute rebuild installs bundled OpenCode/VS Code versions; Codex preserves the verified selection in the persistent home. New Codex versions are selected atomically for new CLI sessions; the current running CLI/daemon may need to exit or restart to use them. A prior verified Codex release can reselect its retained package.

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
- Confirm approved scoped budget creation, activation of resource/IAM billing tags, attribution of actual EC2 and Bedrock usage, independently billed unrelated workloads, opt-in billing-account scope, confirmed disabling and tag-filter failure behavior. Confirm Gemini and Bedrock model discovery, real streaming tool calls, credential isolation, rate limiting and UTC runtime/session stop.
- Test snapshot, compute destroy, reinstall, restore, original-volume retention.
- Test immutable release download for each component, rejection of tampered packages, candidate health and rollback from the recovery API; test actual upstream tool archives.
- Test the private Hub, Codex sandbox and device login, GitHub device flow, parallel worktrees, review and approvals, HTTP/WebSocket previews, SNS and idle recheck.
- Test private file operations, storage diagnostics and confirmed deletion of disposable retained resources.
- Test restart during each operation, expired plan, duplicate requests and
  ambiguous AWS responses. Review cost, quotas and permissions before daily
  usage. Do not expose development tools to the public internet.
