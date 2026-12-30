# Mobile-first architecture and implementation plan

## Boundaries and installation

A user's AWS account owns every resource. First-time installation requires an
authorized AWS principal; a phone-friendly, reviewed CloudFormation launch
template is the initial target. Existing AWS CLI sessions may be supported as
an alternative. The controller must never request an AWS root or IAM password,
or require the user to create long-lived access keys. Tailscale pairing is a
separate guided step with narrowly scoped, short-lived enrollment credentials.
No secrets in configuration JSON, URL parameters, browser caches, logs,
Terraform plans rendered in the app, or release packages.

An installation has a unique ID and a V2-specific resource namespace, separate
from all V1 resources. A managed update must verify account, region and
installation identity before touching anything. Installing V2 must be
non-disruptive; V1 migration, if offered, is explicit and backup-first.

## Permanent management plane

- CloudFront with HTTPS and origin access control to a private S3 bucket;
  versioned controller files and atomic release switching. The static shell
  contains no account data or secrets. Public reachability of this shell is
  a proposed design, not an approved deployment change.
- Cognito MFA, no open registration, enrollment and approved administrator
  membership. The API checks authorization for every request; privileged
  mutations require recent authentication and explicit review.
- An HTTP API and narrow Lambda roles. Browser tokens cannot run builds, assume
  deploy roles, modify IAM, invoke arbitrary Lambda functions or read state.
- A durable job and configuration store (DynamoDB proposed), conditional revision
  writes, idempotency keys, one active mutating job per installation, an audit
  trail, and status polling. Jobs run independently of the client connection.
- A Step Functions orchestrator and disposable CodeBuild runners for reviewed
  Terraform operations. Roles are separate for planning, applying, workload
  signing and controller publication. Build inputs must be typed and allowlisted,
  never arbitrary commands, user-controlled Terraform source or mutable URLs.
- Encrypted, versioned remote state and locking. State and binary plan artifacts
  are strictly private; the UI receives a redacted summary only.
- Versioned, signed release manifest and artifacts, with verified digests and
  restrictive publisher permissions. No runtime connection to GitHub.
- Permanent cost alerts, immutable audit history and runtime accounting survive
  the loss of a workspace. Budget alerts are not hard spending caps.

## Disposable workspace plane

- A supported encrypted EC2 instance and separately managed encrypted workspace
  volume. No public inbound access; tools and SSH reachable through Tailscale.
- Existing OpenCode, VS Code, private files API, tool setup, token generation,
  runtime meter and security hardening to be ported from V1 following review.
- The dev user remains unprivileged; administration uses a separate user.
  No deployment credentials in the development environment.
- Explicit data retention and snapshot policies. Rebuild preserves workspace data
  by default; irreversible deletion requires a separately acknowledged action.
- Model concurrency defaults to one; the config field is not an enforced
  OpenCode concurrency limit until the corresponding adapter is implemented.

## Lifecycle contract

Ordinary infrastructure or software changes:

1. Request a typed operation with the current configuration revision.
2. Create an exclusive durable job and verified release reference.
3. Plan on an isolated runner. Validate the complete plan against the allowed
   resources and installation boundary. Store the exact plan under a private
   immutable key and record its digest, expiry and redacted effects.
4. Present the effects in the controller. Indicate disruption, replacement,
   estimated costs and data risk. Require fresh admin authentication plus
   acknowledgement of any destructive operations and required backups.
5. Apply only the approved plan bytes and verified release, never replan
   automatically. Check the config revision and approval expiry again.
6. Verify actual health and record the final result. Failed/ambiguous applies
   require reconciliation; do not blindly rerun. Rollback is a newly validated
   operation using prior artifacts, not a promise to undo data loss.

Initial pure Python rules model job transitions; they do not implement real
authentication, database concurrency, orchestration, release signing, AWS
authorization or backups. These are required before enabling lifecycle routes.

Separate start/stop actions should use narrow direct management permissions and
be mutually exclusive with incompatible lifecycle jobs. They must enforce
monthly/session allowances in the durable plane. Replacing a root volume cannot
reset the durable monthly allowance.

Controller updates must retain the ability to authenticate and recover, using
compatible API versions, signed artifacts, health gates, previous static release
and deployed Lambda version. The last working controller remains recoverable.
Full management-plane removal or failure has a separate AWS-console recovery
path usable from a phone.

## Milestones and acceptance gates

- [x] Separate private repository, portable config and validated job transitions,
  initial reuse of two workspace components with offline tests.
- [ ] Permanent AWS management stack: private origin, authentication, no public
  operations, independent state and versioned releases. Deploy/test in isolated
  environment only.
- [ ] Durable job store and authenticated API. Verify authorization, idempotency,
  concurrency and stale approvals.
- [ ] AWS-native orchestration and isolated workspace infrastructure. Enforce
  plan scope, artifact integrity, role boundaries, data retention and budgets;
  ensure reset/destroy cannot touch the management plane or V1.
- [ ] Mobile controller and guided first-time setup. No desktop-only flows;
  no fake success indicators, persisted secrets or reliance on the EC2 host.
- [ ] Workspace and management upgrades, rollback, backups, recovery and
  optional CLI against the same API.
- [ ] End-to-end acceptance: fresh AWS account bootstrap from a phone, deploy,
  connect, stop, reopen controller, change configuration, back up, upgrade
  controller and workspace, destroy/reinstall workspace, recover failure.
  Validate costs and phone usability before declaring production readiness.

## Verification rules

Test pure rules offline first. Test real policies and deployment in a distinct
V2 test installation, with separately authorized AWS access and spending
limits. Do not run install, migration, or destructive operations on V1.
