"""Reviewed, append-only tailnet configuration and short-lived enrollment."""
import base64
import hashlib
import hmac
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

TAG = "tag:clouddev2-server"
BASE = "https://api.tailscale.com/api/v2"
PAIR_ERRORS = {
    "not-ready": "Workspace initialization is not complete yet.",
    "status": "Tailscale service is not responding.",
    "missing-key": "Server is not enrolled; use automatic setup or a new tagged auth key.",
    "key-rejected": "Tailscale rejected enrollment; check key expiry, tag ownership and device approval.",
    "approval": "The device is waiting for approval in Tailscale Machines.",
    "wrong-tag": "Server is enrolled but missing tag:clouddev2-server. Fix its tag, then retry without a key.",
    "not-connected": "Tailscale is not connected; check the device status.",
    "dns": "MagicDNS is not ready; enable it and retry.",
    "https": "Private HTTPS configuration failed; enable HTTPS certificates and retry.",
    "cleanup": "Connected, but temporary key cleanup failed; retry or revoke the key.",
}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Tailnet:
    def __init__(self, token):
        self.token = token
        self.deadline = time.monotonic() + 20
        self.opener = urllib.request.build_opener(NoRedirect())

    def request(self, method, path, stage, body=None, *, raw=False, etag=None, form=False):
        headers = {"Accept": "application/hujson" if raw else "application/json"}
        if self.token:
            headers["Authorization"] = ("Basic " + base64.b64encode((self.token + ":").encode()).decode()
                                        if self.token.startswith("tskey-api-") else "Bearer " + self.token)
        if etag:
            headers["If-Match"] = etag
        payload = None
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/hujson" if isinstance(body, str) else "application/json"
            payload = (urllib.parse.urlencode(body) if form else body if isinstance(body, str) else json.dumps(body)).encode()
        try:
            request = urllib.request.Request(BASE + path, data=payload, headers=headers, method=method)
            remaining=self.deadline-time.monotonic()
            if remaining<=0:raise TimeoutError()
            with self.opener.open(request, timeout=min(3,remaining)) as response:
                data = response.read(1_048_577)
                if len(data) > 1_048_576:
                    raise ValueError("response too large")
                return (data.decode(), response.headers.get("ETag")) if raw else json.loads(data) if data else {}
        except urllib.error.HTTPError as exc:
            if exc.code in (409, 412):
                raise ValueError("Tailnet changed during " + stage + "; review again.") from None
            raise ValueError(f"Tailscale {stage} failed (HTTP {exc.code}); check API token, permissions and tailnet settings.") from None
        except Exception:
            raise ValueError("Tailscale " + stage + " unavailable; retry from Review setup.") from None

    def get(self, suffix, stage, **kwargs):
        return self.request("GET", "/tailnet/-/" + suffix, stage, **kwargs)

    def post(self, suffix, stage, body, **kwargs):
        return self.request("POST", "/tailnet/-/" + suffix, stage, body, **kwargs)


# HuJSON is JSON with comments and trailing commas. Retain exact original
# text, adding only missing entries, including inside existing containers.
def parse_policy(raw):
    decoder = json.JSONDecoder()
    spans = {}
    pos = 0
    def space():
        nonlocal pos
        while pos < len(raw):
            if raw[pos].isspace():
                pos += 1
            elif raw.startswith("//", pos):
                end = raw.find("\n", pos)
                pos = len(raw) if end < 0 else end + 1
            elif raw.startswith("/*", pos):
                end = raw.find("*/", pos + 2)
                if end < 0:
                    raise ValueError("Unterminated policy comment")
                pos = end + 2
            else:
                break
    def parse(path, depth=0):
        nonlocal pos
        if depth > 60:
            raise ValueError("Policy nested too deeply")
        space()
        if pos >= len(raw):
            raise ValueError("Incomplete policy")
        start = pos
        ch = raw[pos]
        if ch not in "{[":
            result, pos = decoder.raw_decode(raw, pos)
            return result
        obj = ch == "{"
        result = {} if obj else []
        close = "}" if obj else "]"
        pos += 1
        space()
        trailing = False
        while pos < len(raw) and raw[pos] != close:
            if obj:
                key, pos = decoder.raw_decode(raw, pos)
                if not isinstance(key, str) or key in result:
                    raise ValueError("Unsupported duplicate policy key")
                space()
                if raw[pos:pos+1] != ":":
                    raise ValueError("Invalid policy")
                pos += 1
                result[key] = parse(path+(key,), depth+1)
            else:
                result.append(parse(path+(len(result),), depth+1))
            space()
            trailing = raw[pos:pos+1] == ","
            if trailing:
                pos += 1
                space()
            elif raw[pos:pos+1] != close:
                raise ValueError("Invalid policy")
        if raw[pos:pos+1] != close:
            raise ValueError("Incomplete policy")
        spans[path] = (start, pos, bool(result) and not trailing)
        pos += 1
        return result
    value = parse(())
    space()
    if pos != len(raw) or not isinstance(value, dict):
        raise ValueError("Unsupported tailnet policy format")
    return value, spans


