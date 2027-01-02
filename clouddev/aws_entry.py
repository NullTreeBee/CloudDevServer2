"""AWS runtime entrypoints bundled by tools/build.py."""
import copy
import os
from datetime import datetime, timezone
import json
import logging
import time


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
    default = default_state(env)
    response = route(event, store, default, env["CLIENT_ID"],
                 datetime.now(timezone.utc), env["AWS_REGION"], boto3.client("ssm"), env["INSTALLATION"], releases, metrics, runtime=None if recovery else runtime_release(env), tailscale_identity=identity)
    # Optional immediate wake on newer stacks. The durable write is already
    # committed. A failed dispatch must not turn acceptance into an error.
    if (env.get("UPDATE_WAKE_RUNNER") and response["statusCode"] == 202
            and event.get("rawPath") in {"/api/catalog-release", "/api/approve"}):
        try:
            if has_update_work(store.read(default)):
                dispatch_update_wake(boto3.client("lambda"),env["UPDATE_WAKE_RUNNER"],{"source":"clouddev2.api-update"})
        except Exception as exc:
            logging.warning("Update wake deferred to safety tick (%s)",type(exc).__name__)
    return response


def should_wake_updater(state,now):
    from clouddev.state import active
    job=active(state)
    if not job or state.get("stop_requested") or job["action"] not in {
            "update-backend","rollback-backend","update-infrastructure","rollback-infrastructure","configure-infrastructure"}:
        return False
    return job["status"] in {"queued","running"} or (job["status"]=="awaiting-approval" and
        (now-datetime.fromisoformat(job["created"])).total_seconds()>1800)


UPDATE_ACTIONS = {"update-controller","rollback-controller","update-tool",
                  "update-backend","rollback-backend","update-infrastructure",
                  "rollback-infrastructure","configure-infrastructure"}
BACKEND_ACTIONS = {"update-backend","rollback-backend"}


def has_update_work(state):
    from clouddev.state import active
    job = active(state)
    if state.get("stop_requested"):
        return False
    return bool((job and job["action"] in UPDATE_ACTIONS and job["status"] in {"queued","running"})
                or (not job and state.get("update_queue")))


def progress_key(state):
    """Ignore meter/diagnostic/revision changes; only actual job progress counts."""
    from clouddev.state import active
    return active(state), [j["id"] for j in state.get("update_queue",[])]


def dispatch_update_wake(client, target, event):
    client.invoke(FunctionName=target,InvocationType="Event",Payload=json.dumps(event).encode())


def runner_update_burst(state, read, reconcile, invoke, remaining, *, batch_updater=False, pause=time.sleep):
    """Advance durable updates without paying a minute for each transition.

    On pre-upgrade stacks the immutable updater is still single-step, so use
    short synchronous calls except for a runner candidate's health check:
    its qualified invocation needs the concurrency slot this worker holds.
    Every stage retains its existing conditional state write and safety checks.
    """
    from clouddev.state import active
    stalls = 0
    for _ in range(20):
        if state.get("stop_requested"):
            return state
        job = active(state)
        updater_needed = should_wake_updater(state,datetime.now(timezone.utc))
        if not updater_needed and not has_update_work(state):
            return state
        if updater_needed:
            runner_health = (job["action"] in BACKEND_ACTIONS and
                job["proposed"]["component"] == "runner" and job.get("step") == "health-check")
            # The new updater owns its own bounded loop. The legacy worker is
            # called synchronously only for quick backend reconciliation steps.
            if (batch_updater or runner_health or job["action"] not in BACKEND_ACTIONS
                    or remaining() < 12_000):
                if remaining() >= 3_000:
                    invoke(False)
                return state
        elif remaining() < 12_000:
            return state
        before = progress_key(state)
        old_runner = state.get("backend_versions",{}).get("runner")
        if updater_needed:
            if not invoke(True):
                return read()
            state = read()
            # Do not continue lifecycle work in an old Lambda after switching
            # its own live alias. The next tick executes the new version.
            if state.get("backend_versions",{}).get("runner") != old_runner:
                return state
        else:
            state = read()
            if not has_update_work(state):
                return state
            state = reconcile(state)
        if not has_update_work(state):
            return state
        if progress_key(state) == before:
            stalls += 1
            # Lambda code preparation can take several seconds. Use more of
            # this invocation's bounded budget instead of waiting a full tick.
            # Do not turn a slow SSM tool install into high-frequency polling.
            cap = 8 if updater_needed and job["action"] in BACKEND_ACTIONS else 3
            if stalls >= cap or remaining() < 14_000:
                return state
            pause(min(stalls,3))
        else:
            stalls = 0
        # Re-read between calls so an emergency stop/cancellation cannot be
        # overwritten by another in-memory step. Run the ordinary guard before
        # dispatching further updater steps.
        state = read()
        if not has_update_work(state):
            return state
        if should_wake_updater(state,datetime.now(timezone.utc)) and remaining() >= 12_000:
            state = reconcile(state)
    return state


