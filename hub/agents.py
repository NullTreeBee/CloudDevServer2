"""Private Codex app-server client. No exposed RPC endpoint or arbitrary method forwarding."""
import json
import os
import subprocess
import threading
import time
import uuid
from pathlib import Path

ACTIVE={"starting","inProgress","running"}
MAX_THREADS=40
MAX_ACTIVE=8
MAX_TEXT=120_000
class RpcRejected(ValueError):pass

APPROVALS={"item/commandExecution/requestApproval","item/fileChange/requestApproval",
           "item/permissions/requestApproval","item/tool/requestUserInput","mcpServer/elicitation/request"}


def save_json(path, data):
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    temp=path.with_name(path.name+"."+uuid.uuid4().hex+".tmp")
    fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    try:
        with os.fdopen(fd,"w") as f:json.dump(data,f,ensure_ascii=True)
        os.replace(temp,path)
    finally:
        temp.unlink(missing_ok=True)


class AgentManager:
    def __init__(self, projects, state_dir, argv=None, max_active=MAX_ACTIVE):
        if type(max_active) is not int or not 1<=max_active<=MAX_ACTIVE:raise ValueError("Invalid agent limit")
        self.max_active=max_active
        self.projects=projects
        self.path=Path(state_dir)/"agents.json"
        self.argv=argv or ["/srv/dev/home/.local/bin/codex","app-server","--listen","stdio://"]
        self.lock=threading.RLock()
        self.start_lock=threading.Lock()
        self.write_lock=threading.Lock()
        self.proc=None
        self.pending={}
        self.approvals={}
        self.loaded=set()
        self.login=None
        self.completed=0
        self.last_persist=0.0
        self.rows={}
        try:
            data=json.loads(self.path.read_text())
            self.rows=data["threads"];self.completed=int(data.get("completed",0))
            for row in self.rows.values():
                if row["status"] in ACTIVE:row["status"]="interrupted";row["unread"]=True
        except FileNotFoundError:pass

    def persist(self,force=True):
        if not force and time.monotonic()-self.last_persist<.5:return
        self.last_persist=time.monotonic()
        save_json(self.path,{"threads":self.rows,"completed":self.completed})

    def start(self):
        with self.start_lock:
            if self.proc and self.proc.poll() is None:return
            with self.lock:
                self.approvals.clear()
                for row in self.rows.values():
                    if row["status"] in ACTIVE:row["status"]="interrupted";row["unread"]=True
                self.persist()
            try:
                # Strip workspace HTTP credentials; keep the user's ordinary Codex home.
                env={k:v for k,v in os.environ.items() if k not in {"OPENCODE_PASSWORD","OPENCODE_SERVER_PASSWORD","PASSWORD"}}
                self.proc=subprocess.Popen(self.argv,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,env=env,cwd=self.projects.root,start_new_session=True)
            except OSError:raise ValueError("Codex is not installed; retry from Workspace")
            self.loaded.clear();proc=self.proc
            threading.Thread(target=self.read,args=(proc,),daemon=True).start()
            try:
                self.rpc("initialize",{"clientInfo":{"name":"clouddev2","title":"CloudDevServer2","version":"2.0.0"}},ensure=False)
                self.send({"method":"initialized","params":{}})
            except Exception:
                proc.terminate();proc.wait(timeout=5);raise

    def send(self, message):
        with self.write_lock:
            proc=self.proc
            if not proc or proc.poll() is not None:raise ValueError("Codex app-server disconnected")
            try:proc.stdin.write((json.dumps(message)+"\n").encode());proc.stdin.flush()
            except OSError:raise ValueError("Codex app-server disconnected")

    def rpc(self, method, params, ensure=True):
        if ensure:self.start()
        key=uuid.uuid4().hex;event=threading.Event();box={}
        with self.lock:self.pending[key]=(event,box)
        try:
            self.send({"method":method,"id":key,"params":params})
            if not event.wait(60):raise ValueError("Codex request timed out; check the agent status before retrying")
            if "error" in box:
                err=box["error"];raise RpcRejected(str(err.get("message","Codex request failed"))[:1500] if isinstance(err,dict) else "Codex disconnected")
            return box.get("result",{})
        finally:
            with self.lock:self.pending.pop(key,None)

    def read(self,proc):
        try:
            while True:
                line=proc.stdout.readline(8*1024*1024+1)
                if not line:break
                if len(line)>8*1024*1024:break
                try:self.receive(json.loads(line))
                except (ValueError,TypeError,KeyError,OSError):continue
        finally:
            if proc.poll() is None:proc.terminate()
            try:proc.wait(timeout=5)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
            with self.write_lock:
                proc.stdin.close();proc.stdout.close()
            with self.lock:
                if self.proc is proc:
                    self.loaded.clear();self.approvals.clear()
                    for event,box in self.pending.values():box["error"]={};event.set()
                    for row in self.rows.values():
                        if row["status"] in ACTIVE:row["status"]="interrupted";row["unread"]=True
                    self.persist()

    def append(self,row,text):
        row["transcript"]=(row.get("transcript","")+text)[-MAX_TEXT:]
        row["updated"]=int(time.time())

    def receive(self,msg):
        if not isinstance(msg,dict):return
        method=msg.get("method")
        with self.lock:
            if not method:
                pair=self.pending.get(msg.get("id"))
                if pair:pair[1].update(msg);pair[0].set()
                return
            p=msg.get("params") or {}
            tid=p.get("threadId");row=self.rows.get(tid)
            if "id" in msg:
                if method in APPROVALS and row and row["status"] in ACTIVE and len(self.approvals)<40:
                    key=uuid.uuid4().hex
                    self.approvals[key]={"rpc_id":msg["id"],"method":method,"thread":tid,"params":p}
                else:
                    self.send({"id":msg["id"],"error":{"code":-32601,"message":"Unsupported or inactive request"}})
                return
            if method=="account/login/completed":
                self.login={"success":bool(p.get("success"))}
                return
            if method=="serverRequest/resolved":
                for k,a in list(self.approvals.items()):
                    if a["thread"]==tid and a["rpc_id"]==p.get("requestId"):self.approvals.pop(k)
            if not row:return
            if method=="turn/started":
                row["status"]="inProgress";row["turn"]=p.get("turn",{}).get("id")
            elif method=="turn/completed":
                turn=p.get("turn",{})
                if row["status"] not in ACTIVE:return
                row["status"]=turn.get("status","failed")
                if row["status"] not in {"completed","failed","interrupted"}:row["status"]="failed"
                row["turn"]=None;row["unread"]=True;self.completed+=1
                for k,a in list(self.approvals.items()):
                    if a["thread"]==tid:self.approvals.pop(k)
                self.append(row,"\n["+row["status"]+"]\n")
            elif method in {"item/agentMessage/delta","item/plan/delta","item/commandExecution/outputDelta"}:
                self.append(row,str(p.get("delta",""))[:20000])
            elif method=="item/completed":
                item=p.get("item",{})
                if item.get("type")=="agentMessage" and isinstance(item.get("text"),str):
                    text=item["text"]
                    if not row.get("transcript","").endswith(text):self.append(row,"\n"+text+"\n")
                elif item.get("type")=="exitedReviewMode":
                    self.append(row,"\n[Review] "+str(item.get("review",""))[:MAX_TEXT]+"\n")
                else:return
            elif method=="item/started":
                item=p.get("item",{})
                if item.get("type") in {"commandExecution","fileChange","mcpToolCall","webSearch"}:
                    self.append(row,"\n["+str(item.get("type"))+"] "+str(item.get("command",""))[:3000]+"\n")
            elif method=="error":
                self.append(row,"\n[error] "+str(p.get("error",{}).get("message",""))[:3000]+"\n")
            else:return
            self.persist(force=method not in {"item/agentMessage/delta","item/plan/delta","item/commandExecution/outputDelta"})

    def snapshot(self,tid=None):
        with self.lock:
            # Never send account tokens or raw RPC IDs.
            return {"agents":[{**{a:b for a,b in r.items() if a!="transcript" or k==tid},"id":k} for k,r in self.rows.items()],
                    "approvals":[{k:v for k,v in a.items() if k!="rpc_id"}|{"id":key} for key,a in self.approvals.items()],
                    "login":self.login,"completed":self.completed}

    def busy_paths(self):
        with self.lock:return {r["project"] for r in self.rows.values() if r["status"] in ACTIVE}

    def account(self):
        data=self.rpc("account/read",{"refreshToken":False})
        account=data.get("account")
        return {"signed_in":bool(account),"type":account.get("type") if isinstance(account,dict) else None,"requires_auth":data.get("requiresOpenaiAuth")}

    def device_login(self):
        result=self.rpc("account/login/start",{"type":"chatgptDeviceCode"})
        url=result.get("verificationUrl");code=result.get("userCode")
        if not isinstance(url,str) or not url.startswith("https://auth.openai.com/") or not isinstance(code,str) or len(code)>60:
            raise ValueError("Device sign-in unavailable; use codex login --device-auth over SSH")
        return {"url":url,"code":code}

    def models(self):
        results=self.rpc("model/list",{"limit":100,"includeHidden":False}).get("data",[])
        return [{"id":m.get("model") or m.get("id"),"name":m.get("displayName") or m.get("model"),
                 "default":bool(m.get("isDefault"))} for m in results if isinstance(m,dict) and isinstance(m.get("model") or m.get("id"),str)]

    def saved(self):
        result=self.rpc("thread/list",{"limit":50,"sortKey":"updated_at","sourceKinds":["cli","vscode","exec","appServer"]})
        rows=[]
        for row in result.get("data",[]):
            try:
                if row.get("id") in self.rows or row.get("ephemeral") or row.get("status",{}).get("type")=="active":continue
                path=self.projects.relative(Path(row["cwd"]))
                self.projects.path(path)
                rows.append({"id":row["id"],"project":path,"name":str(row.get("name") or row.get("preview") or "Conversation")[:200]})
            except (OSError,ValueError,TypeError,KeyError):continue
        return rows

    def import_saved(self,tid):
        if not isinstance(tid,str) or len(tid)>120:raise ValueError("Invalid conversation")
        match=next((r for r in self.saved() if r["id"]==tid),None)
        if not match:raise ValueError("Choose an inactive saved workspace conversation")
        result=self.rpc("thread/read",{"threadId":tid,"includeTurns":True})
        thread=result["thread"]
        if thread.get("status",{}).get("type")=="active":raise ValueError("Stop the other client first")
        if self.projects.relative(Path(thread["cwd"]))!=match["project"]:raise ValueError("Conversation workspace changed")
        pieces=[]
        for turn in thread.get("turns",[]):
            for item in turn.get("items",[]):
                if item.get("type")=="userMessage":
                    pieces.append("You: "+" ".join(str(x.get("text","")) for x in item.get("content",[]) if x.get("type")=="text"))
                elif item.get("type")=="agentMessage":pieces.append("Codex: "+str(item.get("text","")))
                elif item.get("type")=="exitedReviewMode":pieces.append("Review: "+str(item.get("review","")))
        with self.lock:
            if len(self.rows)>=MAX_THREADS:raise ValueError("Archive a finished conversation first")
            self.rows[tid]={"project":match["project"],"model":"saved","status":"idle","turn":None,
                "transcript":"\n\n".join(pieces)[-MAX_TEXT:],"updated":int(time.time()),"unread":False}
            self.persist()
        return tid

    def create(self,project,model=None):
        p=self.projects.path(project)
        with self.lock:
            if len(self.rows)>=MAX_THREADS:raise ValueError("Archive a finished conversation first")
        params={"cwd":str(p),"approvalPolicy":"on-request","sandbox":"workspace-write"}
        if model:
            if not isinstance(model,str) or len(model)>120:raise ValueError("Invalid model")
            params["model"]=model
        r=self.rpc("thread/start",params);tid=r["thread"]["id"]
        with self.lock:
            if tid in self.rows:raise ValueError("Codex returned an existing conversation ID")
            self.loaded.add(tid)
            self.rows[tid]={"project":project,"model":model or "default","status":"idle","turn":None,
                "transcript":"","updated":int(time.time()),"unread":False}
            self.persist()
        return tid

    def prompt(self,tid,text,review=False):
        if review:text="Review uncommitted changes"
        if not isinstance(text,str) or not text.strip() or len(text)>30000:raise ValueError("Enter a message (maximum 30,000 characters)")
        self.start()
        with self.lock:
            row=self.rows.get(tid)
            if not row:raise ValueError("Unknown conversation")
            active=row["status"] in ACTIVE
            turn=row.get("turn")
            if active and review:raise ValueError("Finish the current turn before reviewing")
            if active and not turn:raise ValueError("Wait for the turn to start")
            if not active:
                if len(self.busy_paths())>=self.max_active:raise ValueError(f"{self.max_active} active agent(s) is the configured workspace limit")
                if row["project"] in self.busy_paths():raise ValueError("Another agent is active in this project; create a worktree")
                row["status"]="starting";row["unread"]=False
            self.append(row,"\nYou: "+text+"\n\nCodex: ")
            self.persist()
        try:
            p=self.projects.path(row["project"])
            if tid not in self.loaded:
                self.rpc("thread/resume",{"threadId":tid,"cwd":str(p),"approvalPolicy":"on-request","sandbox":"workspace-write"})
                self.loaded.add(tid)
            params={"threadId":tid,"input":[{"type":"text","text":text,"text_elements":[]}]}
            if active:self.rpc("turn/steer",params|{"expectedTurnId":turn})
            else:
                result=self.rpc("review/start",{"threadId":tid,"delivery":"inline","target":{"type":"uncommittedChanges"}}) if review else self.rpc("turn/start",params)
                with self.lock:
                    if row["status"]=="starting":
                        row["status"]="inProgress";row["turn"]=result.get("turn",{}).get("id");self.persist()
        except Exception as exc:
            with self.lock:
                # RPC timeout is ambiguous: retain active state until server notifies or disconnects.
                if not active and row["status"]=="starting":
                    if isinstance(exc,RpcRejected):
                        row["status"]="failed";row["unread"]=True
                        self.append(row,"\n[Request rejected] "+str(exc)+"\n")
                    else:self.append(row,"\n[Request not confirmed; check status or restart hub.]\n")
                    self.persist()
            raise

    def interrupt(self,tid):
        with self.lock:
            row=self.rows.get(tid)
            if not row or not row.get("turn") or row["status"] not in ACTIVE:raise ValueError("No active turn")
            turn=row["turn"]
        self.rpc("turn/interrupt",{"threadId":tid,"turnId":turn})

    def answer(self,key,decision,answers=None):
        with self.lock:
            a=self.approvals.get(key)
            if not a:raise ValueError("Approval no longer pending")
            method=a["method"]
            if method in {"item/commandExecution/requestApproval","item/fileChange/requestApproval"}:
                if decision not in {"accept","decline","cancel"}:raise ValueError("Invalid decision")
                result={"decision":decision}
            elif method=="item/permissions/requestApproval":
                # Fine-grained permissions are never implicitly granted.
                result={"permissions":{},"scope":"turn"}
            elif method=="mcpServer/elicitation/request":
                result={"action":"decline","content":None}
            else:
                allowed={q.get("id") for q in a["params"].get("questions",[])}
                if decision=="cancel":answers={}
                if not isinstance(answers,dict) or not set(answers)<=allowed or any(not isinstance(v,str) or len(v)>4000 for v in answers.values()):raise ValueError("Invalid answers")
                result={"answers":{k:{"answers":[v]} for k,v in answers.items()}}
            self.send({"id":a["rpc_id"],"result":result});self.approvals.pop(key,None)

    def mark(self,tid,archive=False):
        with self.lock:
            row=self.rows.get(tid)
            if not row:raise ValueError("Unknown conversation")
            if archive:
                if row["status"] in ACTIVE:raise ValueError("Stop the active turn first")
                del self.rows[tid]
            else:row["unread"]=False
            self.persist()
