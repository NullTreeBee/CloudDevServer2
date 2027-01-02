# Settings and cost-conscious operation

The controller is independent of the EC2 instance. Its Settings screen provides
a single place to review optional features, connection addresses, compute and
storage, runtime and idle limits, budget alerts, backup policy, provider model
configuration, API limits, log retention, and the installed resource/version IDs.
Secrets are never included in the connection directory. Each settings category
is displayed separately so the controls needed for a task remain together.

## First-time workspace setup

From **Continue setup**, review **Machine & storage**, **Runtime & backups**,
**Tools & features**, and **Costs**. The same four labels appear in Settings,
and each Edit button opens only the relevant controls. The saved defaults work
without further customization. New installations start with the recommended
profile; before installing an existing setup, select **Use recommended settings**
and approve the review to apply the same profile. It preserves the installed
region, provisioned disk size and connected AI provider configuration. Saving
the profile does not start EC2 or resize a disk. Budget preferences may be
reconciled if budget alerts were already authorized.
Machine and runtime settings share a draft;
changes in both categories are included in the configuration review. Review
and approve changes without starting EC2.

- **Machine:** Light (t3a.medium, 4 GiB), Balanced (t3a.large, 8 GiB),
  General purpose (m7i-flex.large, 8 GiB), or Heavy
  workloads (t3a.xlarge, 16 GiB). These buttons change only the proposed
  instance type. Open **All instance types & price comparison** for other
  sizes and the full list of prices.
- **Storage:** Workspace disk stores repositories and developer data. The
  AWS stack has already provisioned 40 GiB even before EC2 is created; it
  can increase but cannot shrink. System disk stores Ubuntu and packages
  (24 GiB is the default); system disk size is fixed once EC2 is installed.
  Storage remains billable when compute is stopped.
- **Automatic shutdown:** The defaults are 2 hours per session and 60 hours
  in a month. These are hard runtime allowances and fixed after installation.
  The recommended 30-minute inactivity stop requires reliable Hub/Docker checks; set it to zero to disable it. Budget
  alerts are a separate notification policy, not hard limits on spending.
- **Backups:** Automatic snapshots are off by default. Set an interval of
  24–168 hours to opt in while stopped; the recorded snapshot limit pauses
  automatic backups rather than deleting snapshots. Manual backups remain
  available in Maintenance.
- **Advanced settings:** Health-check interval, completion emails, manual
  pricing overrides and read-only installation internals. Normally leave
  these alone.

The form checks the minimum already-allocated disk size, whole-number
ranges, shutdown relationships and minimum nonzero intervals before
requesting approval. The backend still independently validates and
enforces configuration. Saved settings, budgets, and features are not
silently changed by selecting a machine preset.

## Feature switches

An existing installation without saved switches keeps its previous behavior:
all optional features are initially enabled. New installations enable developer
tools (including Codex, GitHub, OpenCode, VS Code and Docker), but disable private
previews until needed, limit browser agents and managed AI requests to one at a
time, and leave the AI model unselected until explicitly configured.
Change individual switches, or use
**Lean workspace** to fill the form with OpenCode, Files, managed AI, and the
Hub's session/idle tools enabled while disabling VS Code, Projects, managed
Codex, previews, GitHub sign-in, rootless Docker and sizing advice. Lean mode also sets the managed agent limit
to one. The preset does not resize the EC2 instance or start an operation; you
review the changes and approve them separately. **All features** enables every feature and restores the eight-agent limit.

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
| Sizing advice | Stop workload samples and automatic recommendations. The instance picker can still use cached regional prices when Cost insights is enabled. |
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

SSH/SFTP, Tailscale itself, SSM, the root runtime guard, recovery, encrypted storage and backups are not switchable off here. Budget monitoring is separately configurable under Costs.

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

## Choosing an EC2 instance

Open **Settings → Machine & storage → Choose your machine**, including during
initial setup. The presets list RAM and USD hourly Linux on-demand estimates;
**All instance types & price comparison** explains the vCPU
and memory differences. Selecting a size previews the compute-only cost of
the configured session and monthly runtime allowance without changing or
starting the instance. The same estimate is shown in the setup review.

