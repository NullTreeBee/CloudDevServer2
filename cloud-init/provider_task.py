"""Root SSM provider transaction. Public validation and gateway source are embedded at build time."""
import base64
import fcntl
import grp
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import urllib.request

BASE=Path("/etc/clouddev2-ai")
SERVICE_DIR=Path("/opt/clouddev2-ai")
MANAGED=Path("/etc/opencode/opencode.json")
CREDENTIALS="provider-credentials"
UNIT="""[Unit]
Description=CloudDev private inference gateway
After=network-online.target dev-imds-guard.service
Requires=dev-imds-guard.service
[Service]
User=clouddev-ai
Group=clouddev-ai
ExecStart=/usr/bin/python3 -I /opt/clouddev2-ai/gateway.py
Environment=AWS_EC2_METADATA_DISABLED=true
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
CapabilityBoundingSet=
StateDirectory=clouddev2-ai
StateDirectoryMode=0700
Restart=on-failure
RestartSec=3
[Install]
WantedBy=multi-user.target
"""
TOKEN_SCRIPT="""import grp,os, pathlib, subprocess, sys, tempfile
subprocess.run(["/opt/dev-ergo-token/bin/python","-I","/usr/local/sbin/dev-ergo-token.py",sys.argv[1]],check=True,timeout=30)
source=pathlib.Path("/run/dev-ergo/token.env").read_text().strip()
prefix="AWS_BEARER_TOKEN_BEDROCK="
if not source.startswith(prefix):raise RuntimeError("Missing Bedrock credential")
directory=pathlib.Path("/run/clouddev2-ai")
directory.mkdir(mode=0o750,exist_ok=True)
group=grp.getgrnam("clouddev-ai").gr_gid
os.chown(directory,0,group);os.chmod(directory,0o750)
with tempfile.NamedTemporaryFile(mode="w",dir=directory,delete=False) as out:
    tmp=pathlib.Path(out.name);out.write(source[len(prefix):]);out.flush();os.fchmod(out.fileno(),0o640);os.fchown(out.fileno(),0,group)
os.replace(tmp,directory/"bedrock-token")
"""

def command(*args,timeout=90):
    return subprocess.run(list(map(str,args)),check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=timeout)

