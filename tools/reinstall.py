#!/usr/bin/env python3
"""Phone-friendly full deployment replacement from an authorized AWS CloudShell.

No GitHub or AWS keys are requested. Keep the private journal until finished.
Only CloudDevServer2 resources discovered from one exact stack are managed.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import urllib.request
import uuid

REPO = "NullTreeBee/CloudDevServer2"
REPO_ID = 1518455212
TERMINAL = {"succeeded", "failed", "cancelled"}
FUNCTIONS = ("ApiFunction", "RunnerFunction", "RecoveryFunction", "UpdaterFunction")
REQUIRED = {"State", "Releases", "WorkspaceDisk", "Subnet", "Tick", *FUNCTIONS}


def aws(region, *args, missing=()):
    result = subprocess.run(["aws", *args, "--region", region, "--output", "json", "--no-cli-pager"],
                            capture_output=True, text=True)
    if result.returncode:
        if any(code in result.stderr for code in missing):
            return None
        raise RuntimeError(result.stderr.strip() or "AWS command failed")
    return json.loads(result.stdout) if result.stdout.strip() else {}


def download(url, maximum):
    req = urllib.request.Request(url, headers={"User-Agent": "CloudDevServer2-reinstall"})
    with urllib.request.urlopen(req, timeout=30) as response:
        data = response.read(maximum + 1)
    if len(data) > maximum:
        raise ValueError("Release asset too large")
    return data


def verify_controller_shell(page):
    """Recognise both the branded controller and older pinned releases."""
    if not any(title in page for title in (b"<title>Dev Workshop</title>", b"<title>Cloud Dev Server</title>")):
        raise ValueError("Replacement controller shell not verified")


def release(version=None):
    api = "https://api.github.com/repos/" + REPO
    repo = json.loads(download(api, 100000))
    if repo.get("id") != REPO_ID:
        raise ValueError("Unexpected repository identity")
    if version and not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Invalid release version")
    metadata = json.loads(download(api + ("/releases/tags/v"+version if version else "/releases/latest"), 300000))
    tag = metadata.get("tag_name", "")
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag) or metadata.get("immutable") is not True or metadata.get("draft") or metadata.get("prerelease"):
        raise ValueError("A stable immutable release is required")
    if version and tag != "v"+version:
        raise ValueError("Release version mismatch")
    assets = [a for a in metadata["assets"] if a["name"] == "clouddev2-bootstrap.json"]
    if len(assets) != 1:
        raise ValueError("Installer asset missing")
    a = assets[0]
    data = download("https://github.com/"+REPO+"/releases/download/"+tag+"/clouddev2-bootstrap.json", 1000000)
    digest = hashlib.sha256(data).hexdigest()
    if a["size"] != len(data) or a.get("digest") != "sha256:"+digest:
        raise ValueError("Installer checksum mismatch")
    template = json.loads(data)
    if (template.get("Description") != "CloudDevServer2 isolated mobile management plane (preview)"
            or not REQUIRED <= template["Resources"].keys()
            or set(template["Parameters"]) != {"AdminEmail", "AllowBedrock"}):
        raise ValueError("Unsupported installer layout")
    return tag[1:], digest, data


def outputs(stack):
    return {x["OutputKey"]: x["OutputValue"] for x in stack.get("Outputs", [])}


def describe(region, stack):
    result = aws(region, "cloudformation", "describe-stacks", "--stack-name", stack,
                 missing=("does not exist",))
    return result["Stacks"][0] if result else None


def owned(region, install, subnet):
    filt = "Name=tag:CloudDevServer2,Values="+install
    instances = aws(region, "ec2", "describe-instances", "--filters", filt,
        "Name=instance-state-name,Values=pending,running,stopping,stopped,shutting-down")
    instances = [i for r in instances["Reservations"] for i in r["Instances"]]
    if len(instances) > 1 or any(i["SubnetId"] != subnet for i in instances):
        raise ValueError("Unexpected workspace instances; refusing to change any")
    volumes = aws(region, "ec2", "describe-volumes", "--filters", filt)["Volumes"]
    return instances, volumes


def inventory(region, stack_name):
    account = aws(region, "sts", "get-caller-identity")["Account"]
    stack = describe(region, stack_name)
    if (not stack or stack["StackStatus"] not in {"CREATE_COMPLETE", "UPDATE_COMPLETE", "UPDATE_ROLLBACK_COMPLETE"}
            or stack.get("EnableTerminationProtection")):
        raise ValueError("Choose a completed CloudDevServer2 stack without termination protection")
    if stack["Description"] != "CloudDevServer2 isolated mobile management plane (preview)":
        raise ValueError("Not a CloudDevServer2 stack")
    info = outputs(stack)
    install = info.get("InstallationId", "")
    if not re.fullmatch(r"[a-z0-9]{8,16}", install) or info.get("ReleaseRepository") != REPO:
        raise ValueError("Unexpected installation identity")
    if stack["StackId"].split(":")[4] != account:
        raise ValueError("Unexpected AWS account")
    resources = {r["LogicalResourceId"]: r["PhysicalResourceId"]
                 for r in aws(region, "cloudformation", "list-stack-resources", "--stack-name", stack["StackId"])["StackResourceSummaries"]}
    if not REQUIRED <= resources.keys() or info["ReleaseBucket"] != resources["Releases"]:
        raise ValueError("Unsupported stack layout")
    item = aws(region, "dynamodb", "get-item", "--table-name", resources["State"],
        "--consistent-read", "--key", json.dumps({"pk":{"S":install}})).get("Item")
    state = json.loads(item["document"]["S"]) if item else {}
    if (any(j["status"] not in TERMINAL for j in state.get("jobs", []))
            or state.get("update_queue") or state.get("stop_requested") or (state.get("tailscale_setup_lock") and time.time()-state["tailscale_setup_lock"].get("at",0)<90)):
        raise ValueError("Finish or cancel current controller operations before reinstalling")
    instances, volumes = owned(region, install, resources["Subnet"])
    volume = state.get("volume_id") or resources["WorkspaceDisk"]
    if not any(v["VolumeId"] == volume and v["Encrypted"] for v in volumes):
        raise ValueError("Active encrypted workspace disk not found")
    instance = instances[0]["InstanceId"] if instances else None
    if state.get("instance_id") != instance:
        raise ValueError("Workspace identity inconsistent; wait for reconciliation")
    params = {x["ParameterKey"]:x["ParameterValue"] for x in stack["Parameters"]}
    if set(params) != {"AdminEmail","AllowBedrock"}:
        raise ValueError("Unsupported stack parameters")
    return {"account":account,"stack":stack["StackId"],"name":stack["StackName"],
            "region":region,"installation":install,"resources":{k:resources[k] for k in sorted(REQUIRED)},
            "instance":instance,"volume":volume,"parameters":params,
            "disks":[{"id":v["VolumeId"],"size":v["Size"]} for v in sorted(volumes,key=lambda v:v["VolumeId"]) if v["VolumeId"] == volume or not any(a.get("Device") in {"/dev/sda1","/dev/xvda"} and a.get("InstanceId")==instance for a in v.get("Attachments",[]))]}


def save(path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        json.dump(value, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def purge_management(region, account, install, resources):
    """Explicit post-success cleanup of exactly the old stack's retained cache/state."""
    call = lambda *a, **kw: aws(region,*a,**kw)
    table = call("dynamodb","describe-table","--table-name",resources["State"],missing=("ResourceNotFoundException",))
    if table:
        tags = call("dynamodb","list-tags-of-resource","--resource-arn",table["Table"]["TableArn"])["Tags"]
        if {"Key":"CloudDevServer2","Value":install} not in tags:
            raise ValueError("Retained state ownership mismatch")
        if table["Table"]["TableStatus"] != "DELETING":
            call("dynamodb","delete-table","--table-name",resources["State"],missing=("ResourceNotFoundException",))
    bucket = resources["Releases"]
    tags = call("s3api","get-bucket-tagging","--bucket",bucket,"--expected-bucket-owner",account,missing=("NoSuchBucket",))
    if tags is None:
        return
    if {"Key":"CloudDevServer2","Value":install} not in tags["TagSet"]:
        raise ValueError("Retained release cache ownership mismatch")
    # Old bucket is versioned. Remove versions and delete markers, not just
    # current objects. AWS CLI aggregates pages; DeleteObjects permits 1000.
    versions = call("s3api","list-object-versions","--bucket",bucket,"--expected-bucket-owner",account)
    objects = [{"Key":v["Key"],"VersionId":v["VersionId"]} for k in ("Versions","DeleteMarkers") for v in versions.get(k,[])]
    for start in range(0,len(objects),1000):
        result = call("s3api","delete-objects","--bucket",bucket,"--expected-bucket-owner",account,
                      "--delete",json.dumps({"Objects":objects[start:start+1000],"Quiet":True}))
        if result.get("Errors"):
            raise RuntimeError("Some old release-cache versions could not be deleted")
    call("s3api","delete-bucket","--bucket",bucket,"--expected-bucket-owner",account,missing=("NoSuchBucket",))