def updater_burst(state, read, write, advance, remaining, *, pause=time.sleep):
    """Run one job through its existing persisted stages, bounded by time/work."""
    from clouddev.state import active
    original = active(state)
    if not original:
        return state
    stalls = 0
    for _ in range(20):
        job = active(state)
        if not job or job["id"] != original["id"] or state.get("stop_requested") or remaining() < 15_000:
            break
        try:
            updated = advance(state)
        except Exception as exc:
            # The runner may still be returning from its dispatch while the
            # candidate runner tries to use the same reserved concurrency.
            if (job.get("step") != "health-check" or
                    getattr(exc,"response",{}).get("Error",{}).get("Code") != "TooManyRequestsException"):
                raise
            updated = state
        if updated != state:
            state = write(state,updated)
            stalls = 0
        else:
            stalls += 1
            if stalls >= 8 or remaining() < 17_000:
                break
            pause(min(stalls,3))
        state = read()
    return state


def update_time_budget(context, seconds=48):
    deadline = time.monotonic()+seconds
    return lambda: min(context.get_remaining_time_in_millis()-1000,
                       int((deadline-time.monotonic())*1000))


def runner_handler(event, context):
    if event=={"clouddev2_health":1}:
        return {"clouddev2_health":1,"component":"runner"}
    import boto3
    from clouddev.store import DynamoStore, Conflict
    from clouddev.runner import Workspace, step
    from clouddev.state import active
    env = os.environ
    immediate = event in ({"source":"clouddev2.api-update"},{"source":"clouddev2.updater-complete"})
    if event.get("source") != "aws.events" and not (immediate and env.get("UPDATE_WAKE_RUNNER")):
        raise PermissionError("Scheduled or internal update invocation required")
    store = DynamoStore(boto3.client("dynamodb"), env["TABLE"], env["INSTALLATION"])
    default = default_state(env)
    state = store.read(default)
    if immediate and not has_update_work(state):
        return {"status":"idle"}
    workspace = Workspace(boto3.client("ec2"), boto3.client("ssm"), env, BOOTSTRAP_FILES, budget_client(boto3), boto3.client("sns") if env.get("AGENT_TOPIC") else None,
        boto3.client("pricing",region_name="us-east-1",config=__import__("botocore.config",fromlist=["Config"]).Config(connect_timeout=2,read_timeout=3,retries={"total_max_attempts":1})) if env.get("PRICE_LOOKUP")=="true" else None)
    workspace.volume = state.get("volume_id") or env["VOLUME"]
    if env.get("TAILSCALE_FEDERATION")=="true":
        workspace.sts=boto3.client("sts",region_name=env["AWS_REGION"],endpoint_url="https://sts."+env["AWS_REGION"]+".amazonaws.com",config=__import__("botocore.config",fromlist=["Config"]).Config(connect_timeout=2,read_timeout=4,retries={"total_max_attempts":1}))
    from clouddev.releases import from_env
    workspace.releases = from_env(boto3,env)
    try:
        identity=runtime_release(env)
        if identity:identity.update(update_queue_protocol=1,setup_profile_protocol=1, reset_protocol=1, tailscale_federation_protocol=1 if env.get("TAILSCALE_FEDERATION")=="true" else 0)
        def reconcile(current):
            workspace.volume=current.get("volume_id") or env["VOLUME"]
            updated=step(current,workspace,datetime.now(timezone.utc))
            previous=updated.get("release_runtime",{}).get("runner",{})
            if identity and any(previous.get(k)!=v for k,v in identity.items()):
                updated.setdefault("release_runtime",{})["runner"]={**identity,"observed_at":datetime.now(timezone.utc).isoformat()}
            updated.pop("runner_error",None)
            return store.write(current,updated) if updated!=current else current
        state = reconcile(state)
        if env.get("UPDATER_FUNCTION") and (has_update_work(state) or should_wake_updater(state,datetime.now(timezone.utc))):
            from botocore.config import Config
            client=boto3.client("lambda",config=Config(connect_timeout=2,read_timeout=8,retries={"total_max_attempts":1}))
            def invoke(synchronous):
                try:
                    if not synchronous:
                        dispatch_update_wake(client,env["UPDATER_FUNCTION"],{"source":"clouddev2.runner"})
                        return True
                    response=client.invoke(FunctionName=env["UPDATER_FUNCTION"],InvocationType="RequestResponse",
                                           Payload=b'{"source":"clouddev2.runner"}')
                    payload=json.loads(response["Payload"].read(2048))
                    return not response.get("FunctionError") and payload.get("status")=="ok"
                except Exception as exc:
                    # An in-flight immutable updater may still complete. Never
                    # send another call blindly after a timeout or throttle.
                    logging.warning("Updater dispatch deferred (%s)",type(exc).__name__)
                    return False
            state = runner_update_burst(state,lambda:store.read(default),reconcile,invoke,
                        update_time_budget(context),batch_updater=env.get("FAST_UPDATER_BATCH")=="true")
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
        releases=from_env(boto3,env)
        if job["action"] in INFRA_ACTIONS:
            controls=Controls(boto3.client("logs"),boto3.client("apigatewayv2"),env["INSTALLATION_PREFIX"],env["HTTP_API"])
            advance=lambda current:infra_step(current,controls,releases,datetime.now(timezone.utc))
        else:
            from botocore.config import Config
            client=boto3.client("lambda",config=Config(connect_timeout=2,read_timeout=12,retries={"total_max_attempts":1}))
            names={key:env["INSTALLATION_PREFIX"]+key for key in ("api","runner")}
            advance=lambda current:step(current,client,releases,names,datetime.now(timezone.utc))
        def read_current():
            nonlocal state
            state=store.read(default_state(env))
            return state
        def write_current(previous,updated):
            nonlocal state
            state=store.write(previous,updated)
            return state
        state=updater_burst(state,read_current,write_current,advance,update_time_budget(context))
        # New installations can wake the next queued job immediately. Existing
        # installations use their ordinary minute tick and need no IAM change.
        if (env.get("UPDATE_WAKE_RUNNER") and not active(state) and has_update_work(state)):
            try:
                dispatch_update_wake(boto3.client("lambda"),env["UPDATE_WAKE_RUNNER"],{"source":"clouddev2.updater-complete"})
            except Exception as exc:
                logging.warning("Next update wake deferred (%s)",type(exc).__name__)
    except Conflict:
        return {"status":"retry"}
    except Exception as exc:
        logging.error("Backend update reconciliation failed (%s)",type(exc).__name__)
        updated=copy.deepcopy(state)
        if active(updated):
            active(updated)["error"]="Update reconciliation failed; live alias is retained until candidate activation."
        try:
            if updated!=state:store.write(state,updated)
        except Conflict:pass
        return {"status":"retry"}
    return {"status":"ok"}
