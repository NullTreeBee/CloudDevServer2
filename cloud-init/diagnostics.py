"""Fixed non-secret workspace diagnostic; no logs, paths, credentials or prompts."""
import json
import os
import stat
import time
import shutil
import subprocess
from pathlib import Path

services={}
for name in ("dev-opencode","dev-code-server","dev-files","tailscaled","dev-imds-guard","clouddev-ai","clouddev-ai-token.timer"):
    services[name]="active" if subprocess.run(["systemctl","is-active","--quiet",name],timeout=5).returncode==0 else "inactive"
for label,path in (("workspace","/srv/dev"),("root","/")):
    usage=shutil.disk_usage(path)
    services[label+"_disk_used_percent"]=round(usage.used/usage.total*100)
services["bootstrap"]="ready" if Path("/var/lib/dev-platform-ready").exists() else "not ready"
try:
    ledger=Path("/srv/dev/.clouddev2-ai/usage.json")
    if not ledger.exists() and not ledger.is_symlink():ledger=Path("/var/lib/clouddev2-ai/usage.json")
    fd=os.open(ledger,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        if stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            data=json.loads(stream.read(65536))
            month=time.strftime("%Y-%m",time.gmtime())
            if data.get("month")==month:
                allowed=("bedrock","gemini","openai","anthropic","openrouter","mistral","deepseek")
                fields=("requests","throttled","reserved_tokens","reported_input_tokens","reported_output_tokens","reported_requests")
                safe={}
                for name in allowed:
                    row=data.get("providers",{}).get(name,{})
                    if isinstance(row,dict) and all(type(row.get(k)) is int and 0<=row[k]<=10**15 for k in fields):
                        safe[name]={k:row[k] for k in fields}
                    if name in safe and data.get("day")==time.strftime("%Y-%m-%d",time.gmtime()) and type(row.get("daily_reserved_tokens")) is int and 0<=row["daily_reserved_tokens"]<=row["reserved_tokens"]:
                        safe[name]["daily_reserved_tokens"]=row["daily_reserved_tokens"]
                services["ai_usage"]={"month":month,"providers":safe}
                if data.get("day")==time.strftime("%Y-%m-%d",time.gmtime()):
                    services["ai_usage"]["day"]=data["day"]
except (OSError,ValueError,TypeError,AttributeError):pass
# Fixed non-secret machine telemetry. No process names, paths or CLI credentials.
try:
    memory={}
    with open("/proc/meminfo") as stream:
        for line in stream:
            field,value=line.split(":",1)
            if field in {"MemTotal","MemAvailable"}:memory[field]=int(value.split()[0])
    services["memory_used_percent"]=round(100*(memory["MemTotal"]-memory["MemAvailable"])/memory["MemTotal"])
    services["memory_total_mib"]=round(memory["MemTotal"]/1024)
    services["cpu_count"]=os.cpu_count() or 1
    services["load_1m"]=round(os.getloadavg()[0],2)
except (OSError,ValueError,KeyError,ZeroDivisionError):pass
# Execute the dev-owned CLI only as dev; print just a validated version.
try:
    output=subprocess.check_output(["runuser","-u","dev","--","env","HOME=/srv/dev/home","AWS_EC2_METADATA_DISABLED=true",
        "/srv/dev/home/.local/bin/codex","--version"],text=True,stderr=subprocess.DEVNULL,timeout=8).strip()
    import re
    match=re.fullmatch(r"(?:codex-cli |codex )?([0-9]+\.[0-9]+\.[0-9]+)",output)
    if match:services["codex_version"]=match[1]
except (OSError,subprocess.SubprocessError):pass
services["hub_activity"]=activity()
print(json.dumps(services))
