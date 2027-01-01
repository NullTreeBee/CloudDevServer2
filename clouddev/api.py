"""HTTP API routes. AWS API Gateway verifies JWT signature and issuer first."""
import json
import os
import time


def error_response(status, body):
    return {"statusCode": status, "headers": {
        "Content-Type": "application/json", "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff"}, "body": json.dumps(body)}


def actor_from_event(event, client_id, recent=False, now=None):
    claims = event.get("requestContext", {}).get("authorizer", {}).get("jwt", {}).get("claims", {})
    if claims.get("token_use") != "access" or claims.get("client_id") != client_id:
        raise PermissionError("Sign in required")
    if not isinstance(claims.get("sub"), str) or not claims["sub"]:
        raise PermissionError("Missing identity")
    # Self-signup is disabled; group membership is also checked on every request.
    groups = claims.get("cognito:groups", "")
    if isinstance(groups, str):
        # API Gateway can serialize Cognito arrays as a bracketed comma-separated string.
        try:
            parsed=json.loads(groups)
        except ValueError:
            parsed=[part.strip() for part in groups[1:-1].split(",")] if groups.startswith("[") and groups.endswith("]") else [groups]
        groups=parsed if isinstance(parsed,list) else [parsed]
    if not isinstance(groups, list) or "administrators" not in groups:
        raise PermissionError("Administrator access required")
    if recent:
        try:
            age = (time.time() if now is None else now) - float(claims["auth_time"])
        except (ValueError, KeyError, TypeError):
            raise PermissionError("Fresh sign-in required") from None
        if not 0 <= age <= 900:
            raise PermissionError("Fresh sign-in required")
    return claims["sub"]


def body_object(event):
    raw = event.get("body") or "{}"
    if event.get("isBase64Encoded") or not isinstance(raw, str) or len(raw) > 16384:
        raise ValueError("Invalid request")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Request must be an object")
    return data


