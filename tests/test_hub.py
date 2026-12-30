"""Real Git/HTTP and fake Codex protocol tests; no cloud or inference calls."""
import base64
import gzip
import importlib.util
import json
import os
from datetime import timedelta
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
import urllib.error
from unittest.mock import Mock,patch

from test_management import ROOT,NOW,ID,state,Memory,event
from clouddev.config import WorkspaceConfig
from clouddev.runner import Workspace,step
from clouddev.state import new_request,approve

sys.path.insert(0,str(ROOT/"cloud-init"))
sys.path.insert(0,str(ROOT/"hub"))
from gitops import Projects,remote_url
from agents import AgentManager
from previews import PreviewHandler,Previews,allowed_port

FAKE=r"""
import json,sys,uuid
def send(msg):print(json.dumps(msg),flush=True)
for line in sys.stdin:
 m=json.loads(line);method=m.get("method");p=m.get("params",{});i=m.get("id")
 if i is None:continue
 if method=="initialize":send({"id":i,"result":{}})
 elif method=="account/read":send({"id":i,"result":{"account":{"type":"chatgpt"}}})
 elif method=="account/login/start":send({"id":i,"result":{"verificationUrl":"https://auth.openai.com/codex/device","userCode":"EXAMPLE"}})
 elif method=="model/list":send({"id":i,"result":{"data":[{"model":"fixture","displayName":"Fixture"}]}})
 elif method=="thread/start":
  assert p["sandbox"]=="workspace-write" and p["approvalPolicy"]=="on-request"
  send({"id":i,"result":{"thread":{"id":p["cwd"].split("/")[-1]+"-"+uuid.uuid4().hex[:6]}}})
 elif method=="thread/resume":send({"id":i,"result":{"thread":{"id":p["threadId"]}}})
 elif method=="thread/list":send({"id":i,"result":{"data":[]}})
 elif method in {"turn/start","review/start"}:
  t=p["threadId"];send({"id":i,"result":{"turn":{"id":"turn-"+t}}})
  send({"method":"turn/started","params":{"threadId":t,"turn":{"id":"turn-"+t}}})
  send({"method":"item/agentMessage/delta","params":{"threadId":t,"delta":"Working"}})
  send({"method":"item/commandExecution/requestApproval","id":"ask-"+t,"params":{"threadId":t,"turnId":"turn-"+t,"command":"git status"}})
 elif method=="turn/steer":send({"id":i,"result":{"turnId":p["expectedTurnId"]}})
 elif method=="turn/interrupt":
  send({"id":i,"result":{}})
  send({"method":"turn/completed","params":{"threadId":p["threadId"],"turn":{"status":"interrupted"}}})
 elif not method and i.startswith("ask-"):
  t=i[4:];assert m["result"]["decision"] in ["accept","decline"]
  send({"method":"turn/completed","params":{"threadId":t,"turn":{"status":"completed"}}})
"""

