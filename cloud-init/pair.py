"""Root-only fixed task, invoked via a scoped SSM document; never prints keys."""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path


class PairError(Exception):
    pass


def pair_status():
    try:
        # NeedsLogin can return nonzero with valid JSON; do not print stderr.
        result=subprocess.run(["tailscale","status","--json"],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=30)
        status=json.loads(result.stdout)
        if not isinstance(status,dict):raise ValueError()
        return status
    except Exception:
        raise PairError("status") from None


def pair(installation, job, region):
    if not re.fullmatch(r"[a-z0-9]{8,16}", installation) or not re.fullmatch(r"[a-zA-Z0-9-]{16,64}", job):
        raise PairError("not-ready")
    if os.geteuid() != 0 or not Path("/var/lib/dev-platform-ready").is_file():
        raise PairError("not-ready")
    import boto3
    ssm = boto3.client("ssm", region_name=region)
    param = f"/clouddev2/{installation}/pair/{job}"
    status = pair_status()
    if status.get("BackendState") == "NeedsMachineAuth":
        raise PairError("approval")
    # Recover already-enrolled machines without generating or consuming a key.
    if status.get("BackendState") != "Running":
        try:
            key = ssm.get_parameter(Name=param, WithDecryption=True)["Parameter"]["Value"]
        except Exception:
            raise PairError("missing-key") from None
        if not re.fullmatch(r"tskey-auth-[A-Za-z0-9_-]{12,256}", key):
            raise PairError("key-rejected")
        fd, path = tempfile.mkstemp(dir="/run", prefix="clouddev2-pair-")
        try:
            with os.fdopen(fd, "w") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(key)
            subprocess.run(["tailscale", "up", "--auth-key=file:"+path, "--ssh",
                            "--hostname=clouddev2-"+installation], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90)
        except Exception:
            if pair_status().get("BackendState")=="NeedsMachineAuth":
                raise PairError("approval") from None
            raise PairError("key-rejected") from None
        finally:
            os.unlink(path)
    else:
        try:
            subprocess.run(["tailscale", "set", "--ssh=true"], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        except Exception:
            raise PairError("status") from None
    enrolled = pair_status()
    if enrolled.get("BackendState")=="NeedsMachineAuth":
        raise PairError("approval")
    if enrolled.get("BackendState")!="Running":
        raise PairError("not-connected")
    if "tag:clouddev2-server" not in (enrolled.get("Self",{}).get("Tags") or []):
        raise PairError("wrong-tag")
    dns = enrolled.get("Self",{}).get("DNSName","").rstrip(".")
    if not re.fullmatch(r"[a-z0-9.-]+\.ts\.net", dns):
        raise PairError("dns")
    try:
        # Serve only; never expose through Funnel.
        feature_routes(read_policy())
    except Exception:
        raise PairError("https") from None
    try:
        ssm.delete_parameter(Name=param)
    except ssm.exceptions.ParameterNotFound:
        pass
    except Exception:
        raise PairError("cleanup") from None
    print(dns)


if __name__=="__main__":
    try:
        pair(*sys.argv[1:])
    except PairError as exc:
        print("CLOUDDEV2_PAIR_ERROR:"+str(exc), file=sys.stderr)
        sys.exit(1)
    except Exception:
        print("CLOUDDEV2_PAIR_ERROR:status", file=sys.stderr)
        sys.exit(1)