def append_policy(raw, source):
    changes = []
    def insert(path, key, value):
        nonlocal raw
        current, spans = parse_policy(raw)
        container = current
        for part in path:
            container = container[part]
        if key is None and value in container or key is not None and key in container:
            return False
        _, end, comma = spans[path]
        entry = (json.dumps(key) + ": " if key is not None else "") + json.dumps(value, ensure_ascii=True)
        raw = raw[:end] + ("," if comma else "") + "\n  " + entry + "\n" + raw[end:]
        parse_policy(raw)
        return True
    policy, _ = parse_policy(raw)
    if "tagOwners" not in policy:
        insert((), "tagOwners", {})
    if insert(("tagOwners",), TAG, [source]):
        changes.append("Create " + TAG + " owned by " + source)
    grant = {"src": [source], "dst": [TAG], "ip": ["tcp:22", "tcp:8445-8451"]}
    ssh = {"action": "check", "src": [source], "dst": [TAG], "users": ["dev"], "checkPeriod": "12h"}
    for field, value, description in (("grants", grant, "Grant TCP 22 and 8445–8451 to " + source),
                                      ("ssh", ssh, "Allow " + source + " to SSH as dev (12-hour identity check)")):
        if field not in policy:
            insert((), field, [])
        if insert((field,), None, value):
            changes.append(description)
    return raw, changes


def valid_api_token(token):
    return isinstance(token, str) and re.fullmatch(r"tskey-api-[A-Za-z0-9_-]{12,256}", token)


def valid_auth_key(key):
    return isinstance(key, str) and re.fullmatch(r"tskey-auth-[A-Za-z0-9_-]{12,256}", key)


def plan_request(data):
    required = {"mode", "token", "source", "federation", "retag"}
    if data.get("mode") == "apply":
        required |= {"id", "confirm"}
    if set(data) != required or not valid_api_token(data.get("token")):
        raise ValueError("Enter a temporary Tailscale API access token (tskey-api-...)")
    source = data["source"]
    if not isinstance(source, str) or not re.fullmatch(r"[A-Za-z0-9._+%-]{1,100}@[A-Za-z0-9.-]{1,150}\.[A-Za-z]{2,20}", source):
        raise ValueError("Enter your exact Tailscale sign-in email")
    if type(data["federation"]) is not bool or type(data["retag"]) is not bool:
        raise ValueError("Choose setup options")
    if data["mode"] == "apply" and data["confirm"] is not True:
        raise ValueError("Review and approve the tailnet changes")


