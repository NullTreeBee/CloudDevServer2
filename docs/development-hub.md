# Development Hub — phone-first workflow

The Hub is served only on your private Tailscale HTTPS Files origin,
`https://<your V2 hostname>:8447/hub`. Choose **Workspace → Development Hub**
in the controller. Use the existing Files credentials (username `dev`,
`OPENCODE_PASSWORD`); the management plane never receives them.

## Install or update

Fresh V2 installs automatically install the Hub after the core tools and
optional Codex package. A separate fixed SSM task avoids exceeding EC2
user-data limits. The Hub runs as the unprivileged developer, with the same
root-owned service/IMDS protection as Files. App-server uses newline JSON-RPC
over stdio, not a network listener.

For an existing V2 stack created from an older template, first take a consistent
workspace backup. Stop agents, previews and active management jobs. Upload the
new generated CloudFormation JSON to **Update stack → Replace current template**
for the **V2 stack only**, review the change set and capabilities, and verify
UPDATE_COMPLETE. Do not update V1. This adds fixed SSM documents, a scoped SNS
topic and read-only public price-list permission to the runner; bundled API and
runner code gets new immutable Lambda versions. If you had installed a signed
controller version, use the built-in `/recovery` view to access the current UI.
Start the workspace and use **Workspace → Review hub install / update**.
Review the plan, approve, then wait for the private connection link.

The install/update operation writes versioned root-owned source and checks
localhost health. If restart fails, it restores the previous Files/hub service
configuration. It refuses to update an active hub with known outstanding agents,
preview assignments or Git operations; clear them first. New hub source is
currently distributed in the versioned stack document, not the signed
controller-only package. Installing the already-deployed bundle is available
from the controller; changing the bundle or adding IAM/resources requires a
reviewed stack update. No automatic deployment occurs merely by pushing code.

## Projects and Git

- Clone any supported HTTPS or SSH Git remote using a URL without credentials.
  For GitHub, choose optional **GitHub sign-in** and authorize its one-time
  device code at github.com. GH configures its Git credential helper when
  successful. No GitHub account is required to use the platform itself.
  Other private Git hosts need their ordinary developer credential helper or
  SSH keys configured privately. SSH host keys must already be trusted.
- Repositories discovered under the encrypted workspace appear with the branch
  and dirty/clean state. Open a project to inspect branches, recent commits,
  tracked diffs, untracked path names, or open the Files and VS Code views.
- Fetch, fast-forward pull, explicitly stage selected relative paths, commit
  staged changes, then push. There is no automatic push or force reset.
- Create an isolated worktree with a unique branch name for each agent. The
  checkout lives under `.clouddev-worktrees/`. Each has separate working files
  but shares the underlying Git repository and developer account; it is not
  an OS security sandbox. Remove only a clean managed worktree; the branch is
  retained. The worktree comparison uses the retained HEAD reflog's initial
  checkout when available. Review/merge branches using Git or your Git host.

## Codex from your phone

Under **Agents**, check account status. Choose **Sign in on phone**, open the
official verification URL and enter the displayed short-lived device code.
If upstream device authorization is disabled for your account, use
`codex login --device-auth` from your private SSH session and enable the
appropriate account setting. Never paste credentials into the controller,
chat or Git. ChatGPT plan usage/rate limits and optional API costs are separate
from AWS compute.

Choose a discovered project and load the available Codex models. Creating a
conversation opens an app-server thread with workspace-write sandbox and
on-request approvals. Send a message, watch streamed text/command progress,
steer an active turn, interrupt, or approve/decline an exact command or file
change request. Structured tool questions can be answered; broad permission
or MCP elicitation requests are declined rather than implicitly granting
access. Up to eight concurrent managed turns are allowed, only one per project
checkout. Use separate Git worktrees for parallel editing. Other client
sessions are not coordinated by this lock; avoid editing the same worktree
concurrently from SSH, VS Code or OpenCode.

Select a conversation to read its retained transcript and review the real
working Git diff; **Run Codex review** performs Codex's native review of
uncommitted changes. Inactive saved Codex conversations in workspace Git repos
can be imported from the local store. Close other clients before importing.
The Hub persists its recent transcript and completed/unread state on the
encrypted disk; Codex persists its own full history independently. After a
restart, previously active turns are marked interrupted, not successful.
Resume by sending another message. Archiving from the dashboard does not
delete the original Codex history.

In-app unread notices persist on reconnect; browser notifications are
best-effort while the Hub is open. For closed-phone notification, confirm the
AWS SNS email subscription sent to the administrator address and enable
**Email for Codex turn completion** in controller Settings while stopped.
The scheduled runner polls sanitized completion counters, not prompts or
repository names. Delivery may be delayed by polling, AWS service availability
or hard shutdowns; duplicate emails are possible on retry. These are generic
turn-finished notices, not a claim that a failed/interrupted turn succeeded.

## Live previews