def route(event, store, default, client_id, now, region, secure_parameters=None, installation=None, releases=None, metrics=None, runtime=None):
    from clouddev.config import WorkspaceConfig
    from clouddev.state import new_request, approve, cancel, request_stop, find_job, update_queue_supported, validate_queue_request, queue_releases, queue_results, recommended_setup, recommended_setup_supported
    from clouddev.store import Conflict
    method = event.get("requestContext", {}).get("http", {}).get("method")
    path = event.get("rawPath")
    try:
        data = {} if method=="GET" else body_object(event)
        recent = method != "GET" and not (path=="/api/jobs" and data.get("action") in ("start","stop","diagnose","discover-models","schedule-stop","cancel-scheduled-stop")) and path not in {"/api/cancel","/api/stop-now"}
        actor = actor_from_event(event, client_id, recent=recent, now=now.timestamp())
        state = store.read(default)
        if method == "GET" and path == "/api/status":
            if runtime:
                state={**state,"release_runtime":{**state.get("release_runtime",{}),"api":runtime}}
            return error_response(200, {**state,"update_queue_supported":update_queue_supported(state),
                "recommended_setup":recommended_setup(state) if not state.get("instance_id") and state.get("power","absent")=="absent" and recommended_setup_supported(state) else None})
        if method=="GET" and path=="/api/catalog":
            if releases is None:return error_response(503,{"error":"Release catalogue unavailable"})
            return error_response(200,{"entries":releases.catalog()})
        if method == "GET" and path == "/api/usage":
            if metrics is None:
                return error_response(503, {"error":"Usage service unavailable"})
            return error_response(200, metrics(state))
        if method != "POST":
            return error_response(404, {"error": "Not found"})
        if path == "/api/jobs":
            if set(data) - {"id", "action", "config", "snapshot_id", "volume_id", "component","minutes"}:
                raise ValueError("Unknown request fields")
            if "minutes" in data and data.get("action")!="schedule-stop":raise ValueError("Unexpected stop delay")
            proposed = data.get("config")
            if data.get("action") in {"pair-tailscale","configure-providers"}:
                raise ValueError("Use the dedicated pairing endpoint")
            if data.get("action") in {"update-controller","update-backend","update-tool","update-infrastructure"}:
                raise ValueError("Choose an immutable GitHub release")
            if data.get("action") == "rollback-controller":
                proposed = {"digest":state.get("controller_history",["builtin"])[0]} if state.get("controller_history") else None
            elif data.get("action")=="discover-models":
                proposed={"provider":data.get("component")}
            elif data.get("action")=="schedule-stop":
                if set(data)!={"id","action","minutes"}:raise ValueError("Invalid stop schedule")
                proposed={"minutes":data["minutes"]}
            elif data.get("action")=="rollback-infrastructure":
                history=state.get("infra_history",[])
                proposed={"settings":history[0]} if history else None
            elif data.get("action") == "rollback-backend":
                component=data.get("component")
                history=state.get("backend_history",{}).get(component,[])
                proposed={"component":component,"version":history[0]} if history else None
            elif data.get("action") in {"restore","delete-backup"}:
                proposed = {"snapshot_id": data.get("snapshot_id")}
            elif data.get("action")=="delete-retained-volume":
                proposed={"volume_id":data.get("volume_id")}
            elif data.get("action") == "configure-infrastructure":
                if set(data)!={"id","action","config"}:raise ValueError("Invalid infrastructure settings request")
                proposed={"settings":proposed}
            elif data.get("action") == "configure-recommended":
                if set(data)!={"id","action"}:raise ValueError("Invalid recommended setup request")
                proposed=None
            elif data.get("action") == "configure-budget":
                if set(data)!={"id","action","config"}:raise ValueError("Invalid budget settings request")
            elif data.get("action") == "configure-features":
                if set(data)!={"id","action","config"}:raise ValueError("Invalid feature settings request")
            elif proposed is not None:
                if data.get("action")=="configure" and isinstance(proposed,dict):
                    proposed={**{k:state["config"][k] for k in ("diagnostic_interval_minutes","gp3_monthly_mills_per_gib","budget_scope","monthly_budget_usd","ergo_monthly_budget_usd") if k in state["config"]},**proposed}
                proposed = WorkspaceConfig.from_dict(proposed).to_dict()
                if proposed["region"] != region or proposed["bedrock_region"] != region:
                    raise ValueError("This installation supports its own AWS region only")
            if data.get("action") == "configure" and proposed is None:
                raise ValueError("Configuration is required")
            updated, job = new_request(state, data.get("action"), data.get("id"), actor, proposed, now)
            if updated != state:
                store.write(state, updated)
            return error_response(202, {"job": job})
        if path == "/api/catalog-release":
            if releases is None:raise ValueError("Release support unavailable")
            if set(data)=={"id","digests","confirm"}:
                if data["confirm"] is not True:raise ValueError("Confirm the selected software updates")
                prior=validate_queue_request(state,data["id"],data["digests"],actor)
                if prior:return error_response(202,{"jobs":queue_results(state,prior),"accepted":True})
                verified=releases.listed_many(data["digests"])
                updated,jobs=queue_releases(state,data["id"],data["digests"],actor,verified,now)
                if updated!=state:store.write(state,updated)
                return error_response(202,{"jobs":jobs,"accepted":True})
            if set(data)!={"id","digest"}:raise ValueError("Invalid catalog request")
            verified=releases.listed(data["digest"]);job_id=data["id"]
            if "infrastructure" in verified:
                action="update-infrastructure"
                verified={"digest":verified["digest"],"version":verified["version"],"settings":verified["infrastructure"]}
            else:action="update-backend" if "component" in verified else "update-tool" if "tool" in verified else "update-controller"
            updated,job=new_request(state,action,job_id,actor,verified,now)
            if updated!=state:store.write(state,updated)
            return error_response(202,{"job":job})
        if path == "/api/release-source":
            import re
            from clouddev.releases import release_token_name
            if set(data)!={"token"} or secure_parameters is None or releases is None or releases.source is None:
                raise ValueError("GitHub release source unavailable")
            name=release_token_name(installation)
            token=data["token"]
            if token is None:
                try:secure_parameters.delete_parameter(Name=name)
                except Exception as exc:
                    if getattr(exc,"response",{}).get("Error",{}).get("Code")!="ParameterNotFound":raise
                return error_response(200,{"connected":False})
            if not isinstance(token,str) or not re.fullmatch(r"github_pat_[A-Za-z0-9_]{20,500}",token):
                raise ValueError("Use a fine-grained repository read-only GitHub token")
            releases.source.check_access(token)
            secure_parameters.put_parameter(Name=name,Value=token,Type="SecureString",Tier="Standard",Overwrite=True)
            return error_response(200,{"connected":True})
        if path == "/api/providers":
            import re
            from clouddev.providers import initial,proposal
            if set(data)!={"id","config","rotate","key"} or secure_parameters is None:
                raise ValueError("Invalid provider request")
            key=data["key"]
            if key is not None and (not isinstance(key,str) or not re.fullmatch(r"[!-~]{8,512}",key)):
                raise ValueError("Enter a valid provider API key")
            proposed=proposal(state.get("ai",initial()),data["config"],data["rotate"],key is not None)
            updated,job=new_request(state,"configure-providers",data["id"],actor,proposed,now)
            if updated==state:return error_response(202,{"job":job})
            name=f"/clouddev2/{installation}/providers/stage/{job['id']}"
            if key is not None:
                secure_parameters.put_parameter(Name=name,Value=key,Type="SecureString",Overwrite=False)
            try:store.write(state,updated)
            except Conflict:
                if key is not None:secure_parameters.delete_parameter(Name=name)
                raise
            return error_response(202,{"job":job})
        if path == "/api/pair":
            import re
            if set(data) != {"id", "key"} or secure_parameters is None:
                raise ValueError("Invalid pairing request")
            key = data["key"]
            if not isinstance(key, str) or not re.fullmatch(r"tskey-auth-[A-Za-z0-9_-]{12,256}", key):
                raise ValueError("Enter a valid Tailscale auth key")
            updated, job = new_request(state, "pair-tailscale", data["id"], actor, None, now)
            if updated == state:
                return error_response(202, {"job": job})
            name = f"/clouddev2/{installation}/pair/{job['id']}"
            secure_parameters.put_parameter(Name=name, Value=key, Type="SecureString", Overwrite=False)
            try:
                store.write(state, updated)
            except Conflict:
                secure_parameters.delete_parameter(Name=name)
                raise
            except Exception:
                # On an ambiguous write, avoid deleting a key the worker may need.
                raise
            return error_response(202, {"job": job})
        if path == "/api/approve":
            if set(data) - {"id", "digest", "confirm"}:
                raise ValueError("Unknown approval fields")
            updated = approve(state, data.get("id"), data.get("digest"), actor, data.get("confirm"), now)
            store.write(state, updated)
            return error_response(202, {"accepted": True})
        if path == "/api/stop-now":
            if data:
                raise ValueError("Unexpected stop parameters")
            store.write(state,request_stop(state,actor,now))
            return error_response(202,{"accepted":True})
        if path == "/api/cancel":
            if set(data) != {"id"}:
                raise ValueError("Invalid cancellation")
            pending=find_job(state,data["id"])
            store.write(state, cancel(state, data["id"]))
            if pending and pending["action"] in {"pair-tailscale","configure-providers"} and secure_parameters:
                try:
                    prefix="pair" if pending["action"]=="pair-tailscale" else "providers/stage"
                    secure_parameters.delete_parameter(Name=f"/clouddev2/{installation}/{prefix}/{pending['id']}")
                except Exception:pass
            return error_response(202, {"accepted": True})
        return error_response(404, {"error": "Not found"})
    except PermissionError as exc:
        return error_response(403, {"error": str(exc)})
    except Conflict:
        return error_response(409, {"error": "State changed; reload and retry"})
    except (ValueError, TypeError, KeyError) as exc:
        # JSON parser exceptions may include raw user input; avoid echoing.
        return error_response(400, {"error": "Invalid request" if isinstance(exc, (json.JSONDecodeError, KeyError, TypeError)) else str(exc)})
    except Exception:
        return error_response(500, {"error": "Management request failed"})
