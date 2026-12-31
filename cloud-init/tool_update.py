"""Fixed root SSM task. The release verifier is prepended by the installer."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request

BASE=Path("/opt/clouddev2")
HOME="/srv/dev/home"
TOOLS={"opencode":("https://github.com/anomalyco/opencode/releases/download/v{v}/opencode-linux-x64.tar.gz","opencode",4096),
       "code-server":("https://github.com/coder/code-server/releases/download/v{v}/code-server-{v}-linux-amd64.tar.gz","code-server-{v}-linux-amd64/bin/code-server",8080)}

def run_dev(*args,timeout=180):
    return subprocess.run(["runuser","-u","dev","--","env","HOME="+HOME,
                           "AWS_EC2_METADATA_DISABLED=true",*map(str,args)],
                          check=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout)

def unpack(archive,destination):
    # Called only as the unprivileged developer account.
    with tarfile.open(archive,"r:gz") as source:
        entries=source.getmembers()
        if len(entries)>100000 or sum(max(0,m.size) for m in entries)>1600000000:
            raise ValueError("Archive exceeds extraction limits")
        source.extractall(destination,members=entries,filter="data")

def healthy(unit,port):
    for _ in range(20):
        time.sleep(2)
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/",timeout=2) as response:
                ok=response.status<500
        except urllib.error.HTTPError as exc:
            ok=exc.code in (401,403)
        except OSError:
            ok=False
        if ok and subprocess.run(["systemctl","is-active","--quiet",unit]).returncode==0:
            return True
    return False

def switch(link,target):
    pending=link.with_suffix(".next")
    pending.unlink(missing_ok=True)
    pending.symlink_to(target)
    os.replace(pending,link)

def update(bucket,region,release_key,digest):
    if os.geteuid()!=0 or not re.fullmatch(r"[0-9a-f]{64}",digest):
        raise ValueError("Invalid update identity")
    import boto3
    with (BASE/"update.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        package=ReleaseStore(boto3.client("s3",region_name=region),bucket,kms_modulus(boto3.client("kms",region_name=region),release_key)).load(digest)
        if package["schema"]!=3:
            raise ValueError("Not a workspace tool release")
        tool,version=package["component"],package["tool_version"]
        if not effective(read_policy())[{"code-server":"vscode","opencode":"opencode","codex":"codex"}[tool]]:
            raise ValueError("Tool disabled in feature policy")
        if tool=="codex":
            # The complete package and its versioned selection live in dev's
            # persistent home. The signed digest is checked by the dev installer.
            if not os.path.ismount("/srv/dev"):raise ValueError("Workspace not mounted")
            result=run_dev("python3","-I","-c",CODEX_SOURCE,version,package["sha256"],timeout=530)
            if result.stdout.decode().strip()!="codex "+version:raise ValueError("Codex update not verified")
            print("codex "+version)
            return
        url,relative,port=TOOLS[tool]
        link=BASE/(tool+"-current")
        unit="dev-"+tool+".service"
        if not link.is_symlink():
            raise ValueError("Managed tool link missing")
        previous=os.readlink(link)
        target=BASE/"versions"/(tool+"-"+digest)/relative.format(v=version)
        if previous==str(target) or previous.startswith(str(BASE/"versions"/(tool+"-"+digest))+"-"):
            if healthy(unit,port):
                print(tool+" "+version)
                return
            raise ValueError("Active candidate is unhealthy; use signed prior version")
        # Root only writes trusted paths under BASE. Archive extraction and
        # all candidate execution are done as dev, never as root.
        directory=target.parents[len(Path(relative.format(v=version)).parts)-1]
        if directory.exists() or directory.is_symlink():
            # A partial extraction is not adopted; a fresh attempt uses a new dir.
            # A retry can safely re-download into a unique candidate directory.
            directory=Path(tempfile.mkdtemp(prefix=tool+"-"+digest+"-",dir=BASE/"versions"))
        else:
            directory.mkdir(mode=0o700)
        os.chown(directory,2000,2000)
        target=directory/relative.format(v=version)
        with tempfile.TemporaryDirectory(prefix="clouddev2-tool-",dir="/var/tmp") as temp:
            os.chmod(temp,0o755)
            archive=Path(temp)/"release.tar.gz"
            subprocess.run(["curl","--fail","--silent","--show-error","--location","--proto","=https",
                "--proto-redir","=https","--max-time","180","--max-filesize","350000000","-o",str(archive),url.format(v=version)],
                check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=190)
            with archive.open("rb") as stream:
                if hashlib.file_digest(stream,"sha256").hexdigest()!=package["sha256"]:
                    raise ValueError("Tool artifact checksum mismatch")
            os.chmod(archive,0o644)
            run_dev("python3","-I","-c",
                "import tarfile,sys; t=tarfile.open(sys.argv[1],'r:gz'); m=t.getmembers(); "
                "assert len(m)<=100000 and sum(max(0,x.size) for x in m)<=1600000000; "
                "t.extractall(sys.argv[2],members=m,filter='data')",archive,directory)
        output=run_dev("env","NO_COLOR=1","TERM=dumb",target,"--version").stdout.decode(errors="replace")
        output=re.sub(r"\x1b\[[0-9;]*m","",output).strip()
        if not re.search(r"(?<![0-9.])"+re.escape(version)+r"(?![0-9.])",output):
            raise ValueError("Tool version verification failed")
        switch(link,str(target))
        try:
            subprocess.run(["systemctl","restart",unit],check=True,timeout=60)
            if not healthy(unit,port):
                raise ValueError("Candidate did not become healthy")
        except Exception:
            switch(link,previous)
            subprocess.run(["systemctl","restart",unit],check=True,timeout=60)
            raise
        print(tool+" "+version)

if __name__=="__main__":
    try:
        update(*sys.argv[1:])
    except Exception:
        print("Tool update failed; check signed artifact, service health and disk space",file=sys.stderr)
        sys.exit(1)
