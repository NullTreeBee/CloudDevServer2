"""Fixed non-secret workspace diagnostic; no logs, paths, credentials or prompts."""
import json
import shutil
import subprocess
from pathlib import Path

services={}
for name in ("dev-opencode","dev-code-server","dev-files","tailscaled","dev-imds-guard"):
    services[name]="active" if subprocess.run(["systemctl","is-active","--quiet",name],timeout=5).returncode==0 else "inactive"
for label,path in (("workspace","/srv/dev"),("root","/")):
    usage=shutil.disk_usage(path)
    services[label+"_disk_used_percent"]=round(usage.used/usage.total*100)
services["bootstrap"]="ready" if Path("/var/lib/dev-platform-ready").exists() else "not ready"
print(json.dumps(services))
