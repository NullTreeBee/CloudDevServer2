"""Install the build-time hub bundle as root, then run it only as dev."""
import base64
import gzip
import hashlib
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
import urllib.request
import urllib.error

ROOT=Path("/opt/clouddev2")
DROP=Path("/etc/systemd/system/dev-files.service.d/50-hub.conf")

def command(*args):
    subprocess.run(args,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=60)

def atomic(path,data):
    fd,name=tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as stream:
            os.fchmod(stream.fileno(),0o644);stream.write(data)
        os.replace(name,path)
    finally:
        if os.path.exists(name):os.unlink(name)

def install():
    if os.geteuid()!=0:raise ValueError("Root installer required")
    command("mountpoint","-q","/srv/dev")
    command("id","dev")
    contents=json.loads(gzip.decompress(base64.b64decode(HUB_BUNDLE)))
    version=hashlib.sha256(HUB_BUNDLE.encode()).hexdigest()[:16]
    target=ROOT/("hub-"+version)
    target.mkdir(mode=0o755,exist_ok=True)
    if set(contents)!={"server.py","gitops.py","agents.py","previews.py","github_login.py","index.html","style.css","app.js","files.py","features.py"}:
        raise ValueError("Unexpected hub bundle")
    for name,content in contents.items():
        atomic(target/name,content.encode())
    # Syntax validation without executing app code as root.
    for name in contents:
        if name.endswith(".py"):compile(contents[name],name,"exec")
    DROP.parent.mkdir(mode=0o755,exist_ok=True)
    old=DROP.read_bytes() if DROP.exists() else None
    # Never restart an active hub automatically: pending agent turns and preview tasks
    # would be interrupted. Fixed diagnostic summary only, no access to user code.
    if old and subprocess.run(["systemctl","is-active","--quiet","dev-files"],timeout=5).returncode==0:
        activity=Path("/srv/dev/home/.local/share/clouddev2/hub/activity.json")
        try:
            fd=os.open(activity,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            import stat,pwd
            with os.fdopen(fd,"rb") as f:
                info=os.fstat(f.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid!=pwd.getpwnam("dev").pw_uid or info.st_size>4096:raise ValueError("Invalid activity file")
                data=json.loads(f.read(4096))
            if (time.time()-data["at"]>60 or data["agents"] or data["previews"] or data["git_busy"]):
                raise ValueError("Hub is busy or activity is unknown")
        except (OSError,KeyError,TypeError):raise ValueError("Hub activity is unknown")
    flags=effective(read_policy())
    enabled=flags["files"] or flags["hub"]
    try:
        atomic(DROP,("[Service]\nExecStart=\nExecStart=/usr/bin/python3 -I "+str(target)+"/server.py\n"
            "Environment=HOME=/srv/dev/home\nEnvironment=AWS_EC2_METADATA_DISABLED=true\n"
            "Environment=PATH=/srv/dev/home/.local/bin:/srv/dev/home/.opencode/bin:/usr/local/bin:/usr/bin:/bin\n"
            "Environment=DOCKER_HOST=unix:///run/user/2000/docker.sock\n"
            "ReadWritePaths=/srv/dev/home\nWorkingDirectory=/srv/dev/home/workspace\n").encode())
        command("systemctl","daemon-reload")
        if not enabled:
            command("systemctl","disable","--now","dev-files")
            feature_routes(read_policy())
            print("hub "+version)
            return
        command("systemctl","restart","dev-files")
        ready=False
        for _ in range(30):
            try:
                urllib.request.urlopen("http://127.0.0.1:8090/hub/health",timeout=1)
            except urllib.error.HTTPError as e:
                if e.code==401:
                    # Distinguish upgraded hub from original files via preview listener.
                    import socket
                    try:
                        if flags["previews"]:
                            with socket.create_connection(("127.0.0.1",8095),timeout=1):pass
                        ready=True;break
                    except OSError:pass
            except OSError:pass
            time.sleep(1)
        if not ready:raise ValueError("Hub did not become ready")
        feature_routes(read_policy())
    except Exception:
        if old is None:DROP.unlink(missing_ok=True)
        else:atomic(DROP,old)
        command("systemctl","daemon-reload")
        if enabled:command("systemctl","restart","dev-files")
        raise
    print("hub "+version)

if __name__=="__main__":
    try:install()
    except Exception:
        print("Hub setup deferred or failed; existing Files service retained")
        raise SystemExit(1)
