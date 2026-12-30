# Architecture and acceptance roadmap

V2 uses an independent serverless management plane. The current implementation
uses a single self-contained CloudFormation installer, an HTTP API serving a
public static login shell plus JWT-protected operations, a private S3 signed
release bucket, Cognito with MFA and invite-only users, DynamoDB conditional
revisions, and a scheduled reserved-concurrency Lambda runner. It invokes
allowlisted AWS APIs directly; there is no GitHub runner or arbitrary build
command. This differs from the initial proposed CloudFront/Step Functions/
CodeBuild/Terraform architecture to minimize deployment dependencies and avoid
a general-purpose infrastructure deployment role.

The management stack creates a distinct network, security group without public
ingress, initial encrypted workspace disk, separate instance profile, budget
alerts and logs. The controller uses administrator access tokens, not AWS
credentials. The development role does not have deployment permissions.
Tailscale enrollment is a fixed SSM document that consumes a short-lived
SecureString. All release files and state are private. Root bootstrap maintains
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

Signed releases use an installation-specific KMS RSA signing key (non-exportable), a signed catalogue and content-addressed
private S3 storage. The browser shell has an independent built-in recovery
view and recovery API. A separate scheduled immutable updater can publish code
only to the two known Lambda functions (API and runner), test a candidate health
marker, then compare-and-swap its live alias. Previous published versions allow
rollback. This deliberately does not grant new IAM privileges or general
CloudFormation execution. Tool updates use a fixed SSM document that rechecks
the signed payload and the pinned upstream archive digest; candidates run as
dev and service links are rolled back on failed health where possible.
An explicitly authorized publisher can publish signed packages; runtime roles only retrieve the public key. No signing private key is shipped. The fixed Codex setup document and signed tool updater run the full package installer under dev; versioned package selection, configuration and chat history persist on the encrypted workspace disk. Remote control is opt-in and no new public listener is created. Signed JavaScript and Lambda code are trusted
publisher code. New privileges, resource types, network/region changes and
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
The immutable updater also supports signed, verified changes to existing
Lambda log retention and API default rate/burst with bounded rollback.

## Current implementation gates

- [x] Isolated V2 repository and non-secret configuration / plan rules.
- [x] Generated management infrastructure template and mobile controller.
- [x] API authorization, conditional job approvals, AWS-native typed runner
  with provisioning, power control, configuration and budget updates.
- [x] Private Tailscale enrollment, V1 workspace bootstrap port, SSH instructions.
- [x] Snapshot / scheduled backup / compute teardown / restore, signed UI updates and rollback,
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
- [x] Automatically provisioned signing key, signed catalogue, typed infrastructure controls and rollback.
- [ ] Live provider-specific tool call and streaming validation, real phone-only production acceptance.
- [ ] OpenCode agent-task concurrency, exact external-provider cost integration, and separately authorized arbitrary infrastructure changes.

No automatic deployment workflows exist. V1 remains outside the V2 resource
namespace. Never use live account credentials in local tests or repository files.
