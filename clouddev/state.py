"""Portable state model with optimistic revisions and replay-safe requests.

The AWS adapter persists one document per installation with conditional writes.
The controller never stores secrets or arbitrary executable input in this state.
"""
import copy
import hashlib
import json
import re
from datetime import datetime, timezone

# Actions available in the first independently deployable management plane.
ACTIONS = frozenset({"install", "start", "stop", "configure", "configure-budget", "configure-features", "backup", "destroy-workspace", "pair-tailscale", "restore", "update-controller", "rollback-controller", "update-backend", "rollback-backend", "update-tool","diagnose","delete-backup","delete-retained-volume","configure-providers","update-infrastructure","rollback-infrastructure","configure-infrastructure","discover-models","install-codex","install-hub","schedule-stop","cancel-scheduled-stop"})
MUTATIONS = frozenset(ACTIONS)
TERMINAL = frozenset({"succeeded", "failed", "cancelled"})
APPROVAL_REQUIRED = frozenset({"install", "configure", "configure-budget", "configure-features", "backup", "destroy-workspace", "restore", "update-controller", "rollback-controller", "update-backend", "rollback-backend", "update-tool","delete-backup","delete-retained-volume","configure-providers","update-infrastructure","rollback-infrastructure","configure-infrastructure","install-codex","install-hub"})


def utc_now():
    return datetime.now(timezone.utc)


