"""Authenticated workspace hub. Only fixed, typed operations are exposed."""
import hmac
import json
import os
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import files
from gitops import Projects
from agents import AgentManager,save_json
from previews import Previews,serve
from github_login import GitHubLogin
try:
    from features import effective, read_policy, hub_allowed
except ModuleNotFoundError:
    from clouddev.features import effective, read_policy, hub_allowed

HOME=Path(os.environ.get("HOME","/srv/dev/home"))
PROJECTS=Projects(files.ROOT)
STATE=HOME/".local/share/clouddev2/hub"
FLAGS=effective(read_policy())
AGENTS=AgentManager(PROJECTS,STATE,max_active=FLAGS["max_parallel_agents"])
PREVIEWS=Previews(PROJECTS)
GITHUB=GitHubLogin(PROJECTS.root)
LOCK=threading.RLock()
POOL=ThreadPoolExecutor(max_workers=4)
JOBS={}
AGENT_RESERVATIONS=set()
LAST_ACTIVITY=int(time.time())
HOLD_UNTIL=0
JOB_PATH=STATE/"git-jobs.json"
try:
    JOBS=json.loads(JOB_PATH.read_text())
    for job in JOBS.values():
        if job["status"] in {"queued","running"}:job["status"]="interrupted"
except FileNotFoundError:pass


def touch():
    global LAST_ACTIVITY
    LAST_ACTIVITY=int(time.time())


def job_busy():
    with LOCK:return any(j["status"] in {"queued","running"} for j in JOBS.values())


def background(project,action,fn):
    with LOCK:
        if len([j for j in JOBS.values() if j["status"] in {"queued","running"}])>=4:raise ValueError("Too many pending operations")
        if any(j["project"]==project and j["status"] in {"queued","running"} for j in JOBS.values()):raise ValueError("Operation already running")
        if project in AGENT_RESERVATIONS or project in AGENTS.busy_paths():raise ValueError("An agent is active in this project")
        if any(r["project"]==project for r in PREVIEWS.snapshot()) and action in {"remove-worktree","switch","branch","pull"}:raise ValueError("Stop the project's preview first")
        while len(JOBS)>=40:del JOBS[next(k for k,v in JOBS.items() if v["status"] not in {"queued","running"})]
        key=uuid.uuid4().hex
        JOBS[key]={"id":key,"project":project,"action":action,"status":"queued","output":""}
        save_json(JOB_PATH,JOBS)
    def execute():
        with LOCK:JOBS[key]["status"]="running";save_json(JOB_PATH,JOBS)
        try:
            result=fn()
            status,output="completed",str(result or "Done")[:12000]
        except Exception as e:status,output="failed",str(e)[:3000]
        with LOCK:JOBS[key].update(status=status,output=output);save_json(JOB_PATH,JOBS)
        touch()
    POOL.submit(execute)
    return {"job":key}


def heartbeat():
    while True:
        try:
            save_json(STATE/"activity.json",{"at":int(time.time()),"last_activity":LAST_ACTIVITY,
                "hold_until":HOLD_UNTIL,"agents":len(AGENTS.busy_paths()),"previews":len(PREVIEWS.snapshot()),
                "git_busy":job_busy() or bool(AGENT_RESERVATIONS) or GITHUB.snapshot()["status"] in {"starting","waiting"},"completed":AGENTS.completed})
        except OSError:pass
        time.sleep(20)