The recommended default, **t3a.large**, has 2 vCPUs and 8 GiB RAM. It is a
balanced choice for editors and AI coding tools. For light work, t3a.medium
(2 vCPUs, 4 GiB) is generally cheaper; m7i-flex.large remains an alternative
for sustained builds.
Both T3 families use CPU credits: sustained builds can slow down in standard
credit mode, so use recent workload measurements when resizing.

With Cost insights enabled, the lifecycle worker requests all supported
instance types from the existing AWS Price List API using a bounded query.
It caches regional quotes, with their date, and refreshes at most daily
during normal idle reconciliation (also after an instance configuration
change). No new AWS resources or permissions are needed. If a regional
quote is missing, London installations can use explicitly dated reference
estimates from the AWS Price List published 29 December 2026, as indexed
by [Lube](https://lube.work/compute-prices/instance/m7i-flex.large); other
regions show an unavailable quote rather than a London price. These reference
rates are not billing data. Manual hourly overrides apply to the selected
instance and are identified separately. The comparison uses list/reference
prices, not the override. All estimates exclude EBS, public IPv4, data
transfer, AI, taxes, discounts and any other account charges.

## Workspace budget monitoring

Open **Settings → Costs → Budget alerts**. Scope is independent of EC2 power:

- **Only this workspace (default):** two monthly alerts, $25 total and $8 Bedrock
  by default, for billing line items attributed to this installation's unique
  `CloudDevServer2` tag. The Bedrock budget is a subset of the total budget.
- **Disabled:** removes only the two managed budget resources, not other AWS
  budgets or any workspace resources. Runtime and managed AI limits still work.
- **AWS billing account:** explicitly opt in to unfiltered billing-account costs
  (and all Bedrock costs); a management/payer account can include linked members.
  This is not a linked-account-specific budget.

Save and approve the plan. It is safe to change scope or limit while compute is
running. Setup installation approval also authorizes the selected budget
preferences; merely deploying the management stack does not create budgets.
The lifecycle worker reconciles the two named alert-only budgets on idle ticks;
check the status for pending, verified or unavailable. It retries billing failures
independently of the EC2 lifecycle and never falls back to account-wide filters.
No Budget Actions, automatic IAM/SCP restrictions or account-level resources
are modified. Notifications are sent to the installation invitation email at
80% and 100%. AWS Budgets may enable Cost Explorer if it is the account's first
budget; budget/tag configuration is not a spending limit. Do not attach your own
Budget Actions to these two app-owned alert resources.

**One-time billing setup:** From AWS Billing and Cost Management, open
**Cost allocation tags**. In a standalone account or the Organizations
management/payer account, activate the resource tag `CloudDevServer2`.
Also activate the IAM principal tag `CloudDevServer2` once it appears. The
instance role is tagged automatically; AWS documents IAM-principal cost
attribution for Bedrock Runtime Chat Completions, so no per-model application
inference profiles are required. For externally created and compatible
application inference profiles, an identical resource tag can attribute their
costs too; the app does not create, tag, or delete other profiles.

The scope uses an OR expression for the resource and IAM principal tags, so
a line item with both tags is not counted twice. Bedrock adds a service filter.
The IAM principal tag may appear only after an initial Bedrock API call.
The account owner should allow billing activation/data propagation time.
The app deliberately lacks permissions to activate account-wide billing tags,
read arbitrary Cost Explorer data, or control other budgets. Member accounts
may need their payer administrator to activate tags. Reports include only
attributed billing data: some services, previous usage, shared charges, tax,
discounts, direct provider accounts and unactivated tags can be omitted.
A zero attributed value is not proof of a zero bill. The exact combined
AWS Budgets filter and live billing attribution still require live validation.
If AWS rejects the filter, the controller reports it unavailable (rather
than automatically widening the scope).

**Existing V2 installations:** update the reviewed CloudFormation template in
place using the new release installer file (no stack deletion). IAM, tags and
the legacy CloudFormation-managed account-wide budgets change, so ordinary
controller-only updates cannot perform this migration. Wait for
`UPDATE_COMPLETE`; CloudFormation removes the previous
`clouddev2-<id>-total` and `clouddev2-<id>-ergo` resources. If a custom
controller release was active, update it to the matching release from
Maintenance. Review and approve budget settings once after the upgrade; the
worker creates only `clouddev2-<id>-cost-total` and
`clouddev2-<id>-cost-bedrock` using the same installation ID. The names are
distinct so CloudFormation cannot delete the replacement budgets during the
migration. If the update is rolled back, inspect the two legacy and two new
names rather than touching another workload's budgets. No workspace rebuild
or signup is required.

**Full stack removal:** use Disabled and wait for the managed alerts to be
removed before deleting the CloudFormation stack. The worker-managed budgets
are not CloudFormation resources, so otherwise they could remain after stack
deletion. If necessary, remove only those two exact `-cost-total` /
`-cost-bedrock` budget names in AWS Billing. Never delete unrelated budgets.

AWS documentation: [budget filters](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-create-filters.html),
[activation of resource cost allocation tags](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/activating-tags.html),
[Bedrock IAM principal attribution](https://docs.aws.amazon.com/bedrock/latest/userguide/cost-mgmt-iam-principal-tracking.html).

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
budget readings are refreshed every five minutes while running and
every fifteen minutes while stopped (sooner when budget settings or reconciliation status change). When cost and usage displays are disabled
and no Hub idle/notification policy needs prompt diagnostics, passive diagnostics
are reduced to fifteen minutes. The safety and lifecycle worker still runs
every minute. Inactive update checks no longer use a separate scheduled worker;
updates wake the separately privileged updater only when needed. Configure
manual/less frequent diagnostics in Runtime & backups → Advanced settings; idle stop and
completion notifications still request five-minute diagnostics when enabled.
Updates use immutable releases from the pinned repository and SHA-256 checks;
new installs need no release signing key or dedicated KMS key charge.
Existing retained legacy signing keys may still incur charges. Successful periodic Lambda system logs are suppressed, preserving
warnings/errors, application logs and durable job history. Legacy noncurrent
catalogue object versions expire after 90 days; current catalogues and verified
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
If transitioning from the old signed-package format, roll back to the built-in controller before the stack update (see the installation guide);
open `/recovery` to reach the new built-in UI. Save feature settings to apply
the feature-aware Hub to an existing running workspace. Do not change the
stack and run a managed update concurrently.

This implementation has local simulated AWS and real authenticated local HTTP
regression tests. The stack and SSM scripts still require acceptance in an
isolated AWS installation, including actual service transitions, Tailscale
routes, device UI, credit-mode updates and billing verification. No AWS changes
are made just by committing source or the generated installer to GitHub.


### Faster software updates

The lifecycle worker still performs the independent safety check every minute.
While an approved update is active, it now advances consecutive persisted
steps in a bounded burst, rather than waiting a minute between every phase.
On existing deployments the faster lifecycle worker also drives the legacy
immutable backend updater through short synchronous calls. The lifecycle
worker must release its reserved concurrency slot before a candidate lifecycle
worker's health check, so that phase still uses the ordinary asynchronous
dispatch and may require another safety tick.

A stack installed or updated with the newer CloudFormation template also has
an immediate, installation-scoped update wake and a faster immutable updater.
The API can only invoke the existing lifecycle worker's live alias; it cannot
publish or change Lambda code. The immutable updater still only handles the
existing reviewed actions. No second periodic trigger, new compute instance,
or always-running service is needed. Retry and health-check delays from AWS
and workspace tool installation time remain variable.

Release publishing also preserves the exact previously verified package and
version of each unchanged component. For example, changing only the controller
does not require redeploying either backend Lambda. Every new immutable
release still includes a complete catalogue, so skipping releases is safe.
The longer but bounded update burst uses short backoff while AWS prepares
candidate code, rather than deferring an otherwise ready update to the next
minute. The normal Lambda timeout and independent safety timer remain in place.
No additional always-running resources are required.