def iso(now):
    return now.astimezone(timezone.utc).isoformat()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def checksum(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def initial_state(config):
    from clouddev.providers import initial
    from clouddev.infrastructure import DEFAULT
    from clouddev.features import DEFAULT as FEATURES
    return {"infra":dict(DEFAULT),"ai":initial(),"features":dict(FEATURES),"revision": 0, "config_revision": 0, "config": config, "instance_id": None,
            "jobs": [], "runtime_start": None, "runtime_month": "",
            "runtime_seconds": 0, "snapshots": []}


def active(state):
    return next((j for j in state["jobs"] if j["status"] not in TERMINAL), None)


def find_job(state, job_id):
    return next((j for j in state["jobs"] if j["id"] == job_id), None)


def valid_job_id(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[a-zA-Z0-9-]{16,64}", value))


def new_request(state, action, job_id, actor, proposed, now):
    if action not in ACTIONS or not valid_job_id(job_id):
        raise ValueError("Unsupported action or request ID")
    if action=="configure-features" and isinstance(proposed,dict):
        from clouddev.features import desired as current_features
        proposed={**{k:current_features(state)[k] for k in ("docker","sizing_advice")},**proposed}
    prior = find_job(state, job_id)
    if prior:
        if prior["action"] == action and prior["actor"] == actor and prior["proposed"] == proposed:
            return state, prior
        raise ValueError("Request ID already used")
    if active(state) or state.get("stop_requested"):
        raise ValueError("Another operation or emergency stop is active")
    if action == "install" and state["instance_id"]:
        raise ValueError("A workspace already exists")
    if action in {"start", "stop", "destroy-workspace", "backup", "pair-tailscale"} and not state["instance_id"]:
        raise ValueError("No workspace installed")
    from clouddev.features import desired, effective, validate
    from clouddev.budgeting import settings as budget_settings
    flags = effective(desired(state))
    required = {"install-hub": "hub", "install-codex": "codex",
                "configure-providers": "managed_ai", "discover-models": "managed_ai"}.get(action)
    if action == "update-tool" and isinstance(proposed, dict):
        required = {"opencode": "opencode", "code-server": "vscode", "codex": "codex"}.get(proposed.get("tool"))
    if required and not flags[required]:
        raise ValueError("Enable the feature in Settings before using it")
    if required and state.get("feature_policy_ready") and (not state.get("features_applied") or not effective(state["features_applied"])[required]):
        raise ValueError("Apply pending feature settings before using this tool")
    if action == "configure-features":
        proposed = validate(proposed)
        if state.get("instance_id") and state.get("power") not in {"running", "stopped"}:
            raise ValueError("Wait for the workspace to start or stop")
    elif action == "configure-budget":
        from clouddev.budgeting import validate
        proposed=validate(proposed)
    elif action == "configure":
        if proposed is None:
            raise ValueError("Configuration required")
        # Bootstrap-time options cannot silently mutate existing services.
        if state["instance_id"]:
            if state.get("power") in {"running","pending","stopping"}:
                raise ValueError("Stop workspace before changing its configuration")
            immutable = ("region", "bedrock_region", "enable_ergo", "root_gb",
                         "monthly_runtime_hours", "max_session_hours", "agent_concurrency")
            for key in immutable:
                if proposed[key] != state["config"][key]:
                    raise ValueError("Changing this setting requires a fresh workspace")
            if proposed["workspace_gb"] < state["config"]["workspace_gb"]:
                raise ValueError("Cannot shrink workspace storage")
    elif action in {"update-infrastructure","rollback-infrastructure","configure-infrastructure"}:
        from clouddev.releases import validate_infrastructure
        from clouddev.infrastructure import DEFAULT
        fields={"digest","version","settings"} if action=="update-infrastructure" else {"settings"}
        if not isinstance(proposed,dict) or set(proposed)!=fields:
            raise ValueError("Invalid infrastructure change")
        if action=="update-infrastructure" and not re.fullmatch(r"[0-9a-f]{64}",str(proposed["digest"])):
            raise ValueError("Use a verified immutable release")
        validate_infrastructure(proposed["settings"])
        if action=="rollback-infrastructure" and proposed["settings"] not in state.get("infra_history",[]):
            raise ValueError("No previous infrastructure configuration")
    elif action=="discover-models":
        if not state["instance_id"] or state.get("power")!="running" or not isinstance(proposed,dict) or set(proposed)!={"provider"} or proposed["provider"] not in state.get("ai",{}).get("providers",{}):
            raise ValueError("Connect the provider and start the workspace first")
    elif action=="configure-providers":
        from clouddev.providers import initial,proposal
        if not state["instance_id"] or state.get("power")!="running":
            raise ValueError("Start your workspace to configure AI providers")
        if not isinstance(proposed,dict) or set(proposed)!={"config","rotate"}:
            raise ValueError("Invalid provider configuration")
        proposed=proposal(state.get("ai",initial()),proposed["config"],proposed["rotate"],proposed["rotate"] is not None)
    elif action in {"delete-backup","delete-retained-volume"}:
        field="snapshot_id" if action=="delete-backup" else "volume_id"
        allowed=state["snapshots"] if action=="delete-backup" else state.get("retained_volumes",[])
        if not isinstance(proposed,dict) or set(proposed)!={field} or proposed[field] not in allowed:
            raise ValueError("Select a listed retained resource")
        if field=="volume_id" and proposed[field]==state.get("volume_id"):
            raise ValueError("Cannot delete active workspace volume")
    elif action=="schedule-stop":
        if not state["instance_id"] or state.get("power")!="running":
            raise ValueError("Start the workspace before scheduling a stop")
        if not isinstance(proposed,dict) or set(proposed)!={"minutes"} or type(proposed["minutes"]) is not int or not 5<=proposed["minutes"]<=120:
            raise ValueError("Choose a stop delay from 5 to 120 minutes")
    elif action=="cancel-scheduled-stop":
        if proposed is not None or not state.get("stop_at"):
            raise ValueError("No scheduled stop to cancel")
    elif action in {"diagnose","install-codex","install-hub"}:
        if not state["instance_id"] or state.get("power")!="running" or proposed is not None:
            raise ValueError("A running workspace is required")
    elif action == "restore":
        if state["instance_id"]:
            raise ValueError("Destroy compute before restoring a snapshot")
        if not isinstance(proposed, dict) or set(proposed) != {"snapshot_id"} or proposed["snapshot_id"] not in state["snapshots"]:
            raise ValueError("Select an existing workspace backup")
    elif action in {"update-backend","update-tool"}:
        fields={"digest","version","component"} if action=="update-backend" else {"digest","version","tool","tool_version"}
        if not isinstance(proposed,dict) or set(proposed)!=fields or not re.fullmatch(r"[0-9a-f]{64}",str(proposed["digest"])):
            raise ValueError("Invalid verified release")
        if action=="update-backend" and proposed["component"] not in {"api","runner"}:
            raise ValueError("Invalid backend component")
        if action=="update-tool" and (not state["instance_id"] or state.get("power")!="running" or proposed["tool"] not in {"opencode","code-server","codex"}):
            raise ValueError("A running workspace is required")
    elif action=="rollback-backend":
        if not isinstance(proposed,dict) or set(proposed)!={"component","version"} or proposed["component"] not in {"api","runner"} or proposed["version"] not in state.get("backend_history",{}).get(proposed["component"],[]):
            raise ValueError("No previous backend version")
    elif action == "update-controller":
        if not isinstance(proposed, dict) or set(proposed)!={"digest","version"} or not re.fullmatch(r"[0-9a-f]{64}",str(proposed["digest"])):
            raise ValueError("Invalid verified release")
    elif action == "rollback-controller":
        if not isinstance(proposed,dict) or set(proposed)!={"digest"} or proposed["digest"] not in state.get("controller_history",[]):
            raise ValueError("No previous controller release")
    elif proposed is not None:
        raise ValueError("Unexpected operation parameters")
    job = {
        "id": job_id, "action": action, "actor": actor,
        "config_revision": state["config_revision"], "proposed": proposed,
        "instance_id": state["instance_id"], "created": iso(now),
        "status": "queued", "step": "accepted", "error": None,
    }
    if action in APPROVAL_REQUIRED:
        job["status"] = "awaiting-approval"
        job["plan"] = {
            "id": job_id, "action": action, "instance_id": state["instance_id"],
            "config_revision": state["config_revision"],
            "current": state.get("infra",{"log_retention_days":14,"api_rate":10,"api_burst":20}) if action in {"update-infrastructure","rollback-infrastructure","configure-infrastructure"} else state.get("ai",{}) if action=="configure-providers" else desired(state) if action=="configure-features" else budget_settings(state["config"]) if action=="configure-budget" else state["config"], "proposed": proposed,
            "data_loss": action in {"destroy-workspace","delete-backup","delete-retained-volume"}, "disruption": action in {"configure", "configure-features", "destroy-workspace","update-backend","rollback-backend","update-tool","configure-providers","install-hub"},
            "retains_workspace_volume": True,
            "may_expire_logs":action in {"update-infrastructure","rollback-infrastructure","configure-infrastructure"},
        }
        job["plan_digest"] = checksum(job["plan"])
    out = copy.deepcopy(state)
    out["jobs"] = [job] + out["jobs"][:49]
    # Large model catalogues and reviewed provider plans must not exceed the
    # DynamoDB single-item limit. Preserve active plan; prune oldest history.
    while len(out["jobs"])>1 and len(canonical(out).encode())>260000:
        out["jobs"].pop()
    return out, job


def approve(state, job_id, digest, actor, confirm, now):
    job = active(state)
    if not job or job["id"] != job_id or job["status"] != "awaiting-approval":
        raise ValueError("No pending plan")
    if (job["plan_digest"] != digest or checksum(job["plan"]) != digest
            or state["config_revision"] != job["config_revision"]
            or state["instance_id"] != job["instance_id"]):
        raise ValueError("Plan no longer matches")
    age = (now - datetime.fromisoformat(job["created"])).total_seconds()
    if not 0 <= age <= 1800:
        raise ValueError("Plan expired")
    if job["action"] in {"destroy-workspace", "restore","delete-backup","delete-retained-volume","update-infrastructure","rollback-infrastructure","configure-infrastructure"} and confirm is not True:
        raise ValueError("Explicit confirmation required")
    out = copy.deepcopy(state)
    target = active(out)
    target.update(status="queued", step="approved", approved_by=actor, approved_at=iso(now))
    return out


def cancel(state, job_id):
    job = active(state)
    if not job or job["id"] != job_id or (job["status"] not in {"queued", "awaiting-approval"} and not
            (job["action"] in {"update-backend","rollback-backend"} and job["step"] in {"prepare","publish","health-check"})):
        raise ValueError("Job cannot be cancelled")
    out = copy.deepcopy(state)
    active(out).update(status="cancelled", step="cancelled")
    return out


def meter(state, now, running):
    """Conservative cumulative runtime, including a final interval on stop.

    Only the scheduled runner touches the clock. Root disk replacement can't
    clear the ledger. The meter is approximate, not an AWS billing limit.
    """
    out = copy.deepcopy(state)
    month = now.strftime("%Y-%m")
    old = out.get("runtime_start")
    if old:
        previous = datetime.fromisoformat(old)
        if previous > now:
            raise ValueError("Clock went backwards")
        if month != out["runtime_month"]:
            first = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            previous = max(previous, first)
            out["runtime_seconds"] = 0
        out["runtime_seconds"] += max(0, int((now - previous).total_seconds()))
    elif out["runtime_month"] != month:
        out["runtime_seconds"] = 0
    out["runtime_month"] = month
    out["runtime_start"] = iso(now) if running else None
    return out

def request_stop(state, actor, now):
    out = copy.deepcopy(state)
    out["stop_requested"] = {"by": actor, "at": iso(now)}
    return out


def schedule_backup(state, now):
    """Explicit opt-in policy. Never auto-delete snapshots or start compute."""
    if active(state) or state.get("stop_requested") or not state.get("instance_id") or state.get("power")!="stopped":
        return state
    period=state["config"].get("backup_interval_hours",0)
    if not period or len(state["snapshots"])>=state["config"].get("backup_limit",7):
        return state
    previous=state.get("last_backup")
    if previous and (now-datetime.fromisoformat(previous)).total_seconds()<period*3600:
        return state
    # Stable bucket ID prevents duplicate requests in the same interval.
    job_id="auto-backup-"+str(int(now.timestamp())//(period*3600))
    if find_job(state,job_id):
        return state
    out,job=new_request(state,"backup",job_id,"backup-policy",None,now)
    out=approve(out,job_id,job["plan_digest"],"backup-policy",False,now)
    active(out)["scheduled"]=True
    return out
