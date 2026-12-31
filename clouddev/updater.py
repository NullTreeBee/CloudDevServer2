"""Immutable, narrowly scoped backend release worker.

Only one existing Lambda's code is updated per approved plan. Unqualified
$LATEST is never a live target. Health check and alias CAS precede activation.
"""
import base64
import copy
import hashlib
import json
from datetime import datetime

ACTIONS = {"update-backend","rollback-backend"}


def step(state, client, releases, names, now):
    from clouddev.state import active, checksum, iso
    out=copy.deepcopy(state)
    job=active(out)
    if not job or job["action"] not in ACTIONS or out.get("stop_requested"):
        return out
    def done(message):
        job.update(status="succeeded",step=message,error=None,completed=iso(now))
    def fail(message):
        job.update(status="failed",step="failed",error=message,completed=iso(now))
    age=(now-datetime.fromisoformat(job["created"])).total_seconds()
    if job["status"]=="awaiting-approval":
        if age>1800:
            job.update(status="cancelled",step="plan-expired")
        return out
    proposal=job["proposed"]
    component=proposal["component"]
    name=names[component]
    if job["status"]=="queued":
        if age>1800 or checksum(job["plan"])!=job["plan_digest"] or not job.get("approved_by") or job["config_revision"]!=out["config_revision"] or job["instance_id"]!=out["instance_id"]:
            fail("Plan no longer valid")
            return out
        job.update(status="running",step="prepare")
        return out
    stage=job["step"]
    if age>3600 and stage!="switch-alias":
        fail("Candidate preparation expired; live alias unchanged")
        return out
    if stage=="prepare":
        alias=client.get_alias(FunctionName=name,Name="live")
        job.update(previous_version=alias["FunctionVersion"],step="publish")
        if job["action"]=="rollback-backend":
            job.update(target_version=proposal["version"],step="health-check")
        return out
    if stage=="publish":
        # Read and verify the immutable payload on every retry.
        package=releases.load(proposal["digest"])
        if package["schema"]!=2 or package["component"]!=component or package["version"]!=proposal["version"]:
            fail("Release no longer matches the approved plan")
            return out
        code=base64.b64decode(package["code"],validate=True)
        sha=base64.b64encode(hashlib.sha256(code).digest()).decode()
        latest=client.get_function_configuration(FunctionName=name)
        if latest.get("LastUpdateStatus")=="InProgress":
            return out
        if latest.get("CodeSha256")!=sha:
            client.update_function_code(FunctionName=name,ZipFile=code,Publish=False,RevisionId=latest["RevisionId"])
            return out
        if latest.get("LastUpdateStatus")=="Failed":
            fail("Lambda rejected the candidate code; live version unchanged")
            return out
        # A lost PublishVersion response is reconciled, not blindly repeated.
        for page in client.get_paginator("list_versions_by_function").paginate(FunctionName=name):
            for version in page["Versions"]:
                if version["Version"]!="$LATEST" and version.get("CodeSha256")==sha:
                    job.update(target_version=version["Version"],step="health-check")
                    return out
        published=client.publish_version(FunctionName=name,CodeSha256=sha,RevisionId=latest["RevisionId"],
                                         Description="CloudDevServer2 verified "+proposal["version"])
        job.update(target_version=published["Version"],step="health-check")
        return out
    if stage=="health-check":
        target=job["target_version"]
        response=client.invoke(FunctionName=name,Qualifier=target,InvocationType="RequestResponse",
                               Payload=b'{"clouddev2_health":1}')
        try:
            result=json.loads(response["Payload"].read(4096))
        except (ValueError,KeyError):
            result=None
        if response.get("FunctionError") or result!={"clouddev2_health":1,"component":component}:
            fail("Candidate health check failed; live version unchanged")
        else:
            job["step"]="switch-alias"
        return out
    if stage=="switch-alias":
        alias=client.get_alias(FunctionName=name,Name="live")
        old,target=job["previous_version"],job["target_version"]
        if alias["FunctionVersion"] not in {old,target}:
            fail("Live alias changed outside this operation; no overwrite")
            return out
        if alias["FunctionVersion"]!=target:
            client.update_alias(FunctionName=name,Name="live",FunctionVersion=target,RevisionId=alias["RevisionId"])
        # Replay after lost state write uses persisted old/target versions.
        out.setdefault("backend_versions",{})[component]=target
        history=out.setdefault("backend_history",{}).setdefault(component,[])
        if old!=target:
            out["backend_history"][component]=[old]+[v for v in history if v not in {old,target}][:9]
        done("Backend version activated")
        return out
    fail("Unknown update step")
    return out