def run(plan, journal, data):
    region, account = plan["region"], plan["account"]
    call = lambda *a, **k: aws(region, *a, **k)
    if call("sts", "get-caller-identity")["Account"] != account:
        raise ValueError("Wrong AWS account for this journal")
    r, install, iid, vid = plan["resources"], plan["installation"], plan["instance"], plan["volume"]
    job = plan["job"]
    bucket = "clouddev2-reinstall-"+job
    def advance(phase):
        plan["phase"] = phase
        save(journal, plan)
        print("Completed:", phase, flush=True)
    def waiter(service, name, *args):
        call(service, "wait", name, *args)
    if plan["phase"] == "approved":
        # A deterministic private staging bucket, so CloudFormation can read
        # the installer (>51 KiB) without GitHub authentication.
        if inventory(region, plan["stack"]) != plan["inventory"]:
            raise ValueError("Deployment changed since review; start a new plan")
        if call("s3api","head-bucket","--bucket",bucket,"--expected-bucket-owner",account,missing=("(404)", "Not Found")) is None:
            args = ["s3api","create-bucket","--bucket",bucket]
            if region != "us-east-1":
                args += ["--create-bucket-configuration","LocationConstraint="+region]
            call(*args)
        call("s3api","put-public-access-block","--bucket",bucket,"--expected-bucket-owner",account,
             "--public-access-block-configuration","BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true")
        with tempfile.NamedTemporaryFile() as f:
            f.write(data);f.flush()
            call("s3api","put-object","--bucket",bucket,"--key","installer.json","--body",f.name,
                 "--expected-bucket-owner",account,"--server-side-encryption","AES256")
        call("cloudformation","validate-template","--template-url",f"https://{bucket}.s3.{region}.amazonaws.com/installer.json")
        advance("staged")
    if plan["phase"] == "staged":
        # Save the original concurrency configuration before freezing all
        # controller mutation entrypoints. No admin privileges added to Lambda.
        if "concurrency" not in plan:
            plan["concurrency"] = {r[k]:call("lambda","get-function-concurrency","--function-name",r[k]).get("ReservedConcurrentExecutions") for k in FUNCTIONS}
            plan["tick_state"] = call("events","describe-rule","--name",r["Tick"])["State"]
            save(journal, plan)
        try:
            call("events","disable-rule","--name",r["Tick"])
            for fn in plan["concurrency"]:
                call("lambda","put-function-concurrency","--function-name",fn,"--reserved-concurrent-executions","0")
            # Existing invocations have <=55s timeouts. The API, runner and
            # updater cannot initiate any new jobs once frozen.
            time.sleep(65)
            if inventory(region, plan["stack"]) != plan["inventory"]:
                raise ValueError("Deployment changed while quiescing; review a new plan")
        except Exception:
            for fn, count in plan["concurrency"].items():
                if count is None:
                    call("lambda","delete-function-concurrency","--function-name",fn)
                else:
                    call("lambda","put-function-concurrency","--function-name",fn,"--reserved-concurrent-executions",str(count))
            if plan["tick_state"] == "ENABLED":
                call("events","enable-rule","--name",r["Tick"])
            raise
        advance("frozen")
    if plan["phase"] == "frozen":
        if iid:
            instances, _ = owned(region, install, r["Subnet"])
            if instances and instances[0]["InstanceId"] != iid:
                raise ValueError("Workspace identity changed")
            if instances:
                power = instances[0]["State"]["Name"]
                if power in {"pending","running"}:
                    call("ec2","stop-instances","--instance-ids",iid)
                if power != "shutting-down":
                    waiter("ec2","instance-stopped","--instance-ids",iid)
        # Idempotent backup receipt: discover the exact tagged snapshot after
        # interruption, and force completion before touching termination.
        snapshots = call("ec2","describe-snapshots","--owner-ids","self","--filters",
            "Name=tag:CloudDevServer2,Values="+install,"Name=tag:CloudDevJob,Values="+job)["Snapshots"]
        if len(snapshots) > 1 or any(s["VolumeId"] != vid for s in snapshots):
            raise ValueError("Ambiguous reinstall backup")
        snap = snapshots[0] if snapshots else call("ec2","create-snapshot","--volume-id",vid,
            "--description","CloudDevServer2 full reinstall recovery",
            "--tag-specifications",f"ResourceType=snapshot,Tags=[{{Key=CloudDevServer2,Value={install}}},{{Key=CloudDevJob,Value={job}}}]")
        waiter("ec2","snapshot-completed","--snapshot-ids",snap["SnapshotId"])
        plan["backup"] = snap["SnapshotId"]
        advance("backed-up")
    if plan["phase"] == "backed-up":
        _, volumes = owned(region, install, r["Subnet"])
        active = next(v for v in volumes if v["VolumeId"] == vid and v["Encrypted"])
        for a in active.get("Attachments",[]):
            if a["InstanceId"] != iid:
                raise ValueError("Unexpected disk attachment")
            if a["State"] == "attached":
                call("ec2","detach-volume","--volume-id",vid,"--instance-id",iid)
        waiter("ec2","volume-available","--volume-ids",vid)
        instances, _ = owned(region, install, r["Subnet"])
        if instances:
            if instances[0]["InstanceId"] != iid:
                raise ValueError("Unexpected workspace")
            if instances[0]["State"]["Name"] != "shutting-down":
                call("ec2","modify-instance-attribute","--instance-id",iid,"--no-disable-api-termination")
                call("ec2","terminate-instances","--instance-ids",iid)
            waiter("ec2","instance-terminated","--instance-ids",iid)
        advance("compute-removed")
    if plan["phase"] == "compute-removed":
        old = describe(region, plan["stack"])
        if old and old["StackStatus"] != "DELETE_COMPLETE":
            if old["StackStatus"] != "DELETE_IN_PROGRESS":
                call("cloudformation","delete-stack","--stack-name",plan["stack"])
            waiter("cloudformation","stack-delete-complete","--stack-name",plan["stack"])
        # These budget names are scoped to the original installation, never
        # account-wide budget names belonging to other workloads.
        for kind in ("total","bedrock"):
            aws("us-east-1","budgets","delete-budget","--account-id",account,"--budget-name",
                 f"clouddev2-{install}-cost-{kind}",missing=("NotFoundException",))
        advance("old-stack-removed")
    if plan["phase"] == "old-stack-removed":
        existing = describe(region, plan["name"])
        if existing is None:
            result = call("cloudformation","create-stack","--stack-name",plan["name"],
                "--template-url",f"https://{bucket}.s3.{region}.amazonaws.com/installer.json",
                "--capabilities","CAPABILITY_IAM","--client-request-token",job,
                "--tags",f"Key=CloudDevReinstall,Value={job}","--parameters",
                json.dumps([{"ParameterKey":k,"ParameterValue":v} for k,v in plan["parameters"].items()]))
            plan["new_stack"] = result["StackId"]
            save(journal,plan)
        else:
            if {"Key":"CloudDevReinstall","Value":job} not in existing.get("Tags",[]):
                raise ValueError("A different stack now uses the requested name")
            plan["new_stack"] = existing["StackId"]
        waiter("cloudformation","stack-create-complete","--stack-name",plan["new_stack"])
        new = describe(region,plan["new_stack"])
        plan["controller"] = outputs(new)["ControllerURL"]
        if not re.fullmatch(r"https://[a-z0-9]+\.execute-api\."+re.escape(region)+r"\.amazonaws\.com/?",plan["controller"]):
            raise ValueError("Unexpected replacement controller URL")
        verify_controller_shell(download(plan["controller"], 200000))
        advance("replacement-created")
    if plan["phase"] == "replacement-created":
        # Retained recovery state/cache remain intentionally. Never delete
        # old EBS/snapshots automatically, nor any data in other AWS stacks.
        call("s3api","delete-object","--bucket",bucket,"--key","installer.json","--expected-bucket-owner",account,missing=("NoSuchBucket",))
        call("s3api","delete-bucket","--bucket",bucket,"--expected-bucket-owner",account,missing=("NoSuchBucket",))
        # Remove only old installation-specific SecureString parameters, after
        # the replacement succeeds. Describe returns no secret values.
        prefix = f"/clouddev2/{install}/"
        params = call("ssm","describe-parameters","--parameter-filters","Key=Path,Option=Recursive,Values="+prefix.rstrip("/"))["Parameters"]
        for p in params:
            if p["Name"].startswith(prefix):
                call("ssm","delete-parameter","--name",p["Name"],missing=("ParameterNotFound",))
        if plan.get("purge_management"):
            purge_management(region,account,install,r)
        advance("complete")
    print("New controller:",plan.get("controller"))
    print("Recovery snapshot:",plan.get("backup"),"| Retained workspace disk:",vid)
    if plan.get("purge_management"):
        print("Old state table and release cache removed (table deletion may still be finishing).")
    else:
        print("Old state table and release cache intentionally retained:",r["State"],r["Releases"])
    print("Sign in using the new Cognito invitation. Configure the new workspace and Tailscale.")
    print("Retained disks, snapshots, table and bucket may incur charges; review and delete when no longer needed.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stack", required=True, help="Exact CloudDevServer2 stack name")
    parser.add_argument("--region", required=True)
    parser.add_argument("--version",help="Immutable release version (default: latest)")
    parser.add_argument("--purge-management",action="store_true",help="Also permanently remove old state table and versioned release cache after replacement succeeds")
    parser.add_argument("--resume",action="store_true",help="Continue from the existing private journal")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{0,127}",args.stack) or not re.fullmatch(r"[a-z]{2}(?:-[a-z]+)+-[0-9]+",args.region):
        parser.error("Invalid stack name or region")
    journal = Path.home()/f"clouddev2-reinstall-{args.region}-{args.stack}.json"
    if args.resume:
        if args.purge_management or args.version:
            parser.error("Resume uses the options and version in the approved journal")
        plan = json.loads(journal.read_text())
        version, digest, data = release(plan["version"])
        if digest != plan["digest"] or version != plan["version"]:
            raise ValueError("Pinned installer changed")
        run(plan,journal,data)
        return
    if journal.exists():
        raise ValueError(f"Journal already exists: {journal}. Use --resume; do not overwrite unfinished recovery.")
    version,digest,data = release(args.version)
    info = inventory(args.region,args.stack)
    print(json.dumps({k:v for k,v in info.items() if k != "parameters"},indent=2))
    print(f"Replace this stack with v{version}; stop compute, complete a backup, remove old services and budget alerts, create a new controller and Cognito identity. Old workspace data and management recovery storage remain billed. System disk and existing controller login will be lost.")
    confirmation = ("REINSTALL AND PURGE " if args.purge_management else "REINSTALL ")+info["installation"]
    if args.purge_management:
        print("PERMANENT: after the new controller responds, delete the old management state and every version in its release cache. Workspace disks and snapshots still remain.")
    if input(f"To approve, type {confirmation}: ").strip() != confirmation:
        print("Cancelled. Nothing changed.")
        return
    plan = {**info,"inventory":info,"version":version,"digest":digest,"job":uuid.uuid4().hex,
            "phase":"approved","purge_management":args.purge_management}
    save(journal,plan)
    run(plan,journal,data)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError, KeyboardInterrupt) as exc:
        raise SystemExit(f"Reinstall paused: {exc}. If approved, keep the journal and use --resume.")