def atomic(path,content,mode=0o600,gid=0):
    path.parent.mkdir(mode=0o755,parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as stream:
        temp=Path(stream.name)
        try:
            stream.write(content if isinstance(content,bytes) else content.encode());stream.flush()
            os.fchmod(stream.fileno(),mode);os.fchown(stream.fileno(),0,gid);os.replace(temp,path)
        finally:temp.unlink(missing_ok=True)

def get_optional(ssm,name):
    try:return ssm.get_parameter(Name=name,WithDecryption=True)["Parameter"]["Value"]
    except ssm.exceptions.ParameterNotFound:return None

def initialize(region,bedrock):
    try:grp.getgrnam("clouddev-ai")
    except KeyError:command("useradd","--system","--user-group","--no-create-home","--shell","/usr/sbin/nologin","clouddev-ai")
    gid=grp.getgrnam("clouddev-ai").gr_gid
    BASE.mkdir(mode=0o750,exist_ok=True);os.chown(BASE,0,gid);os.chmod(BASE,0o750)
    SERVICE_DIR.mkdir(mode=0o755,exist_ok=True)
    atomic(SERVICE_DIR/"gateway.py",base64.b64decode(GATEWAY_SOURCE),0o644)
    atomic(Path("/etc/systemd/system/clouddev-ai.service"),UNIT,0o644)
    if bedrock:
        if not Path("/opt/dev-ergo-token/bin/python").exists():
            command("python3","-m","venv","/opt/dev-ergo-token",timeout=90)
        command("/opt/dev-ergo-token/bin/python","-m","pip","install","--isolated","--disable-pip-version-check","--index-url","https://pypi.org/simple","--only-binary=:all:","aws-bedrock-token-generator==1.1.0",timeout=150)
        atomic(SERVICE_DIR/"token.py",TOKEN_SCRIPT,0o644)
        atomic(Path("/etc/systemd/system/clouddev-ai-token.service"),"""[Unit]
Description=Refresh scoped Bedrock credential
After=network-online.target
[Service]
Type=oneshot
User=root
ExecStart=/usr/bin/python3 -I /opt/clouddev2-ai/token.py """+region+"\n",0o644)
        atomic(Path("/etc/systemd/system/clouddev-ai-token.timer"),"""[Unit]
Description=Refresh Bedrock token hourly
[Timer]
OnBootSec=30s
OnUnitActiveSec=1h
[Install]
WantedBy=timers.target
""",0o644)
    command("systemctl","daemon-reload")
    if bedrock:
        command("systemctl","start","clouddev-ai-token.service")
        command("systemctl","enable","--now","clouddev-ai-token.timer")
    return gid

def apply(installation,region,allowed,job,encoded):
    if os.geteuid()!=0 or not re.fullmatch(r"[a-z0-9]{8,16}",installation) or not re.fullmatch(r"[a-zA-Z0-9-]{16,64}",job) or not re.fullmatch(r"[a-z]{2}(?:-[a-z]+)+-[0-9]+",region):
        raise ValueError("Invalid provider job")
    if not effective(read_policy())["managed_ai"]:
        raise ValueError("Managed AI disabled in feature policy")
    data=json.loads(base64.b64decode(encoded,validate=True))
    config=validate(data["config"]);rotate=data["rotate"]
    if rotate is not None and (rotate=="bedrock" or rotate not in config["providers"]):
        raise ValueError("Invalid credential rotation")
    bedrock="bedrock" in config["providers"]
    if bedrock and allowed!="true":raise ValueError("Bedrock not authorized")
    import boto3
    ssm=boto3.client("ssm",region_name=region)
    prefix=f"/clouddev2/{installation}/providers/"
    name=prefix+CREDENTIALS;stage=prefix+"stage/"+job
    lockpath=Path("/run/clouddev2-provider.lock")
    with lockpath.open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        old=get_optional(ssm,name)
        previous=json.loads(old) if old else {"keys":{},"job":None}
        keys={k:v for k,v in previous["keys"].items() if k in config["providers"]}
        if rotate and previous.get("job")!=job:
            key=get_optional(ssm,stage)
            if not isinstance(key,str) or not re.fullmatch(r"[!-~]{8,512}",key):
                raise ValueError("Provider key unavailable")
            keys[rotate]=key
        if set(config["providers"])-{"bedrock"}!=set(keys):
            raise ValueError("Missing provider credential")
        saved=json.dumps({"keys":keys,"job":job},separators=(",",":"))
        if len(saved.encode())>4000:raise ValueError("Credential storage limit exceeded")
        gid=initialize(region,bedrock)
        target=BASE/"gateway.json"
        old_local=target.read_bytes() if target.exists() else None
        old_managed=MANAGED.read_bytes() if MANAGED.exists() else None
        try:
            # Secret stays in encrypted SSM and root/group-owned host config.
            if old!=saved:ssm.put_parameter(Name=name,Value=saved,Type="SecureString",Overwrite=True)
            atomic(target,json.dumps({"region":region,"config":config,"keys":keys}),0o640,gid)
            atomic(MANAGED,json.dumps(managed_config(config)),0o644)
            command("systemctl","enable","--now","clouddev-ai.service")
            command("systemctl","restart","clouddev-ai.service")
            if config["providers"]:
                import time
                for attempt in range(10):
                    try:
                        provider=next(iter(config["providers"]))
                        with urllib.request.urlopen("http://127.0.0.1:8091/"+provider+"/v1/models",timeout=2) as reply:
                            if json.load(reply).get("object")=="list":break
                    except (OSError,ValueError,KeyError):time.sleep(1)
                else:raise RuntimeError("Gateway not ready")
            command("systemctl","restart","dev-opencode.service")
        except Exception:
            if old_local is None:target.unlink(missing_ok=True)
            else:atomic(target,old_local,0o640,gid)
            if old_managed is None:MANAGED.unlink(missing_ok=True)
            else:atomic(MANAGED,old_managed,0o644)
            if old is None:
                try:ssm.delete_parameter(Name=name)
                except ssm.exceptions.ParameterNotFound:pass
            else:ssm.put_parameter(Name=name,Value=old,Type="SecureString",Overwrite=True)
            try:command("systemctl","restart","clouddev-ai.service","dev-opencode.service")
            except Exception:pass
            raise
        if rotate:
            try:ssm.delete_parameter(Name=stage)
            except ssm.exceptions.ParameterNotFound:pass
        if not bedrock:
            subprocess.run(["systemctl","disable","--now","clouddev-ai-token.timer"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            Path("/run/clouddev2-ai/bedrock-token").unlink(missing_ok=True)
        print("ready")

if __name__=="__main__":
    try:apply(*sys.argv[1:])
    except Exception:
        print("Provider configuration failed; previous configuration retained where possible",file=sys.stderr)
        sys.exit(1)
