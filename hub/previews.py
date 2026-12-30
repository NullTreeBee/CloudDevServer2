"""Private loopback HTTP/WebSocket previews; each slot uses its own origin."""
import http.client
import os
import re
import select
import signal
import socket
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

PORTS=(8092,8093,8094,8095)
PUBLIC=(8448,8449,8450,8451)
HOP={"connection","keep-alive","proxy-authenticate","proxy-authorization","te","trailer","transfer-encoding","upgrade"}
MAX_BODY=16*1024*1024


def allowed_port(port):
    # Reserve all infrastructure and proxy ports; only typical development ranges.
    return type(port) is int and (3000<=port<=3999 or 5000<=port<=5999 or 8000<=port<=8079 or port in {4200,8888})


class Previews:
    def __init__(self,projects):
        self.projects=projects;self.lock=threading.RLock();self.slots={}
    def snapshot(self):
        with self.lock:
            return [{"slot":i,"port":r["port"],"project":r["project"],"preset":r["preset"],
              "status":"exited" if r["proc"] and r["proc"].poll() is not None else "available",
              "log":r["log"][-20000:]} for i,r in sorted(self.slots.items())]
    def start(self,slot,port,project,preset):
        if type(slot) is not int or not 0<=slot<len(PORTS) or not allowed_port(port):raise ValueError("Choose a preview slot and a development port (3000–3999, 5000–5999, 8000–8079, 4200 or 8888)")
        p=self.projects.path(project)
        commands={"attach":None,"npm":["npm","run","dev","--","--host","127.0.0.1","--port",str(port)],
           "dotnet":["dotnet","run","--urls",f"http://127.0.0.1:{port}"],
           "static":["python3","-m","http.server",str(port),"--bind","127.0.0.1"]}
        if preset not in commands:raise ValueError("Unknown preview preset")
        with self.lock:
            if slot in self.slots:raise ValueError("Stop the existing preview first")
            if any(r["port"]==port for r in self.slots.values()):raise ValueError("Port already assigned")
            proc=None
            if preset!="attach":
                env={k:v for k,v in os.environ.items() if k not in {"OPENCODE_PASSWORD","OPENCODE_SERVER_PASSWORD","PASSWORD"}}
                env.update(PORT=str(port),HOST="127.0.0.1")
                proc=subprocess.Popen(commands[preset],cwd=p,env=env,stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,stderr=subprocess.STDOUT,start_new_session=True)
            row={"port":port,"project":project,"preset":preset,"proc":proc,"log":""}
            self.slots[slot]=row
            if proc:threading.Thread(target=self.capture,args=(row,),daemon=True).start()
    def capture(self,row):
        while True:
            data=row["proc"].stdout.read1(4096)
            if not data:break
            with self.lock:row["log"]=(row["log"]+data.decode("utf-8","replace"))[-20000:]
    def stop(self,slot):
        with self.lock:
            row=self.slots.pop(slot,None)
            if not row:raise ValueError("No preview assigned")
            proc=row["proc"]
            if proc:
                try:os.killpg(proc.pid,signal.SIGTERM)
                except ProcessLookupError:pass
                try:proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    try:os.killpg(proc.pid,signal.SIGKILL)
                    except ProcessLookupError:pass
                    proc.wait()
    def port(self,slot):
        with self.lock:
            row=self.slots.get(slot)
            return row["port"] if row and (not row["proc"] or row["proc"].poll() is None) else None


