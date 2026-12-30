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

Signed UI releases use a pinned trusted RSA public key, a content-addressed
private release store and a built-in recovery shell. The imported JavaScript
is trusted publisher code. No signing private key is shipped. Backend or
permission changes still require a separate AWS-authorized stack update;
they are not silently granted through the controller.

## Current implementation gates

- [x] Isolated V2 repository and non-secret configuration / plan rules.
- [x] Generated management infrastructure template and mobile controller.
- [x] API authorization, conditional job approvals, AWS-native typed runner
  with provisioning, power control, configuration and budget updates.
- [x] Private Tailscale enrollment, V1 workspace bootstrap port, SSH instructions.
- [x] Snapshot / compute teardown / restore, signed UI updates and rollback,
  optional CLI, runtime and usage display.
- [ ] Live isolated AWS deployment and IAM validation.
- [ ] Real iPhone/browser and Tailscale end-to-end acceptance.
- [ ] Controller-based backend and infrastructure template upgrades with a
  separately scoped, signed release engine and exact change-set approval.
- [ ] Signed workspace-tool release updates, automated backup scheduling,
  configurable enforced agent concurrency, private file browser, automated
  reconciliation/rollback after failures, full phone-only production lifecycle.

No automatic deployment workflows exist. V1 remains outside the V2 resource
namespace. Never use live account credentials in local tests or repository files.
