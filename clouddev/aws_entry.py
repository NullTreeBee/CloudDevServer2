"""AWS runtime entrypoints bundled by tools/build.py."""
import copy
import os
from datetime import datetime, timezone
import json
import logging


def default_state(env):
    from clouddev.config import WorkspaceConfig
    from clouddev.state import initial_state
    config = WorkspaceConfig(region=env["AWS_REGION"], bedrock_region=env["AWS_REGION"],
                             enable_ergo=False, workspace_gb=int(env.get("INITIAL_DISK_GB", "40")))
    state = initial_state(config.to_dict())
    state["volume_id"] = env.get("VOLUME")
    return state


def api_handler(event, context):
    if event=={"clouddev2_health":1}:
        return {"clouddev2_health":1,"component":"api"}
    if event.get("rawPath","").startswith("/api/recovery/"):
        event={**event,"rawPath":event["rawPath"].replace("/api/recovery/","/api/",1)}
    import boto3
    from clouddev.store import DynamoStore
    from clouddev.api import route
    env = os.environ
    store = DynamoStore(boto3.client("dynamodb"), env["TABLE"], env["INSTALLATION"])
    from clouddev.releases import ReleaseStore
    releases = ReleaseStore(boto3.client("s3"), env["RELEASE_BUCKET"], env["RELEASE_MODULUS"])
    from clouddev.usage import usage
    metrics = lambda: usage(boto3.client("cloudwatch"), boto3.client("budgets"), env["ACCOUNT"], env["INSTALLATION"], datetime.now(timezone.utc))
    return route(event, store, default_state(env), env["CLIENT_ID"],
                 datetime.now(timezone.utc), env["AWS_REGION"], boto3.client("ssm"), env["INSTALLATION"], releases, metrics)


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
    workspace = Workspace(boto3.client("ec2"), boto3.client("ssm"), env, BOOTSTRAP_FILES, boto3.client("budgets"))
    workspace.volume = state.get("volume_id") or env["VOLUME"]
    from clouddev.releases import ReleaseStore
    workspace.releases = ReleaseStore(boto3.client("s3"), env["RELEASE_BUCKET"], env["RELEASE_MODULUS"])
    try:
        updated = step(state, workspace, datetime.now(timezone.utc))
        updated.pop("runner_error", None)
        if updated != state:
            store.write(state, updated)
    except Conflict:
        # A concurrent approved request will be reconciled on the next tick.
        return {"status": "concurrent-change"}
    except Exception as exc:
        # Avoid dumping AWS exception bodies, parameters, or credentials.
        logging.error("Workspace reconciliation failed (%s)", type(exc).__name__)
        updated = copy.deepcopy(state)
        updated["runner_error"] = "AWS reconciliation failed; check the management logs."
        job = active(updated)
        if job and job["status"] == "running" and job["action"] not in {"update-backend","rollback-backend"}:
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
    from clouddev.releases import ReleaseStore
    from clouddev.updater import step, ACTIONS
    if event.get("source")!="aws.events":
        raise PermissionError("Scheduled invocation required")
    env=os.environ
    store=DynamoStore(boto3.client("dynamodb"),env["TABLE"],env["INSTALLATION"])
    state=store.read(default_state(env))
    job=active(state)
    if not job or job["action"] not in ACTIONS:
        return {"status":"idle"}
    try:
        updated=step(state,boto3.client("lambda"),ReleaseStore(boto3.client("s3"),env["RELEASE_BUCKET"],env["RELEASE_MODULUS"]),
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
