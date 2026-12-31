"""Approved or verified release changes to existing infrastructure controls; no CloudFormation/IAM escalation.

The immutable updater snapshots and verifies actual settings before mutation.
Only these fixed existing resources are addressable, and failures trigger a
bounded rollback. Log expiration is irreversible even if retention is restored.
"""
import copy
from datetime import datetime

ACTIONS={"update-infrastructure","rollback-infrastructure","configure-infrastructure"}
DEFAULT={"log_retention_days":14,"api_rate":10,"api_burst":20}

class Controls:
    def __init__(self,logs,api,prefix,api_id):
        self.logs=logs;self.api=api;self.api_id=api_id
        self.names=["/aws/lambda/"+prefix+name for name in ("api","runner","static","recovery","updater")]
    def read(self):
        values={}
        for name in self.names:
            result=self.logs.describe_log_groups(logGroupNamePrefix=name)
            found=[i for i in result["logGroups"] if i["logGroupName"]==name]
            if len(found)!=1 or "retentionInDays" not in found[0]:raise ValueError("Managed log group not found")
            values[name]=found[0]["retentionInDays"]
        stage=self.api.get_stage(ApiId=self.api_id,StageName="$default")["DefaultRouteSettings"]
        return {"logs":values,"api_rate":stage["ThrottlingRateLimit"],"api_burst":stage["ThrottlingBurstLimit"]}
    def expected(self,settings):
        return {"logs":{name:settings["log_retention_days"] for name in self.names},
                "api_rate":settings["api_rate"],"api_burst":settings["api_burst"]}
    def apply(self,settings):
        for name in self.names:
            self.logs.put_retention_policy(logGroupName=name,retentionInDays=settings["log_retention_days"])
        old=self.api.get_stage(ApiId=self.api_id,StageName="$default").get("DefaultRouteSettings",{})
        self.api.update_stage(ApiId=self.api_id,StageName="$default",DefaultRouteSettings={
          **old,"ThrottlingRateLimit":settings["api_rate"],"ThrottlingBurstLimit":settings["api_burst"]})

def step(state,controls,releases,now):
    from clouddev.state import active, checksum, iso
    from clouddev.releases import validate_infrastructure
    out=copy.deepcopy(state);job=active(out)
    if not job or job["action"] not in ACTIONS or out.get("stop_requested"):return out
    def fail(message):job.update(status="failed",step="failed",error=message,completed=iso(now))
    age=(now-datetime.fromisoformat(job["created"])).total_seconds()
    if job["status"]=="awaiting-approval":
        if age>1800:job.update(status="cancelled",step="plan-expired")
        return out
    if job["status"]=="queued":
        if age>1800 or checksum(job["plan"])!=job["plan_digest"] or not job.get("approved_by") or job["config_revision"]!=out["config_revision"] or job["instance_id"]!=out["instance_id"]:
            fail("Plan no longer valid");return out
        job.update(status="running",step="prepare-infrastructure");return out
    desired=validate_infrastructure(job["proposed"]["settings"])
    stage=job["step"]
    if stage=="prepare-infrastructure":
        if job["action"]=="update-infrastructure":
            package=releases.load(job["proposed"]["digest"])
            if package["schema"]!=4 or package["settings"]!=desired or package["version"]!=job["proposed"]["version"]:
                fail("Signed infrastructure release no longer matches");return out
        previous=out.get("infra",DEFAULT)
        if previous!=job["plan"]["current"] or controls.read()!=controls.expected(previous):
            fail("Infrastructure has drifted from the reviewed configuration; no changes made");return out
        job.update(previous=previous,step="apply-infrastructure")
    elif stage=="apply-infrastructure":
        # Idempotent against a lost response after AWS mutation.
        try:
            controls.apply(desired)
            if controls.read()!=controls.expected(desired):raise RuntimeError("Post-change check failed")
        except Exception:
            job.update(step="restore-infrastructure",error="Change failed; restoring previous controls")
            return out
        out["infra"]=desired
        out["config_revision"]+=1
        out["infra_history"]=[job["previous"]]+[x for x in out.get("infra_history",[]) if x not in [desired,job["previous"]]][:9]
        job.update(status="succeeded",step="Infrastructure settings validated",error=None,completed=iso(now))
    elif stage=="restore-infrastructure":
        previous=job["previous"]
        controls.apply(previous)
        if controls.read()!=controls.expected(previous):raise RuntimeError("Rollback requires retry")
        fail("Infrastructure change failed; previous settings restored (expired logs cannot be recovered)")
    else:fail("Unexpected infrastructure step")
    return out
