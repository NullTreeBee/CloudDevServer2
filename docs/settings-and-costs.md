# Settings and cost-conscious operation

The controller is independent of the EC2 instance. Its Settings screen provides
a single place to review optional features, connection addresses, compute and
storage, runtime and idle limits, budget alerts, backup policy, provider model
configuration, API limits, log retention, and the installed resource/version IDs.
Secrets are never included in the connection directory.

## Feature switches

An existing installation without saved switches keeps its previous behavior:
all optional features are initially enabled. Change individual switches, or use
**Lean workspace** to fill the form with OpenCode, Files, managed AI, and the
Hub's session/idle tools enabled while disabling VS Code, Projects, managed
Codex, previews, GitHub sign-in, rootless Docker and sizing advice. Lean mode also sets the managed agent limit
to one. The preset does not resize the EC2 instance or start an operation; you
review the changes and approve them separately. **All features** restores the
default selections.

| Setting | Effect |
| --- | --- |
| OpenCode / VS Code | Stop and disable the corresponding managed service; remove its fixed Tailscale HTTPS route. |
| Files / Development Hub | Each feature is enforced in the authenticated HTTP handler. The shared service/route is stopped when both are off. |
| Projects and Git | Disable browser repository discovery and Git operations. |
| Codex | Skip managed installation when off, prevent managed updates and browser agent operations. Existing CLI binaries and history remain. |
| Private previews | Stop serving the four fixed private preview listeners and remove their routes; active assignments must be cleared first. |
| GitHub sign-in | Disable browser device login, retaining existing Git credentials. |
| Managed AI gateway | Disable the managed gateway and Bedrock token timer where configured. Requires OpenCode. Provider configuration and encrypted keys are retained. |
| Cost insights | Stop new price lookups and sizing samples; cached estimates remain available. |
| Sizing advice | Independently stop sizing samples and alternative instance lookups. |
| Rootless Docker | Stop/disable only the developer’s systemd Docker service. Stop containers first; container data is retained. |
| AI usage display | Hide the AI usage page and summary. Safety accounting and model request limits continue. |
| Maximum parallel agents | Enforce 1–8 simultaneous browser-managed Codex turns, with the existing one-turn-per-worktree rule. |

Projects require the Hub; previews, GitHub sign-in and browser Codex require
Projects. The requested child settings are retained when a parent is switched
off. Turning Codex off does not uninstall binaries or prevent the developer
from running their own tools via SSH. These are managed operational controls,
not isolation between users sharing the developer account. Disabling managed AI
pauses the gateway; saved model entries can remain visible in OpenCode, but
managed inference will fail until it is enabled again.

SSH/SFTP, Tailscale itself, SSM, the root runtime guard, budget alerts, recovery,
encrypted storage and backups are not switchable off here.

Save or close active editor sessions before applying changes. The root task
refuses disruptive Hub changes if the heartbeat is unknown or reports agents,
preview assignments or Git/device-login work. This check is best effort:
do not start new work during an approved change. The operator can stop tasks
and retry; the policy does not delete data. A stopped workspace saves preferences
and applies them after the next boot; its previous services can briefly be
available until that job completes. Settings distinguishes the saved preference
from a verified application; a failed or interrupted task may need a retry.
Root service/route rollback is best effort and a failed job does not assert
the requested state was applied.

The controller verifies the hash returned by a fixed SSM document; it never
sends arbitrary shell commands. Only the known private tool services and
Tailscale ports can be changed. Re-pairing and Hub updates respect the root-owned
policy. If Tailscale is not enrolled, pairing will apply the saved policy.

## Costs

The feature system adds a fixed SSM document and narrowly scoped permission, no
extra chargeable always-on compute, NAT gateway, load balancer, table or database.
It cannot change an EC2 hourly rate simply by stopping a process; savings come
from fewer running hours or selecting a smaller suitable instance. New installs
and starts/resizes of T3/T3a instances verify standard CPU credits to avoid
additional unlimited-mode surplus charges. Sustained CPU-intensive builds can
be throttled after the credit balance is exhausted, so choose a non-burstable
instance if that is unsuitable.

Settings shows provisioned active EBS
capacity (including the system disk while the instance exists), regional gp3
list-price estimate when available (or a user-supplied override), hourly compute, monthly configured runtime,
public IPv4 estimates, and retained data volume capacity/estimate if verified.
Snapshot count is shown separately; incremental snapshot usage cannot be
inferred from volume size. The AWS budget's reported spend may lag. Prices
exclude tax, discounts, credits, model-provider charges, snapshot storage and
data transfer unless explicitly stated. Do not treat any estimate or budget
alert as a hard spending cap.

Practical ways to save:

1. Stop compute when finished; optionally set a shorter scheduled stop or enable
   conservative idle stop (minimum 15 minutes). Retain the Hub/session feature
   for idle detection. Idle stop is paused if the Hub or Docker is disabled.
2. Choose a smaller compatible instance while stopped if observed resource use
   permits. A T3a medium has less memory than the default instance; verify your
   actual builds and tool usage before permanently switching.
3. Review retained EBS data disks and snapshots in Maintenance. Deletion requires
   explicit confirmation; never automatically delete a recovery point. Root
   and workspace storage cannot be shrunk in place.
4. Set an appropriate log retention (minimum 7 days) and API throttling in
   Settings. The separate updater validates the fixed controls, requires
   explicit approval and attempts to restore the prior settings if verification
   fails. Shortening log retention can permanently delete older logs. API
   throttles are management requests, not LLM provider RPM/TPM.
5. Select a lower-cost compatible model and manage provider limits. External
   model bills and ChatGPT subscription quotas are independent.

The management controller polls every 10 seconds during a job, 30 seconds
while running and 60 seconds while stopped, and suspends automatic polling
when the page is hidden. Returning to the app refreshes immediately. AWS
budget readings are refreshed at most every five minutes while running and
every fifteen minutes while stopped. When cost and usage displays are disabled
and no Hub idle/notification policy needs prompt diagnostics, passive diagnostics
are reduced to fifteen minutes. The safety and lifecycle worker still runs
every minute. Inactive update checks no longer use a separate scheduled worker;
updates wake the separately privileged updater only when needed. Configure
manual/less frequent diagnostics in Workspace configuration; idle stop and
completion notifications still request five-minute diagnostics when enabled.
Release signing uses an external publisher key pinned by the signed installer,
so new installs avoid a dedicated KMS signing key charge. The preview installer
intentionally cannot activate signed releases; use the publisher installer.
Existing retained legacy signing keys may still incur charges. Successful periodic Lambda system logs are suppressed, preserving
warnings/errors, application logs and durable job history. Legacy noncurrent
catalogue object versions expire after 90 days; current catalogues and signed
release packages needed for rollback are retained.

## Managed AI usage allowances

Settings > AI > Connected providers > Edit supports individual daily and
monthly reserved-token allowances. New provider forms suggest 1,000,000
reservations per day and 5,000,000 per month; existing providers remain
unlimited until you explicitly edit/approve them. Zero means unlimited.
The suggestion button also reduces maximum output to at most 4,096 tokens.
Choose one agent/request at a time and keep contexts small for inexpensive
reviews; a full repository review can process repeated context many times.
Do not blindly raise limits or retry a request that exceeds the allowance.

The gateway reserves estimated input (UTF-8 request bytes) plus the configured
maximum output **before** contacting the provider. A request exceeding the
allowance returns HTTP 402 and never reaches the provider. Unavailable or
corrupt reservation storage fails closed. Failed/disconnected upstream calls
are not refunded; usage counts may therefore exceed actual billing. Daily and
monthly windows reset in UTC. Actual reported input/output counts are shown
separately when the provider includes them. This conservative approximation
is not a tokenizer or a dollar-denominated spending cap. The gateway stores
the ledger on the protected workspace data disk so it survives a normal
stop, restart and compute rebuild using that same disk. Restoring an older
snapshot rolls accounting back to that snapshot; a fresh disk starts a new
ledger. Older monthly-only accounting is retained on migration and
conservatively treated as today's usage until the next UTC day.

Direct provider access, native Bedrock/OpenCode configurations and Codex
sessions outside the gateway are not covered. Provider-side limits, account
budgets and external subscription allowances remain independent. Review the
provider's actual bill. On existing V2 workspaces, after updating the stack,
edit and save the provider to migrate its gateway and activate these controls.
Configuration restarts the gateway; do not run inference during the change.
If migration or quota storage fails, the gateway may remain unavailable until
the configuration is reapplied or repaired; it does not silently bypass limits.

## Existing V2 installations

Use the generated installer to update **only the V2 stack** once. Review the
CloudFormation change set, including the fixed feature SSM document and owned
EC2 credit-mode permission. Do not deploy over V1. The stack update includes
new built-in controller/worker/API/updater versions and changed SSM documents.
A previously activated signed controller may still display its older interface;
open `/recovery` to reach the new built-in UI. Save feature settings to apply
the feature-aware Hub to an existing running workspace. Do not change the
stack and run a managed update concurrently.

This implementation has local simulated AWS and real authenticated local HTTP
regression tests. The stack and SSM scripts still require acceptance in an
isolated AWS installation, including actual service transitions, Tailscale
routes, device UI, credit-mode updates and billing verification. No AWS changes
are made just by committing source or the generated installer to GitHub.
