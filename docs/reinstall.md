# Reset and reinstall

Use **Settings → Infrastructure → Reset & reinstall** in the phone controller.
Update the management API, lifecycle worker and controller first. New stack
templates also include the narrowly scoped permission to remove obsolete AI
credentials during a factory reset. Older stacks use their existing fixed
provider configuration document to clear them; if that document fails, update
the stack to the current installer before retrying provider setup.

| Option | System disk | Workspace disk | Controller |
|---|---|---|---|
| Reinstall server | Replaced | Preserved | Preserved |
| Factory reset | Replaced | New encrypted 40 GiB disk; old disk retained | Preserved |
| Reinstall everything | Replaced | Old disk and recovery snapshot retained; new installation gets a fresh disk | Replaced |

Save and commit active work before any reset. A running workspace stops
normally, a completed snapshot is recorded, storage is detached and only then
is the old instance terminated. Reinstallation starts a new instance and
checks its bootstrap and configured tools. The approved operation continues
after closing the phone controller. A failed installation can be investigated
in Activity; if compute was removed, install again using the active persistent
disk or restore the recorded snapshot. Files outside the persistent workspace
(e.g. arbitrary root-system modifications) are not retained. Factory reset
restores recommended machine, storage, feature and AI settings; budget and
runtime limits remain in force. Local managed-AI token counters reset with a
fresh disk. Tailscale may require enrollment again. Review and delete obsolete
retained volumes/snapshots in Maintain when satisfied; they remain billable.

## Reinstall the entire AWS deployment from your phone

This is a separate AWS-authorized recovery utility, because the controller
must not have permission to destroy its own account infrastructure. It does
not use GitHub authentication, access keys, or a laptop.

1. Sign in to AWS on your phone, select the region containing the existing V2
   stack, and open **CloudShell**. Finish or cancel pending controller jobs.
   Save any unsaved work. The utility refuses non-V2 stacks, inconsistent
   workspace ownership and termination-protected stacks.
2. In the public repository, open **Releases → Latest** and download or copy
   the version tag. Run the following command in CloudShell, replacing
   `2.0.16` with the release that contains this utility or a later release.
   For a different stack or region, replace those two values also.

   ```sh
   curl -fsSLo reinstall.py https://raw.githubusercontent.com/NullTreeBee/CloudDevServer2/v2.0.16/tools/reinstall.py
   python3 reinstall.py --stack clouddev2 --region eu-west-2
   ```

3. Inspect the displayed account, region, stack, instance and disk identities.
   Type the exact **REINSTALL** confirmation shown by the utility to approve.
   It validates the stable immutable release and installer SHA-256, stages it
   privately in S3 and validates the CloudFormation template before freezing
   the old controller. The new stack uses the original invitation email and
   Bedrock authorization setting, but has fresh controller settings and runtime
   counters; review your budget limits during the new setup. No other installations are targeted.
4. Wait for the new controller URL. If CloudShell disconnects, keep the journal
   in its home directory and run:

   ```sh
   python3 reinstall.py --stack clouddev2 --region eu-west-2 --resume
   ```

   The saved journal pins the approved account, original resource IDs, release
   version/checksum and completed steps. Do not run another reinstall in
   parallel. If AWS rejects a CloudFormation operation, review that stack's
   Events before resuming. A failed replacement stack may need deletion before
   the utility can retry. The old controller is deliberately frozen after
   approval and unavailable once its stack has been deleted.
5. Sign in using the new Cognito invitation, add the new controller to your
   Home Screen and follow Workspace setup. The old controller URL and Cognito
   session cannot be reused. Retire stale Tailscale machines after confirming
   the new connection works.

Only the selected installation's runtime and two named budget alerts are
removed. The old EBS disks and backup, DynamoDB recovery state and S3 release
cache remain intentionally retained and can continue to incur costs. Once the
new deployment is verified and anything needed is recovered, use the old
resource IDs printed in CloudShell to remove those resources explicitly in AWS.
For a disposable/test deployment, supply `--purge-management` on the initial command to remove the old state table and all versions in the old release-cache bucket automatically after the replacement responds. A separate explicit confirmation is required. This does not delete EBS disks or snapshots. The temporary staging bucket and old installation-specific SSM parameters are
removed automatically after successful replacement. No general administrator
role, scheduled service or additional permanent AWS component is installed.

The utility and controller operations have local mocked tests; a full live
CloudShell teardown/reinstall must still be acceptance-tested in a disposable
AWS installation. A factory reset is not secure erasure: old backups and disks
remain recoverable by authorized AWS administrators.
