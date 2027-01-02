"""AWS runtime entrypoints bundled by tools/build.py."""
import copy
import os
from datetime import datetime, timezone
import json
import logging


def default_state(env):
    from clouddev.config import WorkspaceConfig, recommended_config
    from clouddev.features import RECOMMENDED
    from clouddev.state import initial_state
    config = WorkspaceConfig(region=env["AWS_REGION"], bedrock_region=env["AWS_REGION"],
                             enable_ergo=False, workspace_gb=int(env.get("INITIAL_DISK_GB", "40")))
    state = initial_state(recommended_config(config.to_dict()))
    state["features"] = dict(RECOMMENDED)
    state["ai"]["concurrency"] = 1
    state["volume_id"] = env.get("VOLUME")
    return state


def budget_client(boto3):
    # AWS Budgets is a billing-plane endpoint, independent of the EC2 region.
    from botocore.config import Config
    try:
        return boto3.client("budgets",region_name="us-east-1",config=Config(connect_timeout=2,read_timeout=4,retries={"total_max_attempts":1}))
    except Exception:
        # A billing client failure is handled by the billing reconciliation,
        # never by the independent workspace lifecycle or stop guard.
        return None


def runtime_release(env):
    # The executing published Lambda version is authoritative; the release
    # version comes from the build itself, never the latest GitHub catalogue.
    number=env.get("AWS_LAMBDA_FUNCTION_VERSION")
    if not number or not number.isdigit():
        return None
    return {"lambda_version":number,"version":globals().get("BUILD_RELEASE")}


def api_handler(event, context):
    if event=={"clouddev2_health":1}:
        return {"clouddev2_health":1,"component":"api"}
    recovery=event.get("rawPath","").startswith("/api/recovery/")
    if recovery:
        event={**event,"rawPath":event["rawPath"].replace("/api/recovery/","/api/",1)}
    import boto3
    from clouddev.store import DynamoStore
    from clouddev.api import route
    env = os.environ
    store = DynamoStore(boto3.client("dynamodb"), env["TABLE"], env["INSTALLATION"])
    from clouddev.releases import from_env
    releases = from_env(boto3,env,github=True)
    from clouddev.usage import usage
    metrics = lambda state: usage(budget_client(boto3), env["ACCOUNT"], env["INSTALLATION"], datetime.now(timezone.utc), state, env.get("BUDGET_MANAGED")=="true")
    from clouddev.tailscale import aws_identity
    identity = (lambda: aws_identity(boto3,env)) if env.get("TAILSCALE_RUNNER_ROLE") else None
    return route(event, store, default_state(env), env["CLIENT_ID"],
                 datetime.now(timezone.utc), env["AWS_REGION"], boto3.client("ssm"), env["INSTALLATION"], releases, metrics, runtime=None if recovery else runtime_release(env), tailscale_identity=identity)


def should_wake_updater(state,now):
    from clouddev.state import active
    job=active(state)
    if not job or state.get("stop_requested") or job["action"] not in {
            "update-backend","rollback-backend","update-infrastructure","rollback-infrastructure","configure-infrastructure"}:
        return False
    return job["status"] in {"queued","running"} or (job["status"]=="awaiting-approval" and
        (now-datetime.fromisoformat(job["created"])).total_seconds()>1800)