class Local(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)/"workspace";self.root.mkdir()
        self.state=Path(self.tmp.name)/"state"
        self.repo=self.root/"example";self.repo.mkdir()
        for args in (["init","-q"],["config","user.email","test@example.invalid"],["config","user.name","Test"]):self.git(*args)
        (self.repo/"hello.txt").write_text("hello\n");self.git("add",".");self.git("commit","-qm","initial")
        self.projects=Projects(self.root)
    def tearDown(self):self.tmp.cleanup()
    def git(self,*args):
        return subprocess.check_output(["git",*args],cwd=self.repo,stderr=subprocess.STDOUT,text=True)
    def test_git_dirty_diff_stage_commit_and_branches(self):
        self.assertFalse(self.projects.status("example")["dirty"])
        (self.repo/"hello.txt").write_text("changed\n")
        s=self.projects.status("example");self.assertTrue(s["dirty"]);self.assertIn("+changed",s["diff"])
        with self.assertRaises(ValueError):self.projects.action("example","branch",{"branch":"new"})
        self.projects.action("example","stage",{"paths":["hello.txt"]})
        self.projects.action("example","commit",{"message":"reviewed"})
        self.projects.action("example","branch",{"branch":"new"})
        self.assertIn("new",self.projects.status("example")["branches"])
    def test_worktree_isolation_removal_and_dirty_guard(self):
        path=self.projects.create_worktree("example","isolated")
        self.assertTrue(self.projects.status(path)["worktree"])
        self.assertIn(path,[p["path"] for p in self.projects.list()])
        wt=self.root/path
        (wt/"hello.txt").write_text("isolated change")
        self.assertEqual((self.repo/"hello.txt").read_text(),"hello\n")
        with self.assertRaises(ValueError):self.projects.remove_worktree(path)
        (wt/"hello.txt").write_text("hello\n")
        self.projects.remove_worktree(path)
        self.assertFalse(wt.exists())
        self.assertIn("isolated",self.projects.status("example")["branches"])
    def test_reject_paths_remote_protocol_options(self):
        (self.root/"link").symlink_to(self.repo,target_is_directory=True)
        for path in ("../example","/etc","link","example/.git"):
            with self.assertRaises(ValueError):self.projects.path(path)
        for url in ("file:///etc","ext::sh -c bad","https://token@github.com/a/b","https://u:p@github.com/a/b","--upload-pack=bad"):
            with self.assertRaises(ValueError):remote_url(url)
        self.assertEqual(remote_url("git@github.com:a/b.git"),"git@github.com:a/b.git")
    def wait(self,fn):
        for _ in range(200):
            result=fn()
            if result:return result
            time.sleep(.01)
        self.fail("Timed out waiting for fixture")
    def test_codex_roundtrip_approvals_concurrent_resume(self):
        wt=self.projects.create_worktree("example","agent2")
        server=AgentManager(self.projects,self.state,[sys.executable,"-u","-c",FAKE])
        self.addCleanup(lambda:server.proc and server.proc.poll() is None and server.proc.terminate())
        self.assertTrue(server.account()["signed_in"])
        self.assertEqual(server.device_login()["code"],"EXAMPLE")
        self.assertEqual(server.models()[0]["id"],"fixture")
        a=server.create("example");b=server.create(wt);c=server.create("example")
        server.prompt(a,"Edit");self.wait(lambda:server.snapshot()["approvals"])
        with self.assertRaises(ValueError):server.prompt(c,"Conflict")
        server.prompt(b,"Another edit")
        self.wait(lambda:len(server.snapshot()["approvals"])==2)
        self.assertEqual(len(server.busy_paths()),2)
        self.assertIn("Working",server.snapshot(a)["agents"][0]["transcript"])
        self.assertNotIn("transcript",server.snapshot()["agents"][0])
        approval=next(p for p in server.snapshot()["approvals"] if p["thread"]==a)
        self.assertNotIn("rpc_id",approval)
        server.answer(approval["id"],"accept")
        self.wait(lambda:server.rows[a]["status"]=="completed")
        server.interrupt(b);self.wait(lambda:server.rows[b]["status"]=="interrupted")
        self.assertEqual(server.completed,2)
        self.assertEqual(server.saved(),[])
        server.prompt(a,None,review=True);self.wait(lambda:server.snapshot()["approvals"])
        approval=server.snapshot()["approvals"][0];server.answer(approval["id"],"decline");self.wait(lambda:server.completed==3)
        server.proc.terminate();server.proc.wait(5)
        self.wait(lambda:not server.loaded)
        restored=AgentManager(self.projects,self.state,[sys.executable,"-u","-c",FAKE])
        self.addCleanup(lambda:restored.proc and restored.proc.poll() is None and restored.proc.terminate())
        self.assertEqual(restored.rows[a]["status"],"completed")
        restored.prompt(a,"Continue");self.wait(lambda:restored.snapshot()["approvals"])
        self.assertIn("Continue",restored.snapshot(a)["agents"][0]["transcript"])
    def test_private_hub_http_auth_and_csrf(self):
        import files
        from importlib import import_module
        with patch.object(files,"ROOT",str(self.root)),patch.dict(os.environ,{"HOME":str(self.root),"OPENCODE_PASSWORD":"fixture-password"}):
            module=import_module("server")
            with patch.object(module,"PROJECTS",self.projects):
                server=ThreadingHTTPServer(("127.0.0.1",0),module.Handler)
                thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
                url="http://127.0.0.1:"+str(server.server_port)
                auth="Basic "+base64.b64encode(b"dev:fixture-password").decode()
                try:
                    for path in ("/hub","/hub/projects","/hub/status","/hub/app.js"):
                        with self.assertRaises(urllib.error.HTTPError) as e:urllib.request.urlopen(url+path)
                        self.assertEqual(e.exception.code,401)
                    with urllib.request.urlopen(urllib.request.Request(url+"/hub",headers={"Authorization":auth})) as response:
                        body=response.read().decode();self.assertIn(files.TOKEN,body);self.assertIn("script-src 'self'",response.headers["Content-Security-Policy"])
                    with self.assertRaises(urllib.error.HTTPError) as e:
                        urllib.request.urlopen(urllib.request.Request(url+"/hub/action",data=b'{"action":"keep-awake","minutes":30}',headers={"Authorization":auth}))
                    self.assertEqual(e.exception.code,403)
                    with urllib.request.urlopen(urllib.request.Request(url+"/hub/action",data=b'{"action":"keep-awake","minutes":30}',headers={"Authorization":auth,"X-CloudDev-File-Action":files.TOKEN})) as response:
                        self.assertEqual(response.status,200)
                    self.assertGreater(module.HOLD_UNTIL,time.time())
                    with self.assertRaises(urllib.error.HTTPError) as e:
                        urllib.request.urlopen(urllib.request.Request(url+"/hub/action",data=b'{"action":"shell","command":"whoami"}',headers={"Authorization":auth,"X-CloudDev-File-Action":files.TOKEN}))
                    self.assertEqual(e.exception.code,400)
                finally:server.shutdown();server.server_close()

    def test_previews_proxy_loopback_strips_credentials(self):
        observed={}
        class App(BaseHTTPRequestHandler):
            def do_POST(self):
                observed.update(dict(self.headers));data=self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200);self.send_header("Set-Cookie","secret=abc");self.end_headers();self.wfile.write(data)
            def log_message(self,*args):pass
        app=None
        for port in range(3000,3999):
            try:app=ThreadingHTTPServer(("127.0.0.1",port),App);break
            except OSError:continue
        self.assertIsNotNone(app)
        manager=Previews(self.projects);manager.start(0,port,"example","attach")
        proxy=ThreadingHTTPServer(("127.0.0.1",0),PreviewHandler);proxy.manager=manager;proxy.slot=0
        for s in (app,proxy):threading.Thread(target=s.serve_forever,daemon=True).start()
        try:
            url="http://127.0.0.1:"+str(proxy.server_port)+"/test"
            r=urllib.request.urlopen(urllib.request.Request(url,data=b"hello",headers={"Authorization":"Basic secret","Cookie":"private=secret"}),timeout=5)
            self.assertEqual(r.read(),b"hello");self.assertIsNone(r.headers.get("Set-Cookie"))
            self.assertNotIn("Authorization",observed);self.assertNotIn("Cookie",observed)
            with self.assertRaises(urllib.error.HTTPError) as exc:urllib.request.urlopen(urllib.request.Request(url,data=b"x",headers={"Origin":"https://evil.invalid"}))
            self.assertEqual(exc.exception.code,403)
            manager.stop(0)
            with self.assertRaises(urllib.error.HTTPError) as exc:urllib.request.urlopen(url)
            self.assertEqual(exc.exception.code,404)
        finally:
            for s in (app,proxy):s.shutdown();s.server_close()
        for port in (22,4096,8080,8090,8091,8092,8447,1455,True):self.assertFalse(allowed_port(port))

    def test_websocket_upgrade_and_bidirectional_relay(self):
        import socket
        class Upstream(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(101);self.send_header("Upgrade","websocket");self.send_header("Connection","Upgrade");self.end_headers()
                self.connection.settimeout(5)
                frame=self.connection.recv(8);self.connection.sendall(frame)
            def log_message(self,*args):pass
        app=None
        for port in range(5000,5999):
            try:app=ThreadingHTTPServer(("127.0.0.1",port),Upstream);break
            except OSError:continue
        self.assertIsNotNone(app)
        manager=Previews(self.projects);manager.start(0,port,"example","attach")
        proxy=ThreadingHTTPServer(("127.0.0.1",0),PreviewHandler);proxy.manager=manager;proxy.slot=0
        for s in (app,proxy):threading.Thread(target=s.serve_forever,daemon=True).start()
        try:
            with socket.create_connection(("127.0.0.1",proxy.server_port),timeout=5) as conn:
                conn.sendall(b"GET /socket HTTP/1.1\r\nHost: localhost\r\nConnection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n")
                result=b""
                while b"\r\n\r\n" not in result:result+=conn.recv(4096)
                self.assertIn(b"101",result)
                conn.sendall(b"testdata")
                self.assertEqual(conn.recv(8),b"testdata")
        finally:
            for s in (app,proxy):s.shutdown();s.server_close()


class Lifecycle(unittest.TestCase):
    def test_idle_config_limits_and_hub_approval(self):
        for val in (1,14,241,True):
            with self.assertRaises(ValueError):WorkspaceConfig(idle_minutes=val)
        self.assertEqual(WorkspaceConfig().idle_minutes,0)
        s=state();s.update(instance_id="i-test",power="running")
        s,j=new_request(s,"install-hub",ID,"admin",None,NOW)
        self.assertEqual(j["status"],"awaiting-approval")
        s=approve(s,ID,j["plan_digest"],"admin",False,NOW)
        ws=Mock();ws.env={"HUB_DOCUMENT":"hub"};ws.owned_instances.return_value={"InstanceId":"i-test","State":{"Name":"running"}}
        ws.install_hub.return_value=("a"*16,"command")
        s=step(s,ws,NOW);ws.install_hub.assert_not_called()
        s=step(s,ws,NOW);self.assertEqual(s["hub_version"],"a"*16)
    def test_idle_requires_consecutive_fresh_samples_and_sends_notification(self):
        s=state();s.update(instance_id="i-test",power="running",agent_completion_cursor=0)
        s["config"].update(idle_minutes=15,notify_agent_completion=True,max_session_hours=24)
        ws=Mock();ws.env={"DIAGNOSTICS_DOCUMENT":"diag","IDLE_DOCUMENT":"idle"}
        ws.owned_instances.return_value={"InstanceId":"i-test","State":{"Name":"running"}}
        data={"known":True,"idle":True,"agents":0,"previews":0,"completed":2}
        ws.diagnostics.side_effect=lambda *a:({"hub_activity":dict(data)},"cmd")
        for minutes in (0,5,10):s=step(s,ws,NOW+timedelta(minutes=minutes))
        ws.request_idle_stop.assert_not_called();ws.notify_completion.assert_called_once_with(2)
        data["idle"]=False;s=step(s,ws,NOW+timedelta(minutes=15))
        self.assertNotIn("idle_since",s)
        data["idle"]=True
        for minutes in (20,25,30,35):s=step(s,ws,NOW+timedelta(minutes=minutes))
        ws.request_idle_stop.assert_called_once_with("i-test")
    def test_price_only_unambiguous_hourly_linux_product(self):
        api=Mock()
        product={"product":{"productFamily":"Compute Instance"},"terms":{"OnDemand":{"term":{"priceDimensions":{"rate":{"unit":"Hrs","beginRange":"0","endRange":"Inf","pricePerUnit":{"USD":"0.052"}}}}}}}
        api.get_products.return_value={"PriceList":[json.dumps(product)]}
        w=Workspace(None,None,{"INSTALLATION":"x","VOLUME":"v"},None,pricing=api)
        self.assertEqual(w.hourly_price("eu-west-2","t3a.medium"),.052)
        api.get_products.return_value["NextToken"]="unknown"
        self.assertIsNone(w.hourly_price("eu-west-2","t3a.medium"))
    def test_fixed_documents_and_scope(self):
        r=json.loads((ROOT/"installer/clouddev2-bootstrap.json").read_text())["Resources"]
        for name in ("HubDocument","IdleDocument","DiagnosticsDocument"):
            content=r[name]["Properties"]["Content"]
            self.assertLess(len(json.dumps(content).encode()),65536)
            self.assertIn(name,json.dumps(r["RunnerRole"]))
        content=r["HubDocument"]["Properties"]["Content"]["mainSteps"][0]["inputs"]["runCommand"][0]
        source=base64.b64decode(content.split("'")[1]).decode()
        bundle=json.loads(gzip.decompress(base64.b64decode(source.splitlines()[0].split("'")[1])))
        self.assertEqual(bundle["server.py"],(ROOT/"hub/server.py").read_text())
        self.assertIn("sns:Publish",json.dumps(r["RunnerRole"]))
        self.assertNotIn("sns:Publish",json.dumps(r["InstanceRole"]))
        self.assertNotIn("AWS-RunShellScript",json.dumps(r["RunnerRole"]))
        self.assertRegex(r["RunnerVersion"]["Properties"]["Description"],r"bundled [0-9a-f]{64}$")

if __name__=="__main__":unittest.main()
