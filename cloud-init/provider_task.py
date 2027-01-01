"""Root SSM provider transaction. Public validation and gateway source are embedded at build time."""
import base64
import fcntl
import grp
import json
import os
import pwd
import stat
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
RequiresMountsFor=/srv/dev
ConditionPathIsMountPoint=/srv/dev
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
ReadWritePaths=/srv/dev/.clouddev2-ai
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

class ProviderFailure(Exception):
    """Fixed diagnostic code, never raw exception text or credential data."""


def provider_phase(code, function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except ProviderFailure:
        raise
    except Exception:
        raise ProviderFailure(code) from None


def public_directory(path):
    # SSM sets umask 077. mkdir(mode=0755) alone actually creates 0700.
    # Repair prior failed attempts, but never follow a substituted symlink.
    path.mkdir(mode=0o755,parents=True,exist_ok=True)
    info=path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.geteuid() or info.st_mode&0o022:
        raise ProviderFailure("directory-permissions")
    os.chmod(path,0o755)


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

def prepare_usage_ledger(gid):
    mount=Path("/srv/dev")
    info=mount.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=0 or info.st_mode&0o022 or not os.path.ismount(mount):
        raise RuntimeError("Protected workspace mount unavailable")
    directory=mount/".clouddev2-ai"
    uid=pwd.getpwnam("clouddev-ai").pw_uid
    legacy=Path("/var/lib/clouddev2-ai/usage.json")
    target=directory/"usage.json"
    # Quiesce the old gateway before migrating or changing ledger ownership.
    # No old process may send more requests while the new ledger is copied.
    if Path("/etc/systemd/system/clouddev-ai.service").exists():
        command("systemctl","stop","clouddev-ai.service")
    directory.mkdir(mode=0o700,exist_ok=True)
    info=directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_mode&0o077:
        raise RuntimeError("Unsafe usage ledger directory")
    os.chown(directory,uid,gid)
    os.chmod(directory,0o700)
    if not target.exists() and not target.is_symlink() and legacy.exists():
        fd=os.open(legacy,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as stream:
            info=os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_size>65536:
                raise RuntimeError("Unsafe legacy usage ledger")
            content=stream.read(65537)
            if not isinstance(json.loads(content),dict):
                raise RuntimeError("Invalid legacy usage ledger")
        atomic(target,content)
    if target.exists() or target.is_symlink():
        fd=os.open(target,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        try:
            info=os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_size>65536:
                raise RuntimeError("Unsafe usage ledger")
            os.fchown(fd,uid,gid);os.fchmod(fd,0o600);os.fsync(fd)
        finally:os.close(fd)
        fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)

def initialize(region,bedrock):
    try:grp.getgrnam("clouddev-ai")
    except KeyError:command("useradd","--system","--user-group","--no-create-home","--shell","/usr/sbin/nologin","clouddev-ai")
    gid=grp.getgrnam("clouddev-ai").gr_gid
    BASE.mkdir(mode=0o750,exist_ok=True);os.chown(BASE,0,gid);os.chmod(BASE,0o750)
    public_directory(SERVICE_DIR)
    public_directory(MANAGED.parent)
    atomic(SERVICE_DIR/"gateway.py",base64.b64decode(GATEWAY_SOURCE),0o644)
    atomic(Path("/etc/systemd/system/clouddev-ai.service"),UNIT,0o644)
    if bedrock:
        if not Path("/opt/dev-ergo-token/bin/python").exists():
            provider_phase("bedrock-sdk",command,"python3","-m","venv","/opt/dev-ergo-token",timeout=90)
        provider_phase("bedrock-sdk",command,"/opt/dev-ergo-token/bin/python","-m","pip","install","--isolated","--disable-pip-version-check","--index-url","https://pypi.org/simple","--only-binary=:all:","aws-bedrock-token-generator==1.1.0",timeout=150)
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
    provider_phase("usage-ledger",prepare_usage_ledger,gid)
    provider_phase("service-install",command,"systemctl","daemon-reload")
    if bedrock:
        provider_phase("bedrock-token",command,"systemctl","start","clouddev-ai-token.service")
        provider_phase("bedrock-token",command,"systemctl","enable","--now","clouddev-ai-token.timer")
    return gid

def apply(installation,region,allowed,job,encoded):
    if os.geteuid()!=0 or not re.fullmatch(r"[a-z0-9]{8,16}",installation) or not re.fullmatch(r"[a-zA-Z0-9-]{16,64}",job) or not re.fullmatch(r"[a-z]{2}(?:-[a-z]+)+-[0-9]+",region):
        raise ValueError("Invalid provider job")
    if not effective(read_policy())["managed_ai"]:
        raise ProviderFailure("feature-disabled")
    if not isinstance(encoded,str) or not 4<=len(encoded)<=32768:raise ValueError("Provider settings size invalid")
    data=json.loads(base64.b64decode(encoded,validate=True))
    config=validate(data["config"]);rotate=data["rotate"]
    if rotate is not None and (rotate=="bedrock" or rotate not in config["providers"]):
        raise ValueError("Invalid credential rotation")
    bedrock="bedrock" in config["providers"]
    if bedrock and allowed!="true":raise ProviderFailure("bedrock-disabled")
    import boto3
    ssm=boto3.client("ssm",region_name=region)
    prefix=f"/clouddev2/{installation}/providers/"
    name=prefix+CREDENTIALS;stage=prefix+"stage/"+job
    lockpath=Path("/run/clouddev2-provider.lock")
    with lockpath.open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        old=provider_phase("credential-store",get_optional,ssm,name)
        previous=json.loads(old) if old else {"keys":{},"job":None}
        keys={k:v for k,v in previous["keys"].items() if k in config["providers"]}
        if rotate and previous.get("job")!=job:
            key=provider_phase("credential-store",get_optional,ssm,stage)
            if not isinstance(key,str) or not re.fullmatch(r"[!-~]{8,512}",key):
                raise ProviderFailure("missing-key")
            keys[rotate]=key
        if set(config["providers"])-{"bedrock"}!=set(keys):
            raise ProviderFailure("missing-key")
        saved=json.dumps({"keys":keys,"job":job},separators=(",",":"))
        if len(saved.encode())>4000:raise ValueError("Credential storage limit exceeded")
        gid=provider_phase("service-install",initialize,region,bedrock)
        target=BASE/"gateway.json"
        old_local=target.read_bytes() if target.exists() else None
        old_managed=MANAGED.read_bytes() if MANAGED.exists() else None
        try:
            # Secret stays in encrypted SSM and root/group-owned host config.
            if old!=saved:provider_phase("credential-store",ssm.put_parameter,Name=name,Value=saved,Type="SecureString",Overwrite=True)
            provider_phase("gateway-config",atomic,target,json.dumps({"region":region,"config":config,"keys":keys}),0o640,gid)
            provider_phase("opencode-config",atomic,MANAGED,json.dumps(managed_config(config)),0o644)
            provider_phase("gateway-start",command,"systemctl","enable","--now","clouddev-ai.service")
            provider_phase("gateway-start",command,"systemctl","restart","clouddev-ai.service")
            if config["providers"]:
                import time
                for attempt in range(10):
                    try:
                        provider=next(iter(config["providers"]))
                        with urllib.request.urlopen("http://127.0.0.1:8091/"+provider+"/v1/models",timeout=2) as reply:
                            if json.load(reply).get("object")=="list":break
                    except (OSError,ValueError,KeyError):time.sleep(1)
                else:raise ProviderFailure("gateway-health")
            provider_phase("opencode-restart",command,"systemctl","restart","dev-opencode.service")
        except Exception:
            try:
                rollback(target,old_local,old_managed,ssm,name,old,gid)
            except Exception:
                raise ProviderFailure("rollback") from None
            raise
        if rotate:
            try:ssm.delete_parameter(Name=stage)
            except ssm.exceptions.ParameterNotFound:pass
        if not bedrock:
            subprocess.run(["systemctl","disable","--now","clouddev-ai-token.timer"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            Path("/run/clouddev2-ai/bedrock-token").unlink(missing_ok=True)
        print("ready")


def rollback(target,old_local,old_managed,ssm,name,old,gid):
    if old_local is None:target.unlink(missing_ok=True)
    else:atomic(target,old_local,0o640,gid)
    if old_managed is None:MANAGED.unlink(missing_ok=True)
    else:atomic(MANAGED,old_managed,0o644)
    if old is None:
        try:ssm.delete_parameter(Name=name)
        except ssm.exceptions.ParameterNotFound:pass
    else:ssm.put_parameter(Name=name,Value=old,Type="SecureString",Overwrite=True)
    if old_local is None:
        command("systemctl","stop","clouddev-ai.service")
        command("systemctl","restart","dev-opencode.service")
    else:
        command("systemctl","restart","clouddev-ai.service","dev-opencode.service")


if __name__=="__main__":
    try:apply(*sys.argv[1:])
    except ProviderFailure as exc:
        print("CLOUDDEV2_PROVIDER_ERROR:"+str(exc),file=sys.stderr)
        sys.exit(1)
    except Exception:
        print("CLOUDDEV2_PROVIDER_ERROR:unexpected",file=sys.stderr)
        sys.exit(1)