def prepare(client, state, installation, source, federation, retag, identity):
    raw, etag = client.get("acl", "policy read", raw=True)
    if not etag:
        raise ValueError("Tailscale did not supply a policy version; use manual setup")
    prefs = client.get("dns/preferences", "MagicDNS read")
    settings = client.get("settings", "HTTPS settings read")
    if type(prefs.get("magicDNS")) is not bool or type(settings.get("httpsEnabled")) is not bool:
        raise ValueError("Unexpected Tailscale settings response; use manual setup")
    updated, changes = append_policy(raw, source)
    if updated != raw and settings.get("aclsExternallyManagedOn"):
        raise ValueError("Tailnet policy is managed externally. Use manual setup with your policy repository.")
    if not prefs.get("magicDNS"):
        changes.append("Enable MagicDNS (tailnet-wide)")
    if not settings.get("httpsEnabled"):
        changes.append("Enable HTTPS certificates (certified hostnames enter public certificate logs)")
    device = None
    if state.get("instance_id") and state.get("power") == "running":
        devices = client.get("devices", "device lookup").get("devices", [])
        matches = [item for item in devices if item.get("hostname") == "clouddev2-" + installation]
        if len(matches) > 1:
            raise ValueError("Multiple matching devices in Tailscale; resolve them in Machines before automatic setup.")
        if matches:
            item = matches[0]
            device_id = item.get("nodeId") or item.get("id")
            if not isinstance(device_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", device_id):
                raise ValueError("Unable to identify the existing Tailscale device")
            tags = sorted(item.get("tags") or [])
            device = {"id": device_id, "hostname": item["hostname"], "tags": tags, "owner": item.get("user"), "addresses": item.get("addresses", []),
                      "authorized": item.get("authorized")}
            if TAG not in tags:
                if not retag or item.get("user") != source:
                    raise ValueError("Existing device lacks the required tag. Select the explicit retag option for your own device, or edit its tags in Machines.")
                changes.append("Add " + TAG + " to " + device["hostname"] + " (" + ", ".join(device["addresses"]) + "); retain existing tags")
            if device["authorized"] is False:
                changes.append("Device approval is pending; approve it in Tailscale Machines if required")
        changes.append("Retry private routes on the existing device" if device else "Create a one-use, tagged enrollment key (expires in one hour)")
    trust = None
    previous = state.get("tailscale_federation")
    if federation:
        if not identity:
            raise ValueError("Automatic future enrollment needs the updated AWS stack and enabled outbound identity federation. You can continue without it.")
        trust = {**identity, "audience": "api.tailscale.com/clouddev2-" + installation}
        if previous:
            if any(previous.get(k) != v for k,v in trust.items()):
                raise ValueError("An existing federation credential belongs to another identity. Revoke it before replacing.")
            remote = client.get("keys/" + previous["client_id"], "existing workload trust read")
            if (any(remote.get(k)!=trust[k] for k in ("issuer","subject","audience")) or remote.get("scopes")!=["auth_keys"]
                    or remote.get("tags")!=[TAG] or remote.get("invalid")):
                raise ValueError("Existing workload trust no longer matches the reviewed identity. Disable it and review a new setup.")
            trust = previous
            changes.append("Keep existing scoped workload federation")
        else:
            changes.append("Create AWS workload trust for the exact lifecycle role; auth_keys only, dedicated tag")
    elif previous:
        changes.append("Keep existing workload federation (disable separately if desired)")
    if not state.get("instance_id"):
        changes.append("Enroll automatically after installation" if trust or previous else "Prepare network now; return when workspace is running to enroll")
    return {"policy_sha": hashlib.sha256(raw.encode()).hexdigest(), "etag": etag, "policy": updated,
            "dns": not prefs.get("magicDNS"), "https": not settings.get("httpsEnabled"),
            "device": device, "source": source, "trust": trust, "existing_trust": previous,
            "changes": changes, "instance_id": state.get("instance_id"), "power": state.get("power")}


def digest_plan(token, plan):
    return hmac.new(token.encode(), json.dumps(plan, sort_keys=True, separators=(",", ":")).encode(), hashlib.sha256).hexdigest()


def apply_network(client, plan, installation):
    if hashlib.sha256(plan["policy"].encode()).hexdigest() != plan["policy_sha"]:
        client.post("acl", "policy update", plan["policy"], etag=plan["etag"], raw=True)
    if plan["dns"]:
        client.post("dns/preferences", "MagicDNS enable", {"magicDNS": True})
    if plan["https"]:
        client.request("PATCH", "/tailnet/-/settings", "HTTPS enable", {"httpsEnabled": True})
    device = plan["device"]
    if device and TAG not in device["tags"]:
        latest=client.request("GET","/device/"+device["id"],"device recheck")
        if latest.get("hostname")!=device["hostname"] or sorted(latest.get("tags") or [])!=device["tags"] or latest.get("user")!=device["owner"]:
            raise ValueError("Existing device changed during setup; review again before tagging.")
        client.request("POST", "/device/" + device["id"] + "/tags", "device tagging", {"tags": [*device["tags"], TAG]})
    trust = plan["trust"]
    if trust and not trust.get("client_id"):
        result = client.post("keys", "workload trust creation", {"keyType": "federated", "description": "CloudDev2 " + installation,
            "scopes": ["auth_keys"], "tags": [TAG], **trust})
        # Tailscale's generated client ID is the non-secret key identifier.
        client_id = result.get("id")
        if not isinstance(client_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,256}", client_id):
            raise ValueError("Workload trust created but its client ID was not returned; inspect Trust credentials before retrying.")
        trust = {**trust, "client_id": client_id}
    return trust


def mint_key(client, installation):
    result = client.post("keys", "one-use key creation", {"capabilities": {"devices": {"create": {
        "reusable": False, "ephemeral": False, "preauthorized": True, "tags": [TAG]}}},
        "expirySeconds": 3600, "description": "CloudDev2 " + installation})
    if not valid_auth_key(result.get("key")):
        raise ValueError("Tailscale did not return an enrollment key")
    return result["key"]


def aws_query(client, service, region, url, params):
    """Compatibility with Lambda's older built-in botocore service models."""
    from botocore.auth import SigV4Auth
    from botocore.awsrequest import AWSRequest
    from xml.etree import ElementTree
    body=urllib.parse.urlencode(params).encode()
    request=AWSRequest(method="POST",url=url,data=body,headers={"Content-Type":"application/x-www-form-urlencoded"})
    credentials=client._request_signer._credentials.get_frozen_credentials()
    SigV4Auth(credentials,service,region).add_auth(request)
    with urllib.request.build_opener(NoRedirect()).open(urllib.request.Request(url,data=body,method="POST",headers=dict(request.headers)),timeout=4) as response:
        root=ElementTree.fromstring(response.read(65536))
    return {node.tag.rsplit("}",1)[-1]:node.text for node in root.iter() if not len(node)}


def aws_identity(boto3, env):
    role = env.get("TAILSCALE_RUNNER_ROLE")
    if not role:
        return None
    try:
        from botocore.config import Config
        iam=boto3.client("iam",config=Config(connect_timeout=2,read_timeout=3,retries={"total_max_attempts":1}))
        if hasattr(iam,"get_outbound_web_identity_federation_info"):
            info=iam.get_outbound_web_identity_federation_info()
        else:
            info=aws_query(iam,"iam","us-east-1","https://iam.amazonaws.com/",{"Action":"GetOutboundWebIdentityFederationInfo","Version":"2010-05-08"})
        if info.get("JwtVendingEnabled") not in (True,"true"):return None
        issuer = info.get("IssuerIdentifier")
        if not isinstance(issuer, str) or not re.fullmatch(r"https://[a-z0-9.-]+\.tokens\.sts\.global\.api\.aws", issuer):
            return None
        return {"issuer": issuer, "subject": role}
    except Exception:
        return None


def federated_key(sts, trust, installation):
    try:
        if hasattr(sts,"get_web_identity_token"):
            result = sts.get_web_identity_token(Audience=[trust["audience"]], DurationSeconds=300, SigningAlgorithm="RS256")
        else:
            region=sts.meta.region_name
            result=aws_query(sts,"sts",region,"https://sts."+region+".amazonaws.com/",{"Action":"GetWebIdentityToken","Version":"2011-06-15","Audience.member.1":trust["audience"],"DurationSeconds":"300","SigningAlgorithm":"RS256"})
        jwt = result["WebIdentityToken"]
    except Exception:
        raise ValueError("AWS identity token unavailable; verify outbound federation, runner permissions and SDK support.") from None
    result = Tailnet(None).request("POST", "/oauth/token-exchange", "workload token exchange",
                                  {"client_id": trust["client_id"], "jwt": jwt}, form=True)
    if not isinstance(result.get("access_token"), str) or not result["access_token"]:
        raise ValueError("Tailscale workload token exchange returned no access token")
    return mint_key(Tailnet(result["access_token"]), installation)