class Handler(files.Handler):
    def json(self,code,data):return self.send(code,json.dumps(data,ensure_ascii=True),"application/json; charset=utf-8")
    def do_GET(self):
        route,path=self.target()
        if not route.startswith("/hub"):
            if not FLAGS["files"]:
                if self.authorized():return self.json(403,{"error":"Files is disabled in Settings"})
                return
            if route=="/app.js" and not FLAGS["vscode"]:
                if not self.authorized():return
                return self.send(200,files.SCRIPT.replace("editor.hidden=false","editor.hidden=true"),"text/javascript")
            return super().do_GET()
        if not self.authorized():return
        if route=="/hub/health":return self.json(200,{"ready":True})
        if not FLAGS["hub"]:return self.json(403,{"error":"Development Hub is disabled in Settings"})
        try:
            if route in {"/hub","/hub/"}:
                touch()
                return self.send(200,(HERE/"index.html").read_text().replace("__ACTION_TOKEN__",files.TOKEN),"text/html; charset=utf-8")
            if route in {"/hub/app.js","/hub/style.css"}:
                name=route.rsplit("/",1)[1];return self.send(200,(HERE/name).read_text(),"text/javascript" if name.endswith(".js") else "text/css")
            if route in {"/hub/projects","/hub/project"}:
                if not FLAGS["projects"]:return self.json(403,{"error":"Projects is disabled in Settings"})
                touch()
                return self.json(200,PROJECTS.list() if route=="/hub/projects" else PROJECTS.status(path))
            if route=="/hub/status":
                with LOCK:jobs=list(JOBS.values()) if FLAGS["projects"] else []
                agents=AGENTS.snapshot(path) if FLAGS["codex"] and FLAGS["projects"] else {"agents":[],"approvals":[],"completed":0}
                return self.json(200,agents|{"features":FLAGS,"jobs":jobs,"previews":PREVIEWS.snapshot() if FLAGS["previews"] else [],"hold_until":HOLD_UNTIL,"github":GITHUB.snapshot() if FLAGS["github_login"] else {}})
            return self.send(404,"Not found")
        except (ValueError,OSError) as e:return self.json(400,{"error":str(e)[:3000]})
    def do_POST(self):
        route,_=self.target()
        if route!="/hub/action":
            if route.startswith("/hub") or not FLAGS["files"]:
                if self.authorized():return self.json(403,{"error":"Operation disabled or unavailable"})
                return
            return super().do_POST()
        if not self.authorized():return
        if not FLAGS["hub"]:return self.json(403,{"error":"Development Hub is disabled in Settings"})
        if not hmac.compare_digest(self.headers_get("X-CloudDev-File-Action"),files.TOKEN):
            return self.json(403,{"error":"Reload the hub and try again"})
        try:
            if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length",[]))!=1:raise ValueError("Invalid request")
            length=int(self.headers["Content-Length"])
            if not 0<length<=65536:raise ValueError("Invalid request size")
            d=json.loads(self.rfile.read(length))
            if not isinstance(d,dict):raise ValueError("Invalid request")
            action=d.get("action");project=d.get("project")
            if not isinstance(action,str) or not hub_allowed(FLAGS,action):
                return self.json(403,{"error":"Feature disabled in Settings"})
            touch()
            return self.json(200,self.perform(action,project,d))
        except (ValueError,OSError,KeyError,TypeError) as e:return self.json(400,{"error":str(e)[:3000]})
        except Exception:return self.json(500,{"error":"Operation failed; check workspace status"})
    def mutation(self,method):
        if not FLAGS["files"]:
            if self.authorized():return self.json(403,{"error":"Files is disabled in Settings"})
            return
        return super().mutation(method)
    def perform(self,action,p,d):
        global HOLD_UNTIL
        if action=="clone":return background("clone:"+str(d.get("name")),"clone",lambda:PROJECTS.clone(d.get("url"),d.get("name")))
        if action in {"worktree","remove-worktree","fetch","pull","push","branch","switch","stage","unstage","commit"}:
            PROJECTS.path(p)
            if action=="worktree":return background(p,action,lambda:PROJECTS.create_worktree(p,d.get("branch")))
            if action=="remove-worktree":return background(p,action,lambda:PROJECTS.remove_worktree(p))
            return background(p,action,lambda:PROJECTS.action(p,action,d))
        if action=="github-status":return GITHUB.status()
        if action=="github-login":GITHUB.start();return {}
        if action=="github-cancel":GITHUB.cancel();return {}
        if action=="account":return AGENTS.account()
        if action=="login":return AGENTS.device_login()
        if action=="models":return AGENTS.models()
        if action=="agent-create":return {"id":AGENTS.create(p,d.get("model"))}
        if action=="saved-agents":return AGENTS.saved()
        if action=="import-agent":return {"id":AGENTS.import_saved(d.get("id"))}
        if action in {"prompt","review-agent"}:
            tid=d.get("id")
            with LOCK:
                row=AGENTS.rows.get(tid)
                if not row:raise ValueError("Unknown conversation")
                path=row["project"]
                if path in AGENT_RESERVATIONS or any(j["project"]==path and j["status"] in {"queued","running"} for j in JOBS.values()):raise ValueError("Wait for the current operation")
                AGENT_RESERVATIONS.add(path)
            try:AGENTS.prompt(tid,d.get("text"),review=action=="review-agent");return {}
            finally:
                with LOCK:AGENT_RESERVATIONS.discard(path)
        if action=="interrupt":AGENTS.interrupt(d.get("id"));return {}
        if action=="approval":AGENTS.answer(d.get("id"),d.get("decision"),d.get("answers"));return {}
        if action in {"read","archive"}:AGENTS.mark(d.get("id"),action=="archive");return {}
        if action=="preview-start":PREVIEWS.start(d.get("slot"),d.get("port"),p,d.get("preset"));return {}
        if action=="preview-stop":PREVIEWS.stop(d.get("slot"));return {}
        if action=="keep-awake":
            minutes=d.get("minutes")
            if type(minutes) is not int or not 0<=minutes<=240:raise ValueError("Invalid keep-awake duration")
            HOLD_UNTIL=int(time.time())+minutes*60;return {}
        raise ValueError("Unknown operation")


if __name__=="__main__":
    STATE.mkdir(mode=0o700,parents=True,exist_ok=True)
    if FLAGS["previews"]:serve(PREVIEWS)
    threading.Thread(target=heartbeat,daemon=True).start()
    files.ThreadingHTTPServer(("127.0.0.1",8090),Handler).serve_forever()
