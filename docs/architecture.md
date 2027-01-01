# Architecture and acceptance roadmap

V2 uses an independent serverless management plane. The current implementation
uses a single self-contained CloudFormation installer, an HTTP API serving a
public static login shell plus JWT-protected operations, a private S3 release staging bucket, Cognito with MFA and invite-only users, DynamoDB conditional
revisions, and a scheduled reserved-concurrency Lambda runner. It invokes
allowlisted AWS APIs directly; no GitHub runner or arbitrary build
command is needed at runtime. This differs from the initial proposed CloudFront/Step Functions/
CodeBuild/Terraform architecture to minimize deployment dependencies and avoid
a general-purpose infrastructure deployment role.

The management stack creates a distinct network, security group without public
ingress, initial encrypted workspace disk, separate instance profile, budget
alerts and logs. The controller uses administrator access tokens, not AWS
credentials. The development role does not have deployment permissions.
Tailscale enrollment is a fixed SSM document that consumes a short-lived
SecureString. The controller can preview an append-only HuJSON policy update,
apply it conditionally with the Tailscale ETag, enable DNS/HTTPS and create a
one-use enrollment key. The administrative token is request-only. Optional
workload identity trusts only the lifecycle worker role and its exact audience;
its short-lived exchange token can create tagged auth keys, not edit policy.
All staged enrollment keys, release files and state are private. Root bootstrap maintains
a secondary runtime check; the durable UTC-month management meter persists
through compute deletion.

The typed job model records desired configuration and exact plan digest. It
does not generate a Terraform plan or a general CloudFormation change set.
Approvals expire, operations use conditional revisions, and instance launch
uses a stable EC2 client token. Backups are required before compute teardown.
Failure can leave a partial AWS operation; a reconciliation loop retries
bounded steps and reports an error, but live failure-recovery validation is
required. Retained disks, snapshots and controller services incur ongoing AWS
costs; alerts aren't spending caps.

Versioned immutable GitHub Releases contain a catalogue and packages.
A reviewed installer pins the repository name and numeric ID, and the API
verifies GitHub's SHA-256 asset digests. AWS provisions no dedicated signing
key. Only selected, verified
packages are staged in content-addressed private S3; the installed controller
continues serving without access to GitHub. The browser shell has an independent
built-in recovery view and recovery API. The existing one-minute lifecycle
worker dispatches a separate immutable updater only for active update jobs.
The updater can publish code
only to the two known Lambda functions (API and runner), test a candidate health
marker, then compare-and-swap its live alias. Previous published versions allow
rollback. This deliberately does not grant new IAM privileges or general
CloudFormation execution. Tool updates use a fixed SSM document that rechecks
the approved package digest and the pinned upstream archive digest; candidates run as
dev and service links are rolled back on failed health where possible.
GitHub Actions tests and builds a draft release, uploads all assets, then
publishes it automatically with its built-in token. A scoped
read-only GitHub token is needed only to discover/download private releases,
and is held in a standard encrypted Parameter Store entry accessible only to
the authenticated management API and recovery API. The fixed Codex setup
document and tool updater run the full package installer under dev; versioned
package selection, configuration and chat history persist on the encrypted
workspace disk. Remote control is opt-in and no new public listener is created.
Released JavaScript and Lambda code are trusted repository code. Unlike an
independent publisher signature, the trust model depends on GitHub HTTPS,
immutable release metadata, repository security and scoped staging IAM.
New privileges, resource types, network/region changes and
updater/recovery changes still need a separately authorized stack update.

The development hub extends the separate localhost Files service under dev, reached only via
Tailscale Serve over 8447 with its own authenticated session. File operations
cannot follow symlinks, escape the workspace root or overwrite existing files.
The controller has no access to workspace file contents or web-tool passwords.
The Hub adds typed Git actions, worktrees, persistent private agent metadata and an official stdio Codex app-server client. It runs entirely on EC2; only bounded activity counters cross the SSM diagnostics boundary. Preview listeners bind to four separate loopback ports and Tailscale HTTPS origins. The runner can publish generic completion-count messages to its dedicated SNS topic, retrieve public EC2 list pricing and request a locally rechecked opt-in idle stop through fixed documents. The private preview proxy does not relay management credentials. See [Development Hub](development-hub.md).
Diagnostics expose allowlisted service state, memory, load, disk percentages, Codex version and sanitized token counters. A bounded, cancellable earlier stop schedule persists in the state table and never overrides hard runtime limits.
The AI gateway listens on localhost as a dedicated non-root user; root-owned
provider settings and encrypted SSM SecureStrings hold secrets, not dev or
the browser. Fixed provider destinations prevent arbitrary managed API URLs.
The gateway enforces request concurrency, RPM and an approximate reserved
TPM budget, and backs off on 429. It supports Chat Completions-compatible
models and does not claim compatibility with every provider feature.
The immutable updater also supports verified changes to existing
Lambda log retention and API default rate/burst with bounded rollback.

## Current implementation gates

- [x] Isolated V2 repository and non-secret configuration / plan rules.
- [x] Generated management infrastructure template and mobile controller.
- [x] API authorization, conditional job approvals, AWS-native typed runner
  with provisioning, power control, configuration and budget updates.
- [x] Private Tailscale enrollment, V1 workspace bootstrap port, SSH instructions.
- [x] Snapshot / scheduled backup / compute teardown / restore, verified UI updates and rollback,
  optional CLI, runtime and usage display.
- [x] Development Hub: local Git and worktrees, browser Codex conversations and reviews, scoped previews, completion notices, pricing and idle controls.
- [ ] Live isolated AWS deployment and IAM validation.
- [ ] Real iPhone/browser and Tailscale end-to-end acceptance.
- [x] Signed API/runner upgrades, version alias activation and prior-version rollback.
- [x] Signed OpenCode/VS Code upgrades, common private file operations,
  storage diagnostics, and confirmed deletion of retained resources.
- [ ] Validate the fixed SSM docs, upgrade health, failure reconciliation and
  AWS permissions on a disposable V2 workspace.
- [x] Provider management, fixed inference gateway, local rate control, model discovery, and reported usage.
- [x] GitHub Release distribution, pinned publisher verification, typed infrastructure controls and rollback.
- [ ] Live provider-specific tool call and streaming validation, real phone-only production acceptance.
- [ ] OpenCode agent-task concurrency, exact external-provider cost integration, and separately authorized arbitrary infrastructure changes.

No automatic deployment workflows exist. V1 remains outside the V2 resource
namespace. Never use live account credentials in local tests or repository files.
