# Dev Workshop

A self-hosted, mobile-first AWS development platform. Manage an on-demand
private workspace from a phone, without a GitHub runtime dependency, local
Terraform installation or AWS access keys.

Formerly CloudDevServer 2.0. Existing repository, AWS resource names,
resource tags, Tailscale tags and installation identifiers remain unchanged
for compatibility; no resource migration is needed.

**Status: implementation preview, not a production-verified release.** The
installer builds a real AWS management plane; local tests use mocked AWS
responses. No live AWS deployment, IAM verification, iPhone acceptance test, or
Tailscale pairing test has been performed. Keep V1 running unchanged.

## What is implemented

- Independent HTTPS, installable browser controller with Cognito MFA, no public
  registration and administrator-only management API.
- Durable jobs, configuration revisions, reviewed plan summaries and progress
  after the phone disconnects. Emergency stop remains available during provisioning.
- On-demand EC2 provisioning, power control, encrypted persistent workspace
  storage, storage growth and instance-type configuration. Bootstrap reuses V1
  OpenCode, VS Code, rootless Docker, GitHub CLI and runtime controls. Optional Codex CLI setup uses a pinned, SHA-256 verified full upstream package.
- Tailscale key enrollment, private OpenCode, VS Code, browser files and SSH
  instructions, with a guided first-run checklist and private health diagnostics. No public EC2 ingress.
- Monthly/session runtime protection, optional installation-scoped cost alerts (billing account scope is opt-in), and provider-agnostic
  AI configuration, managed token usage, and local rate controls.
- Reviewed [reset and reinstall](docs/reinstall.md) operations: rebuild the server, factory-reset the workspace, or replace the entire installation from AWS CloudShell.
- Manual and optional scheduled backups, compute-only destruction with required completed snapshot, restore to
  a new encrypted volume, plus explicit, reviewed deletion of retained disks
  and backups to manage storage costs.
- Phone-first Codex setup and retry, private device-code login, persistent tmux
  command shortcuts, verified Codex updates and opt-in experimental upstream
  remote-control pairing instructions. Native Linux-to-iPhone ChatGPT-app pairing has not
  been established; the private browser Hub provides a separate Codex client.
- Estimated session countdown, optional earlier scheduled shutdown with cancel,
  automatic memory/disk/load health reporting and private folder filtering,
  copy-path and open-in-VS-Code shortcuts.
- **Private Development Hub**: repository discovery, clone, Git branches,
  staging/commit/push, isolated worktrees, Git diff and native Codex review,
  concurrent Codex conversations with device sign-in, live progress,
  approvals, steering, interruption, saved history and completion alerts.
  Four private HTTP/API/WebSocket preview slots; optional GitHub device login.
- **Central Settings:** optional service and feature switches, lean workspace preset, copyable connection directory, AI providers and per-provider daily/monthly managed token allowances, runtime/storage/budget/backup settings, reviewed management-plane controls and cost breakdown. See [Settings and cost-conscious operation](docs/settings-and-costs.md).
- Cost-aware controls: AWS public compute-price lookup with override, per-session
  estimates, recent resource-based sizing suggestions, model cost comparison,
  conservative opt-in idle stop, keep-awake leases and optional email alerts.
- Phone-based provider setup for Bedrock, Gemini, OpenAI, Anthropic, OpenRouter,
  Mistral and DeepSeek; model discovery, default model, protected credentials,
  configurable simultaneous requests, RPM and conservative TPM.
- On-demand immutable GitHub Release discovery from the installer-pinned
  repository, SHA-256 verification and a small private S3 cache. No custom
  signing key or release secret. Reviewed infrastructure releases or Settings
  changes can adjust log retention/API throttling with rollback.
- Verified updates for the controller shell, management API, lifecycle worker,
  OpenCode and VS Code. Backend code is published to a candidate Lambda
  version and smoke checked before switching its live alias. Prior versions
  support rollback from a separate built-in recovery API; workspace tool
  updates verify the upstream archive digest and attempt to restore the previous
  executable on failure.
