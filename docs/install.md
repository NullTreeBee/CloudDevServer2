# Phone-first installation preview

The installer is generated locally from reviewed source; currently no live
AWS validation has been run. Use only an isolated V2 test installation, with
an explicit spending limit and authorization. It does not modify V1.

## One-time setup

1. Download `installer/clouddev2-bootstrap.json` to the phone's Files app.
2. Sign in to AWS in Safari, open CloudFormation and choose the desired region
   (the initial intended target is Europe (London), eu-west-2).
3. Create stack → with new resources → Upload a template file → choose the JSON
   from Files. The template is larger than the inline TemplateBody limit;
   CloudFormation's upload flow can use an S3 template object.
4. Use a distinct stack name, e.g. `clouddev2-test`, and a unique lowercase
   8–16-character InstallationId, plus your Cognito invitation/budget email.
   Leave Ergo disabled unless you accept global inference and billing.
   Leave ReleaseModulus blank unless you have a trusted release-signing key.
5. Review all IAM capabilities, resource creation and estimated costs before
   submitting. This creates persistent billable EBS storage, a DynamoDB table,
   release bucket and other serverless services even before creating EC2.
   AWS Budgets emails are alerts, not hard spending caps.
6. Wait for CREATE_COMPLETE. Open Outputs → ControllerURL. Complete the Cognito
   invitation, temporary password change and authenticator-app MFA enrollment.
   Safari → Share → Add to Home Screen. No AWS keys or passwords are entered
   into the controller.

## Workspace

Configure desired settings, review the plan and approve it. Choose Install,
approve and leave the controller open or close it; the scheduled runner
continues. Bootstrap normally takes several minutes. The instance is not
accessible until private enrollment.

In the Tailscale admin console create a separate `tag:clouddev2-server` and
narrow grants allowing your account to reach TCP 22, 8445, 8446 and 8447 on that tag.
Configure Tailscale SSH rules for the intended local user `dev`, not root or
an unrestricted group. Enable MagicDNS and HTTPS certificates if required.
Generate a short-lived, one-use, tagged auth key. Enter it directly in the
controller's Workspace enrollment form, never in chat or source control.
The key is sent over HTTPS to SSM SecureString, retrieved only by the host's
fixed enrollment task and removed after use. Revoke unused keys if pairing
fails. Do not enable Tailscale Funnel.

After pairing, OpenCode, VS Code and Files private links appear. The host generates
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

## Signed software releases

The installer can pin a trusted publisher RSA-3072 or RSA-4096 public modulus.
The publisher keeps its private key outside the repository and signs with:

```sh
python3 tools/sign-controller.py --key /private/publisher.pem --version 2.0.1 --output controller-release.json
openssl rsa -in /private/publisher.pem -noout -modulus
```

Use the lowercase hex modulus (without `Modulus=`) at first installation.
Only use a trusted publisher; its signed JavaScript executes in the authenticated
controller origin. Import the signed JSON file from Files, review and approve.
The runner verifies signature and digest again, switches a private S3 release
pointer and retains previous releases. A signing key is not supplied with this
repository, and blank disables imports. Use the built-in recovery controller
to roll back if an imported UI fails. The same form can import individually signed backend and workspace-tool release
packages:

```sh
python3 tools/sign-release.py --key /private/publisher.pem --version 2.1.0 --component api --output api-release.json
python3 tools/sign-release.py --key /private/publisher.pem --version 2.1.0 --component runner --output runner-release.json
python3 tools/sign-release.py --key /private/publisher.pem --version 2.1.0 --component opencode --tool-version 2.6.7 --sha256 VERIFIED_ARCHIVE_SHA256 --output opencode-release.json
```

For a tool release, supply the verified SHA-256 of the upstream Linux x64
archive of the exact version. The fixed SSM task downloads the known upstream
archive over HTTPS, checks the hash, extracts and runs candidates as dev, and
switches the service executable link. It restarts only that tool and attempts
to restore the prior link if health fails. A previously signed tool package can
be re-imported to downgrade. Tool installations are on the compute root disk;
compute rebuild returns to the bundled versions. No arbitrary shell input is
accepted by management API. The API and runner are upgraded separately with a
compatible version-1 state/API contract. The dedicated updater cannot modify
IAM, its own code, networking or recovery code. A health marker checks that
a candidate imports and runs; it is not a comprehensive live AWS smoke test.
Rollback uses the previous published Lambda version, not a mutable tag.
Keep the trusted key offline or in a trusted separate environment. A phone user
only downloads and imports signed packages from Files. Never store the private
key on the development host, in the controller, or in GitHub. The built-in
recovery route uses a separately provisioned API if the main API is broken.

If your account has not yet configured a release key, signing/import is
disabled. For first setup, create or appoint a trusted publisher and provide
only the public modulus in CloudFormation. IAM, new resource types, region
and network changes, as well as changes to the immutable recovery/updater
functions themselves, need a separately authorized AWS change.

## Live acceptance gate (not run yet)

- CloudFormation validate-template / create in a distinct V2 installation; confirm
  resource policies, IAM conditions, Cognito email invitation and MFA.
- Sign in from iPhone, add to Home Screen, test logout/token expiry, start/stop,
  configure a stopped host, and verify state after closing/reopening the app.
- Install, verify exact AMI/instance profile/tag, encrypted disk, no inbound
  security group rule, IMDS restrictions, unprivileged dev, SSM health and
  Tailscale private links. Check both web tools and SSH from the phone.
- Confirm budgets and per-model access, UTC monthly runtime and session stop.
- Test snapshot, compute destroy, reinstall, restore, original-volume retention.
- Test signed-release import for each component, rejection of tampered packages, candidate health and rollback from the recovery API; test actual upstream tool archives.
- Test private file operations, storage diagnostics and confirmed deletion of disposable retained resources.
- Test restart during each operation, expired plan, duplicate requests and
  ambiguous AWS responses. Review cost, quotas and permissions before daily
  usage. Do not expose development tools to the public internet.