class PreviewHandler(BaseHTTPRequestHandler):
    protocol_version="HTTP/1.1"
    def log_message(self,*args):pass
    def setup(self):
        super().setup();self.connection.settimeout(30)
    def fail(self,status,message):
        data=message.encode();self.send_response(status);self.send_header("Content-Type","text/plain")
        self.send_header("Content-Length",str(len(data)));self.send_header("Cache-Control","no-store")
        self.send_header("Connection","close");self.end_headers()
        if self.command!="HEAD":self.wfile.write(data)
        self.close_connection=True
    def proxy(self):
        port=self.server.manager.port(self.server.slot)
        if not port:return self.fail(404,"No active preview. Assign this slot in the Development Hub.")
        u=urlsplit(self.path)
        if not self.path.startswith("/") or self.path.startswith("//") or u.scheme or u.netloc or self.headers.get("Transfer-Encoding"):
            return self.fail(400,"Unsupported request")
        # Never forward hub credentials, proxy headers or cookies shared across ports.
        # Application-specific browser cookies are intentionally not supported.
        headers={k:v for k,v in self.headers.items() if k.lower() not in HOP|{"host","authorization","cookie","content-length","origin","referer","forwarded","x-forwarded-for","x-forwarded-host","x-forwarded-proto"}}
        headers["Host"]=f"127.0.0.1:{port}"
        # Prevent cross-origin browser writes against local preview development APIs.
        origin=self.headers.get("Origin")
        if origin and origin not in {"https://"+self.headers.get("Host",""),"http://"+self.headers.get("Host","")}:
            return self.fail(403,"Cross-origin request refused")
        if self.headers.get("Sec-Fetch-Site")=="cross-site" and self.command not in {"GET","HEAD"}:
            return self.fail(403,"Cross-site request refused")
        try:
            lengths=self.headers.get_all("Content-Length",[])
            if len(lengths)>1:raise ValueError()
            length=int(lengths[0]) if lengths else 0
            if not 0<=length<=MAX_BODY:raise ValueError()
        except ValueError:return self.fail(413,"Request too large")
        if self.headers.get("Upgrade","").lower()=="websocket":
            if length or self.command!="GET":return self.fail(400,"Invalid WebSocket request")
            try:self.websocket(port,headers)
            except (OSError,ValueError):self.close_connection=True
            return
        conn=http.client.HTTPConnection("127.0.0.1",port,timeout=30)
        started=False
        try:
            body=self.rfile.read(length) if length else None
            if body is not None and len(body)!=length:return self.fail(400,"Incomplete request")
            conn.request(self.command,self.path,body=body,headers=headers)
            res=conn.getresponse();self.send_response(res.status)
            for k,v in res.getheaders():
                if k.lower() not in HOP|{"content-length","set-cookie","www-authenticate","access-control-allow-origin","access-control-allow-credentials"}:
                    if k.lower()=="location" and v.startswith(f"http://127.0.0.1:{port}/"):v=v.split(str(port),1)[1]
                    self.send_header(k,v)
            self.send_header("Connection","close");self.end_headers();started=True;self.close_connection=True
            if self.command!="HEAD":
                while chunk:=res.read(65536):self.wfile.write(chunk)
        except (OSError,http.client.HTTPException):
            if not started:self.fail(502,"Preview application is not responding")
        finally:conn.close()
    def websocket(self,port,headers):
        # Tailscale terminates TLS; relay only the validated WebSocket upgrade.
        headers.update(Connection="Upgrade",Upgrade="websocket")
        with socket.create_connection(("127.0.0.1",port),timeout=10) as upstream:
            request=f"GET {self.path} HTTP/1.1\r\n"+"".join(f"{k}: {v}\r\n" for k,v in headers.items())+"\r\n"
            upstream.sendall(request.encode("latin1"))
            response=b""
            while b"\r\n\r\n" not in response and len(response)<65536:
                chunk=upstream.recv(4096)
                if not chunk:break
                response+=chunk
            if not re.match(br"HTTP/1\.[01] 101\b",response):return self.fail(502,"WebSocket upgrade refused")
            self.connection.sendall(response);self.close_connection=True
            upstream.settimeout(30)
            while True:
                readable,_,_=select.select([upstream,self.connection],[],[],60)
                if not readable:
                    if self.server.manager.port(self.server.slot)!=port:return
                    continue
                for source in readable:
                    chunk=source.recv(65536)
                    if not chunk:return
                    (self.connection if source is upstream else upstream).sendall(chunk)
    do_GET=do_HEAD=do_POST=do_PUT=do_PATCH=do_DELETE=do_OPTIONS=proxy


def serve(manager):
    servers=[]
    for i,port in enumerate(PORTS):
        server=ThreadingHTTPServer(("127.0.0.1",port),PreviewHandler)
        server.manager=manager;server.slot=i
        threading.Thread(target=server.serve_forever,daemon=True).start();servers.append(server)
    return servers