- Optional CLI using the same API and short-lived Cognito tokens.

## Install from your phone (preview)

Read [the installation and acceptance guide](docs/install.md) before introducing
new AWS resources. Download the generated
[CloudFormation installer](installer/clouddev2-bootstrap.json) to Files, upload
it in the AWS CloudFormation console and review the parameters and permissions.
The checked-in installer is ready to use: no release workflow, GitHub CLI login in AWS, or signing key is required to install. Private GitHub releases require an optional read-only repository token only when you want to fetch updates. Some upstream tools are downloaded from their public release hosts. Initial AWS authorization
and Tailscale policy approval are still required.

The controller includes reviewed automatic Tailscale setup, optional AWS workload identity enrollment, and [step-by-step manual Tailscale setup](docs/install.md#configure-tailscale-once-per-tailnet), including the exact V2 tag, network and SSH rules, HTTPS settings, and one-use key values. Prepare the network before installing EC2 if desired.

See [Development Hub setup and workflows](docs/development-hub.md) for phone-first operation, existing V2 upgrades, preview restrictions and acceptance requirements.

## Architecture

![Dev Workshop architecture](docs/architecture.png)

The management plane is independent of EC2. This implementation uses API
Gateway + Lambda for the static controller and scheduled, typed AWS operations
instead of the earlier proposed CloudFront/CodeBuild/Terraform architecture.
It avoids giving the browser or development host a general infrastructure
deployment role. The controller login endpoint is public HTTPS; development
services remain private behind Tailscale.

## Development

```sh
python3 -m unittest discover -s tests -v
python3 tools/build.py
node --input-type=module --check < controller/app.js
node --check hub/app.js
bash -n cloud-init/bootstrap.sh
```

Optional browser smoke test (requires Playwright and a working Chromium binary):
`node tests/ui-smoke.cjs`. The current execution environment lacks Chromium,
so this test has not passed yet.

See [architecture and roadmap](docs/architecture.md) for current boundaries,
remaining work and acceptance gates. Routine authorised infrastructure settings
and verified backend code updates are controller-managed. Changes to IAM
privileges, region, networking topology, the immutable updater/recovery plane
and new resource types still require a separately authorized AWS stack update.
Managed AI request concurrency is not OpenCode agent-task concurrency; direct
provider logins bypass the gateway. A compatible model must be selected, and
external provider billing is separate. The Hub is a separate private browser client, not native ChatGPT-app remote control. The browser file manager covers common
workspace operations, not full SFTP feature parity. Codex sign-in/session files live on the encrypted workspace disk and may be included in its encrypted snapshots. A scheduled stop powers off running tasks; it cannot extend a hard runtime limit.
Updates trust the pinned repository and GitHub immutable release metadata.
Run the **Publish release** workflow with a new version to test, build and
publish automatically (release immutability must already be enabled);
no signing secrets or AWS credentials are needed. GitHub SHA-256 asset
digests and approved content-addressed cache entries are verified before
activation. This is not independent publisher-signature verification: protect
repository write access and review source changes before starting a release.

The new installation uses a distinct V2 resource namespace. Do not reuse V1's
identity, role, state, tag or disk. No deployment workflows run automatically.

## Source reuse

Workspace bootstrap, runtime meter, Ergo token helper and corresponding tests
were adapted from NullTreeBee/CloudDevServer. The runtime/Ergo helpers and tests
were originally ported from commit 9de0143c059a08cfec70ad7508092b3b78eb7966.

### Optional features and cost settings
The mobile Settings page contains service controls, diagnostics and pricing policies, budget
and backup options, an optional lightweight configuration, and the verified installation's
connection addresses. Optional service changes are reconciled at the next controller start.
See [the Development Hub settings guide](docs/development-hub.md#phone-settings-optional-services-and-cost-controls).

See [the indicative resource-by-resource cost breakdown](docs/costs.md) for
planning estimates and usage-dependent charges.
