"""Root-only fixed task, invoked via a scoped SSM document; never prints keys."""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path


def pair(installation, job, region):
    if not re.fullmatch(r"[a-z0-9]{8,16}", installation) or not re.fullmatch(r"[a-zA-Z0-9-]{16,64}", job):
        raise ValueError("Invalid enrollment identity")
    if os.geteuid() != 0 or not Path("/var/lib/dev-platform-ready").is_file():
        raise ValueError("Workspace not ready")
    import boto3
    ssm = boto3.client("ssm", region_name=region)
    param = f"/clouddev2/{installation}/pair/{job}"
    # Recover a completed enrollment after a lost SSM response without a key.
    status = json.loads(subprocess.run(["tailscale", "status", "--json"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30).stdout)
    if status.get("BackendState") != "Running":
        key = ssm.get_parameter(Name=param, WithDecryption=True)["Parameter"]["Value"]
        if not re.fullmatch(r"tskey-auth-[A-Za-z0-9_-]{12,256}", key):
            raise ValueError("Invalid auth key format")
        fd, path = tempfile.mkstemp(dir="/run", prefix="clouddev2-pair-")
        try:
            with os.fdopen(fd, "w") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(key)
            subprocess.run(["tailscale", "up", "--auth-key=file:"+path, "--ssh",
                            "--hostname=clouddev2-"+installation], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90)
        finally:
            os.unlink(path)
    else:
        subprocess.run(["tailscale", "set", "--ssh=true"], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    enrolled = json.loads(subprocess.check_output(["tailscale","status","--json"],stderr=subprocess.DEVNULL))
    if "tag:clouddev2-server" not in (enrolled.get("Self",{}).get("Tags") or []):
        raise ValueError("Use a dedicated V2 tagged node")
    # Serve only; never expose through Funnel. HTTPS must be enabled in the tailnet.
    for port, target in ((8446,4096),(8445,8080),(8447,8090),(8448,8092),(8449,8093),(8450,8094),(8451,8095)):
        subprocess.run(["tailscale","serve","--bg",f"--https={port}",f"http://127.0.0.1:{target}"],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=50)
    status = json.loads(subprocess.check_output(["tailscale","status","--json"],stderr=subprocess.DEVNULL))
    dns = status.get("Self",{}).get("DNSName","").rstrip(".")
    if status.get("BackendState") != "Running" or not re.fullmatch(r"[a-z0-9.-]+\.ts\.net", dns):
        raise ValueError("Tailscale connection not ready")
    try:
        ssm.delete_parameter(Name=param)
    except ssm.exceptions.ParameterNotFound:
        pass
    print(dns)


if __name__=="__main__":
    try:
        pair(*sys.argv[1:])
    except Exception:
        print("Tailscale enrollment failed; check auth key, HTTPS and tailnet policy", file=sys.stderr)
        sys.exit(1)