Grant your intended tailnet account access to tagged V2 TCP ports 8448–8451
in addition to 22 and 8445–8447. No public ingress or Funnel. Each preview
slot gets a distinct HTTPS origin, backed by a fixed loopback listener.
From a project, select a slot and development port (3000–3999, 5000–5999,
8000–8079, 4200 or 8888). Attach an existing localhost development server,
or start an npm/Vite-style, .NET, or Python static server. Runtime
dependencies/scripts must already be available in the project. Static mode
serves the project directory, so only use it for content you intend to make
available to the permitted tailnet users. Inspect bounded logs and stop/detach
from the Hub. Detaching does not kill a process launched outside the Hub.

The reverse proxy forwards ordinary HTTP/API requests and WebSocket upgrades
for hot reload. It blocks external targets and reserved service ports, never
forwards Hub credentials or shared cookies to the preview, and rejects
cross-origin writes. Applications requiring cookie or HTTP-auth propagation,
external origin callbacks, arbitrary ports or complex reverse-proxy headers
may need their own explicitly configured private Tailscale service instead.
Preview assignment and processes are session-local and must be recreated after
a reboot; project files remain intact.

## Costs and idle shutdown

The runner obtains public Linux on-demand EC2 hourly list prices from AWS
Pricing for this region/instance type. The controller shows compute estimates
using measured runtime; a manual US-cent hourly override is available. Storage,
AI, data transfer, burst CPU charges, credits, discounts and tax are excluded.
Real AWS budget amounts remain separate and can lag. Recent memory/load samples
and lower-priced compatible candidate sizes give advisory resizing suggestions,
never automatically resize. Compare model prices in Hub → Session by entering
current input/output rates and token estimates; it ranks those estimates
rather than inventing provider prices or assuming a ChatGPT subscription is
metered API billing.

Optional idle stop defaults off. When enabled (minimum 15 minutes), a series of
fresh diagnostic samples must show no outstanding Hub turns, approvals,
preview assignments, Git or GitHub sign-in jobs, keep-awake lease, active
interactive connections, unknown developer processes, running rootless Docker
containers or busy OpenCode sessions. OpenCode's V2 wait endpoint is experimental:
if unavailable, incomplete or timed out, idle stop is blocked. Additional
processes, unusual extensions, more sessions than the check can enumerate or
missing status data also block it. Immediately before stop, a fixed SSM task
rechecks local signals; it powers off only if they are still clear. This is
conservative heuristics, not a guarantee against every external workload or a
new task racing shutdown. Use the keep-awake lease or disable idle stop for
unmanaged work. Explicit scheduled stop and hard session/month limits remain
authoritative and can interrupt running work.

## Local and live acceptance

Local tests exercise real Git commands, safe paths, worktree cleanup, an
authenticated HTTP Hub, HTTP/WebSocket relay, progress and approval protocol
fixtures, state recovery, idle decisions, price parsing and fixed SSM/IAM
scope. A local installed Codex 0.172.0-alpha.2 app-server successfully completed
initialize and account/read without authentication; thread/start was blocked
by the sandbox restrictions of the test host. The pinned workspace package
0.180.0, live inference, GitHub device login, AWS stack upgrade, Tailscale
certificates/ACLs, SNS email and actual iPhone browser behavior still require
acceptance on a disposable V2 installation. Never disable the Codex sandbox
just to make a test pass.

## Phone settings: optional services and cost controls

Open **Settings** while the workspace is stopped. Settings are reviewed and saved before they
are applied. Use the controller to start the workspace afterwards. The start job reports
whether the fixed service reconciliation succeeded; it does not mark requested settings as
applied until SSM confirms success. It preserves the workspace disk, tools, user projects and
history. The VS Code browser service, rootless Docker and expanded Development Hub can be
disabled independently. OpenCode, lightweight Files, SSH, Tailscale, SSM and the hard
runtime guard are deliberately not switchable. Hub agent concurrency (1–8) is enforced in
the browser hub, not in independently launched terminal agents. Codex automatic installation
can be skipped on a fresh workspace; manual terminal installation and the retry operation
are still possible. The preset does not uninstall existing Codex or remove any credentials.

The lightweight preset pauses optional services, automatic model/health telemetry and price
comparisons. It retains all storage, hard session limits, alert limits and configured backup
policy. Idle stop and email completion alerts require their corresponding diagnostics and hub
features, and the preset turns them off. Manual health checks remain available. AWS price
lookups can be disabled independently; an hourly price override avoids the primary lookup.
Sizing history and alternative prices are cleared when the relevant settings change.

Settings also show the active installation, region, private connection URLs, reported AWS
budget actuals and estimated compute and selected-disk storage charges. The regional gp3
rate must be entered explicitly before a storage estimate is shown; for example, enter 93
for a quoted rate of USD 0.093 per GiB-month. The estimate is not a current bill or a hard cap.
Root storage is counted only when compute exists; retained volumes, snapshots, extra IOPS,
IPv4, management requests/logs, cached release storage, transfer, taxes and separate AI invoices
can add charges.

This adds a fixed SSM document and requires a reviewed management-stack update for an
existing V2 install. Update the Development Hub bundle on the workspace as well to enforce
the new browser agent limit. If service reconciliation is interrupted or reports failure,
check Activity and diagnostics; save work and stop before starting again. Do not assume
that requested flags describe the actual running services. An existing busy or uncertain
hub is not restarted automatically. A service configuration change never grants new public
inbound access. The native systemd and hub permissions are unchanged. V1 is unaffected.
