"""Root-side fixed route reconciliation; never resets unrelated tailnet routes."""
import json
import subprocess


def feature_command(*args):
    subprocess.run(args, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=35)


def feature_routes(value):
    result = subprocess.run(["tailscale", "status", "--json"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10)
    status = json.loads(result.stdout)
    if status.get("BackendState") != "Running":
        if (status.get("Self") or {}).get("DNSName"):
            raise ValueError("Paired Tailscale node is not connected")
        return  # pairing applies the same policy later
    if result.returncode!=0:raise ValueError("Tailscale status failed")
    if "tag:clouddev2-server" not in (status.get("Self", {}).get("Tags") or []):
        raise ValueError("Unexpected tailnet node")
    dns = status.get("Self", {}).get("DNSName", "").rstrip(".")
    if not dns:
        raise ValueError("Missing tailnet DNS")
    current = json.loads(subprocess.check_output(["tailscale", "serve", "status", "--json"], timeout=10)) or {}
    for port, target in routes(value).items():
        entry = (current.get("Web") or {}).get(f"{dns}:{port}", {})
        handler = (entry.get("Handlers") or {}).get("/", {})
        if target is None:
            if handler:
                feature_command("tailscale", "serve", "--bg", f"--https={port}", "off")
        elif handler.get("Proxy") != f"http://127.0.0.1:{target}":
            feature_command("tailscale", "serve", "--bg", f"--https={port}", f"http://127.0.0.1:{target}")
    verified = json.loads(subprocess.check_output(["tailscale", "serve", "status", "--json"], timeout=10)) or {}
    for port, target in routes(value).items():
        key=f"{dns}:{port}"
        handler=((verified.get("Web") or {}).get(key,{}).get("Handlers") or {}).get("/")
        if target is None and handler or target is not None and (handler or {}).get("Proxy")!=f"http://127.0.0.1:{target}":
            raise ValueError("Private route did not match feature policy")
        if (verified.get("AllowFunnel") or {}).get(key):
            raise ValueError("Managed port is not private")
