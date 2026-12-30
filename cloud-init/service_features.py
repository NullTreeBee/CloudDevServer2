"""Reconcile optional services after an approved change and controller start.

Only a fixed set of booleans is accepted. Keep SSH, Files, OpenCode, SSM,
Tailscale and runtime protections untouched. No user files are removed.
"""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys

KEYS = {"enable_vscode", "enable_docker", "enable_development_hub", "agent_concurrency"}
LIMIT = Path("/etc/systemd/system/dev-files.service.d/60-features.conf")
DROP = Path("/etc/systemd/system/dev-files.service.d/50-hub.conf")
DOCKER = ["runuser", "-u", "dev", "--", "env", "HOME=/srv/dev/home",
          "XDG_RUNTIME_DIR=/run/user/2000", "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/2000/bus",
          "systemctl", "--user"]


def decode(value):
    settings = json.loads(base64.b64decode(value, validate=True))
    if not isinstance(settings, dict) or set(settings) != KEYS or any(type(settings[k]) is not bool for k in KEYS-{"agent_concurrency"}) or type(settings["agent_concurrency"]) is not int or not 1<=settings["agent_concurrency"]<=8:
        raise ValueError("Invalid service settings")
    return settings


def command(*args):
    subprocess.run(args, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45)


def status(*args):
    return subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10).returncode == 0


def set_service(prefix, unit, enabled):
    # systemctl enable/disable is persistent across stops. Verify active status
    # before the worker reports the feature applied.
    command(*prefix, "enable" if enabled else "disable", "--now", unit)
    if status(*prefix, "is-active", "--quiet", unit) != enabled:
        raise RuntimeError("Service state did not reconcile")


def hub_idle():
    import stat, time, pwd
    path = Path("/srv/dev/home/.local/share/clouddev2/hub/activity.json")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != pwd.getpwnam("dev").pw_uid or info.st_size > 4096:
            raise ValueError("Hub activity unknown")
        data = json.loads(stream.read(4096))
    if not 0 <= time.time() - data["at"] <= 60 or data["agents"] or data["previews"] or data["git_busy"]:
        raise ValueError("Hub is busy or activity unknown")


def apply(settings):
    if os.geteuid() != 0:
        raise PermissionError("Root service reconciliation required")
    command("mountpoint", "-q", "/srv/dev")
    command("id", "dev")
    # The hub is an optional drop-in for the lightweight Files service.
    # Keep the original bundle and all user projects/history.
    disable_hub = not settings["enable_development_hub"] and DROP.exists()
    limit_text = "[Service]\nEnvironment=CLOUDDEV2_AGENT_LIMIT="+str(settings["agent_concurrency"])+"\n"
    old_limit = LIMIT.read_text() if LIMIT.exists() else "[Service]\nEnvironment=CLOUDDEV2_AGENT_LIMIT=1\n"
    limit_changed = old_limit != limit_text
    if (disable_hub or limit_changed) and DROP.exists() and status("systemctl","is-active","--quiet","dev-files.service"):
        hub_idle()
    if disable_hub:
        DROP.rename(DROP.with_suffix(".disabled"))
    if limit_changed:
        import tempfile
        LIMIT.parent.mkdir(mode=0o755,exist_ok=True)
        fd,name=tempfile.mkstemp(dir=LIMIT.parent)
        try:
            with os.fdopen(fd,"w") as stream:
                os.fchmod(stream.fileno(),0o644)
                stream.write(limit_text)
            os.replace(name,LIMIT)
        finally:
            if os.path.exists(name):os.unlink(name)
    if disable_hub or limit_changed:
        command("systemctl", "daemon-reload")
        command("systemctl", "restart", "dev-files.service")
    if not status("systemctl", "is-active", "--quiet", "dev-files.service"):
        raise RuntimeError("Files service unavailable")
    # These changes do not uninstall software or delete container data.
    set_service(["systemctl"], "dev-code-server.service", settings["enable_vscode"])
    set_service(DOCKER, "docker.service", settings["enable_docker"])
    print("ready")


if __name__ == "__main__":
    try:
        apply(decode(sys.argv[1]))
    except Exception:
        print("Optional service reconciliation incomplete; inspect service health before retrying")
        raise SystemExit(1)
