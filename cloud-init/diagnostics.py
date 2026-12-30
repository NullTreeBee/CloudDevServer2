"""Fixed non-secret workspace diagnostic; no logs, paths, credentials or prompts."""
import json
import os
import stat
import time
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
try:
    fd=os.open("/var/lib/clouddev2-ai/usage.json",os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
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
                services["ai_usage"]={"month":month,"providers":safe}
except (OSError,ValueError,TypeError,AttributeError):pass
print(json.dumps(services))
