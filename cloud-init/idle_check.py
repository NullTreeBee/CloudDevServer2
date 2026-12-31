"""Root-side conservative activity signal. No prompts, paths or account data leave EC2."""
import base64
import json
import os
import pwd
import stat
import subprocess
import time
from pathlib import Path
import urllib.request

ACTIVITY="/srv/dev/home/.local/share/clouddev2/hub/activity.json"


def checked_json(path,max_size=4096,owner=None):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        st=os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size>max_size or (owner is not None and st.st_uid!=owner):raise ValueError("Invalid status")
        return json.loads(f.read(max_size+1))


def activity():
    out={"known":False,"idle":False,"completed":0,"agents":0,"previews":0}
    try:
        if not effective(read_policy())["docker"]:return out
        uid=pwd.getpwnam("dev").pw_uid
        data=checked_json(ACTIVITY,owner=uid)
        now=int(time.time())
        for k in ("at","last_activity","hold_until","agents","previews","completed"):
            if type(data.get(k)) is not int or not 0<=data[k]<=10**12:raise ValueError("Invalid activity")
        if type(data.get("git_busy")) is not bool or not 0<=now-data["at"]<=60 or not 0<=now-data["last_activity"]:return out
        out.update(known=True,completed=data["completed"],agents=min(40,data["agents"]),previews=min(4,data["previews"]))
        if data["agents"] or data["previews"] or data["git_busy"] or data["hold_until"]>now or now-data["last_activity"]<300:return out
        # Any SSH login, tmux session, additional dev process or connected editor/
        # OpenCode client blocks automatic stop. Unknown state also blocks it.
        if subprocess.check_output(["who"],timeout=5).strip():return out
        if os.getloadavg()[0]>0.20:return out
        ports={22,4096,8080,8090,8092,8093,8094,8095}
        for path in ("/proc/net/tcp","/proc/net/tcp6"):
            for line in Path(path).read_text().splitlines()[1:]:
                parts=line.split()
                if parts[3]=="01" and int(parts[1].split(":")[1],16) in ports:return out
        # Rootless Docker is present on every installation. Verify that no
        # containers are running, and permit only its baseline daemon processes.
        docker=subprocess.check_output(["runuser","-u","dev","--","env",
            "HOME=/srv/dev/home","DOCKER_HOST=unix:///run/user/"+str(uid)+"/docker.sock",
            "/usr/bin/docker","ps","-q"],stderr=subprocess.DEVNULL,timeout=5)
        if docker.strip():return out
        for proc in Path("/proc").iterdir():
            if not proc.name.isdigit():continue
            try:
                if proc.stat().st_uid!=uid:continue
                group=(proc/"cgroup").read_text()
                exe=Path(os.readlink(proc/"exe")).name
                cmd=(proc/"cmdline").read_bytes().split(b"\0")
                if not cmd or not cmd[0]:return out
                joined=b" ".join(cmd)
                baseline=(
                    ("/system.slice/dev-files.service" in group and (b"/opt/clouddev2/hub-" in joined or (exe=="codex" and b"app-server" in cmd))) or
                    ("/system.slice/dev-opencode.service" in group and b"opencode" in cmd[0] and b"serve" in cmd) or
                    ("/system.slice/dev-code-server.service" in group and (b"code-server-current" in joined or (exe=="node" and b"/out/node/entry.js" in joined))) or
                    (f"/user@{uid}.service/" in group and exe in {"systemd","systemd-user","dbus-daemon","dbus-broker","dbus-broker-launch"}) or
                    (f"/user@{uid}.service/" in group and "/docker.service" in group and exe in {"dockerd","containerd","rootlesskit","rootlesskit-docker-proxy","slirp4netns","fuse-overlayfs","vpnkit","bash","sh"})
                )
                if not baseline:return out
            except FileNotFoundError:continue
        # Disabled OpenCode needs no session probe, but only if the managed
        # service is confirmed inactive and the process/connection checks passed.
        if not effective(read_policy())["opencode"]:
            if subprocess.run(["systemctl","is-active","--quiet","dev-opencode"],timeout=5).returncode==3:
                out["idle"]=True
            return out
        # OpenCode V2: list all sessions and verify each server-side agent is
        # idle via the documented wait operation. Limit to a complete bounded
        # inventory; a timeout, pagination, unsupported API or unknown state
        # cannot provide proof of inactivity. No session details are exported.
        env=Path("/srv/dev/home/.config/dev-platform/web.env")
        fd=os.open(env,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as f:
            info=os.fstat(f.fileno())
            if info.st_uid!=uid or not stat.S_ISREG(info.st_mode) or info.st_size>8192:return out
            values=dict(line.split("=",1) for line in f.read(8192).decode().splitlines() if "=" in line)
        password=values.get("OPENCODE_SERVER_PASSWORD")
        if not password:return out
        token=base64.b64encode(("opencode:"+password).encode()).decode()
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self,*args,**kwargs):return None
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
        headers={"Authorization":"Basic "+token}
        base="http://127.0.0.1:4096"
        request=urllib.request.Request(base+"/api/session?limit=100",headers=headers)
        with opener.open(request,timeout=2) as response:
            if response.status!=200:return out
            sessions=json.loads(response.read(524289))
        if not isinstance(sessions,dict) or not isinstance(sessions.get("data"),list) or not isinstance(sessions.get("cursor"),dict) or sessions["cursor"].get("next") or len(sessions["data"])>100:return out
        from urllib.parse import quote
        deadline=time.monotonic()+10
        for row in sessions["data"]:
            if time.monotonic()>deadline or not isinstance(row,dict) or not isinstance(row.get("id"),str) or len(row["id"])>180:return out
            url=base+"/api/experimental/session/"+quote(row["id"],safe="")+"/wait"
            with opener.open(urllib.request.Request(url,headers=headers,data=b"",method="POST"),timeout=2) as response:
                if response.status!=204:return out
        out["idle"]=True
    except (OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError):pass
    return out
