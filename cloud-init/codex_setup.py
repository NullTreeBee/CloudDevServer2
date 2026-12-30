"""Install an exact, checksum-verified Codex package as dev, never root.
Use the upstream standalone layout so helper binaries and experimental
remote-control commands can discover the managed installation.
"""
import fcntl
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile

VERSION="0.180.0"
SHA256="2cb8bcc392ab7d5a18e767bbd7350fbd88d499ada25d6ba7af33dc10b70cb2"
TARGET="x86_64-unknown-linux-musl"
URL="https://github.com/openai/codex/releases/download/rust-v{version}/codex-package-"+TARGET+".tar.gz"
MAX_ARCHIVE=350_000_000
MAX_UNPACKED=1_600_000_000
REQUIRED=("bin/codex","bin/codex-code-mode-host","codex-path/rg","codex-resources/bwrap")

def switch(link,target):
    tmp=link.with_name("."+link.name+"-"+str(os.getpid()))
    tmp.unlink(missing_ok=True)
    try:
        tmp.symlink_to(target)
        os.replace(tmp,link)
    finally:tmp.unlink(missing_ok=True)

def verify_archive(path,digest):
    if not re.fullmatch(r"[0-9a-f]{64}",digest) or path.stat().st_size>MAX_ARCHIVE:
        raise ValueError("Invalid Codex archive")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream,"sha256").hexdigest()!=digest:
            raise ValueError("Codex archive checksum mismatch")

def unpack(path,destination):
    with tarfile.open(path,"r:gz") as source:
        entries=source.getmembers()
        if len(entries)>100000 or sum(max(0,m.size) for m in entries)>MAX_UNPACKED:
            raise ValueError("Codex archive exceeds extraction limits")
        source.extractall(destination,members=entries,filter="data")

def validate_package(directory,version):
    if not (directory/"codex-package.json").is_file():raise ValueError("Missing Codex manifest")
    for resource in REQUIRED:
        path=directory/resource
        if not path.is_file() or not path.resolve().is_relative_to(directory.resolve()):raise ValueError("Missing package resource")
        path.chmod(0o755)
    if (directory/"bin/codex-exec-server").is_file():
        (directory/"bin/codex-exec-server").chmod(0o755)
    # This compatibility link is expected by the upstream standalone manager.
    link=directory/"codex"
    if link.is_symlink():link.unlink()
    if link.exists():raise ValueError("Unexpected Codex package entry")
    link.symlink_to("bin/codex")
    check_version(directory/"bin/codex",version)

def check_version(binary,version):
    output=subprocess.check_output([str(binary),"--version"],text=True,stderr=subprocess.DEVNULL,timeout=30).strip()
    if output not in {"codex "+version,"codex-cli "+version,version}:raise ValueError("Codex version mismatch")

def install(version=VERSION,digest=SHA256,home=None,preserve_existing=False):
    if os.geteuid()==0 or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+",version) or not re.fullmatch(r"[0-9a-f]{64}",digest):
        raise ValueError("Invalid unprivileged Codex install")
    if os.uname().machine!="x86_64":raise ValueError("Codex package requires x64")
    home=Path(home or os.environ["HOME"])
    os.umask(0o077)
    standalone=home/".codex/packages/standalone"
    releases=standalone/"releases"
    releases.mkdir(parents=True,exist_ok=True,mode=0o700)
    bindir=home/".local/bin";bindir.mkdir(parents=True,exist_ok=True)
    current=standalone/"current";visible=bindir/"codex"
    release=releases/(version+"-"+TARGET)
    with (standalone/"clouddev-install.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        # Never replace an unrelated existing executable or delete user data.
        if visible.is_symlink() and visible.resolve()!= (current/"bin/codex").resolve():
            raise ValueError("Another Codex executable exists")
        if visible.exists() and not visible.is_symlink():raise ValueError("Another Codex executable exists")
        if current.exists() and not current.is_symlink():raise ValueError("Unexpected Codex selection")
        if preserve_existing and current.is_symlink():
            selected=current.resolve()
            match=re.fullmatch(r"([0-9]+\.[0-9]+\.[0-9]+)-"+TARGET,selected.name)
            if match and selected.parent==releases.resolve() and (selected/".clouddev-sha256").is_file():
                check_version(selected/"bin/codex",match[1])
                switch(visible,str(current/"bin/codex"))
                print("codex "+match[1]);return
        if release.exists() and not release.is_symlink():
            # A retained package is reusable only if originally installed from this digest.
            if (release/".clouddev-sha256").is_file() and (release/".clouddev-sha256").read_text()==digest:
                check_version(release/"bin/codex",version)
            else:raise ValueError("Existing package differs; preserve it for manual review")
        else:
            if release.is_symlink():raise ValueError("Unexpected release link")
            with tempfile.TemporaryDirectory(prefix=".clouddev-",dir=releases) as temp:
                archive=Path(temp)/"release.tar.gz";candidate=Path(temp)/"package";candidate.mkdir()
                subprocess.run(["curl","--fail","--silent","--show-error","--location","--proto","=https","--proto-redir","=https","--connect-timeout","15","--max-time","300","--max-filesize",str(MAX_ARCHIVE),"-o",str(archive),URL.format(version=version)],check=True,timeout=310,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                verify_archive(archive,digest)
                unpack(archive,candidate);validate_package(candidate,version)
                (candidate/".clouddev-sha256").write_text(digest)
                os.rename(candidate,release)
        # Selection is changed only after every check passes. Keep earlier packages.
        old=os.readlink(current) if current.is_symlink() else None
        old_visible=os.readlink(visible) if visible.is_symlink() else None
        try:
            switch(current,str(release))
            switch(visible,str(current/"bin/codex"))
            check_version(visible,version)
        except Exception:
            if old:switch(current,old)
            else:current.unlink(missing_ok=True)
            if old_visible:switch(visible,old_visible)
            else:visible.unlink(missing_ok=True)
            raise
        (standalone/"auto-update-version").unlink(missing_ok=True)
    print("codex "+version)

if __name__=="__main__":
    try:
        if len(sys.argv)==1:install(preserve_existing=True)
        else:install(*sys.argv[1:])
    except Exception:
        print("Codex setup failed; previous selection retained where possible",file=sys.stderr)
        sys.exit(1)