def runner_handler(event, context):
    if event=={"clouddev2_health":1}:
        return {"clouddev2_health":1,"component":"runner"}
    import boto3
    from clouddev.store import DynamoStore, Conflict
    from clouddev.runner import Workspace, step
    from clouddev.state import active
    if event.get("source") != "aws.events":
        raise PermissionError("Scheduled invocation required")
    env = os.environ
    store = DynamoStore(boto3.client("dynamodb"), env["TABLE"], env["INSTALLATION"])
    state = store.read(default_state(env))
    workspace = Workspace(boto3.client("ec2"), boto3.client("ssm"), env, BOOTSTRAP_FILES, budget_client(boto3), boto3.client("sns") if env.get("AGENT_TOPIC") else None,
        boto3.client("pricing",region_name="us-east-1",config=__import__("botocore.config",fromlist=["Config"]).Config(connect_timeout=2,read_timeout=3,retries={"total_max_attempts":1})) if env.get("PRICE_LOOKUP")=="true" else None)
    workspace.volume = state.get("volume_id") or env["VOLUME"]
    if env.get("TAILSCALE_FEDERATION")=="true":
        workspace.sts=boto3.client("sts",region_name=env["AWS_REGION"],endpoint_url="https://sts."+env["AWS_REGION"]+".amazonaws.com",config=__import__("botocore.config",fromlist=["Config"]).Config(connect_timeout=2,read_timeout=4,retries={"total_max_attempts":1}))
    from clouddev.releases import from_env
    workspace.releases = from_env(boto3,env)
    try:
        updated = step(state, workspace, datetime.now(timezone.utc))
        identity=runtime_release(env)
        if identity:identity.update(update_queue_protocol=1,setup_profile_protocol=1, reset_protocol=1, tailscale_federation_protocol=1 if env.get("TAILSCALE_FEDERATION")=="true" else 0)
        previous=updated.get("release_runtime",{}).get("runner",{})
        if identity and any(previous.get(k)!=v for k,v in identity.items()):
            updated.setdefault("release_runtime",{})["runner"]={**identity,"observed_at":datetime.now(timezone.utc).isoformat()}
        updated.pop("runner_error", None)
        if updated != state:
            store.write(state, updated)
        if env.get("UPDATER_FUNCTION") and should_wake_updater(updated,datetime.now(timezone.utc)):
            try:
                boto3.client("lambda").invoke(FunctionName=env["UPDATER_FUNCTION"],InvocationType="Event",
                    Payload=b'{"source":"clouddev2.runner"}')
            except Exception as exc:
                # Next scheduled tick rechecks durable state; never weaken the
                # independent EC2 safety check for an updater dispatch failure.
                logging.error("Updater dispatch failed (%s)",type(exc).__name__)
    except Conflict:
        # A concurrent approved request will be reconciled on the next tick.
        return {"status": "concurrent-change"}
    except Exception as exc:
        # Avoid dumping AWS exception bodies, parameters, or credentials.
        logging.error("Workspace reconciliation failed (%s)", type(exc).__name__)
        updated = copy.deepcopy(state)
        updated["runner_error"] = "AWS reconciliation failed; check the management logs."
        job = active(updated)
        if job and job["status"] == "running" and job["action"] not in {"update-backend","rollback-backend","update-infrastructure","rollback-infrastructure","configure-infrastructure"}:
            job["error"] = "Reconciliation failed; will retry safely."
        if updated != state:
            try:
                store.write(state, updated)
            except Conflict:
                pass
        return {"status": "retry"}
    return {"status": "ok"}

def updater_handler(event, context):
    import boto3
    from clouddev.store import DynamoStore, Conflict
    from clouddev.state import active
    from clouddev.releases import from_env
    from clouddev.updater import step, ACTIONS
    from clouddev.infrastructure import step as infra_step, Controls, ACTIONS as INFRA_ACTIONS
    if event!={"source":"clouddev2.runner"}:
        raise PermissionError("Lifecycle worker invocation required")
    env=os.environ
    store=DynamoStore(boto3.client("dynamodb"),env["TABLE"],env["INSTALLATION"])
    state=store.read(default_state(env))
    job=active(state)
    if not job or job["action"] not in ACTIONS|INFRA_ACTIONS:
        return {"status":"idle"}
    try:
        if job["action"] in INFRA_ACTIONS:
            updated=infra_step(state,Controls(boto3.client("logs"),boto3.client("apigatewayv2"),env["INSTALLATION_PREFIX"],env["HTTP_API"]),from_env(boto3,env),datetime.now(timezone.utc))
        else:
            updated=step(state,boto3.client("lambda"),from_env(boto3,env),
                         {key:env["INSTALLATION_PREFIX"]+key for key in ("api","runner")},datetime.now(timezone.utc))
        if updated!=state:store.write(state,updated)
    except Conflict:
        return {"status":"retry"}
    except Exception as exc:
        logging.error("Backend update reconciliation failed (%s)",type(exc).__name__)
        updated=copy.deepcopy(state)
        active(updated)["error"]="Update reconciliation failed; live alias is retained until candidate activation."
        try:
            if updated!=state:store.write(state,updated)
        except Conflict:pass
        return {"status":"retry"}
    return {"status":"ok"}
