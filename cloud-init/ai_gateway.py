"""Private inference gateway. No browser exposure, no arbitrary endpoints, no keys in responses."""
import collections
import http.client
import json
import os
from pathlib import Path
import re
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CONFIG=Path("/etc/clouddev2-ai/gateway.json")
USAGE=Path("/var/lib/clouddev2-ai/usage.json")
TOKEN=Path("/run/clouddev2-ai/bedrock-token")
ENDPOINTS={
 "gemini":("generativelanguage.googleapis.com","/v1beta/openai"),
 "openai":("api.openai.com","/v1"),
 "anthropic":("api.anthropic.com","/v1"),
 "openrouter":("openrouter.ai","/api/v1"),
 "mistral":("api.mistral.ai","/v1"),
 "deepseek":("api.deepseek.com","/v1")}
MAX_BODY=4*1024*1024

class Limited(Exception):
    def __init__(self,seconds=10):self.seconds=seconds

class Meter:
    def __init__(self,path=USAGE,clock=time.monotonic):
        self.path=path;self.clock=clock;self.lock=threading.Lock()
        self.requests=collections.deque();self.inflight=0;self.cooldown={}
        self.month="";self.stats={}
    def restore(self):
        month=time.strftime("%Y-%m",time.gmtime())
        if month==self.month:return
        self.month=month;self.stats={}
        try:
            data=json.loads(self.path.read_text())
            if data.get("month")==month:self.stats=data["providers"]
        except (OSError,ValueError,KeyError):pass
    def save(self):
        temp=self.path.with_suffix(".tmp")
        temp.write_text(json.dumps({"month":self.month,"providers":self.stats},separators=(",",":")))
        os.replace(temp,self.path)
    def begin(self,provider,tokens,config):
        with self.lock:
            self.restore()
            now=self.clock()
            while self.requests and self.requests[0][0]<=now-60:self.requests.popleft()
            if self.cooldown.get(provider,0)>now:
                raise Limited(max(1,int(self.cooldown[provider]-now)))
            if (self.inflight>=config["concurrency"] or len(self.requests)>=config["rpm"] or
                sum(t for _,t in self.requests)+tokens>config["tpm"]):
                raise Limited(10)
            self.requests.append((now,tokens));self.inflight+=1
    def end(self,provider,status,tokens,usage=None,retry_after=0):
        with self.lock:
            self.inflight-=1;self.restore()
            data=self.stats.setdefault(provider,{"requests":0,"throttled":0,"reserved_tokens":0,"reported_input_tokens":0,"reported_output_tokens":0,"reported_requests":0})
            data["requests"]+=1;data["reserved_tokens"]+=tokens
            if status==429:
                data["throttled"]+=1
                self.cooldown[provider]=self.clock()+max(1,min(300,retry_after or 30))
            if isinstance(usage,dict):
                a,b=usage.get("prompt_tokens"),usage.get("completion_tokens")
                if type(a) is int and a>=0 and type(b) is int and b>=0:
                    data["reported_input_tokens"]+=a;data["reported_output_tokens"]+=b;data["reported_requests"]+=1
            try:self.save()
            except OSError:pass

METER=Meter()
def endpoint(provider,region):
    if provider=="bedrock":
        if not re.fullmatch(r"[a-z]{2}(?:-[a-z]+)+-[0-9]+",region):
            raise ValueError("Invalid region")
        return "bedrock-runtime."+region+".amazonaws.com","/openai/v1"
    return ENDPOINTS[provider]

def credentials(provider,data):
    if provider=="bedrock":
        return TOKEN.read_text().strip()
    return data["keys"][provider]

def request_body(raw,settings,provider):
    try:data=json.loads(raw)
    except (ValueError,UnicodeError):raise ValueError("Invalid JSON") from None
    if not isinstance(data,dict) or data.get("model") not in settings["models"] or not isinstance(data.get("messages"),list):
        raise ValueError("Only configured chat models are permitted")
    # A client may not request n>1 or unbounded output. Reserve worst configured
    # output, plus UTF-8 byte length as a conservative input-token approximation.
    if data.get("n",1)!=1:
        raise ValueError("Only one result per request")
    output=settings["output"]
    for field in ("max_tokens","max_completion_tokens"):
        if field in data and (type(data[field]) is not int or not 1<=data[field]<=output):
            raise ValueError("Output limit exceeded")
    if "max_tokens" in data and "max_completion_tokens" in data:
        raise ValueError("Use one output limit")
    if "max_tokens" not in data and "max_completion_tokens" not in data:
        data["max_completion_tokens" if provider=="openai" else "max_tokens"]=output
    reserved=len(raw)+output
    # Context check on selected max output, not claiming exact tokenisation.
    if len(raw)>settings["context"]*4:
        raise ValueError("Request exceeds configured context estimate")
    return json.dumps(data,separators=(",",":")).encode(),reserved

class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup();self.connection.settimeout(30)
    def log_message(self,*args):pass
    def error_json(self,code,retry=None):
        data=json.dumps({"error":{"message":{400:"Invalid request or model",404:"Provider unavailable",429:"Configured or upstream rate limit",502:"Provider request failed",503:"Provider unavailable"}.get(code,"Provider request refused")}}).encode()
        self.send_response(code);self.send_header("Content-Type","application/json")
        if retry:self.send_header("Retry-After",str(retry))
        self.send_header("Cache-Control","no-store");self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data)
    def do_GET(self):
        match=re.fullmatch(r"/([a-z]+)/v1/models",self.path)
        if not match:return self.error_json(404)
        try:
            item=json.loads(CONFIG.read_text())["config"]["providers"][match.group(1)]
        except (OSError,ValueError,KeyError):return self.error_json(404)
        body=json.dumps({"object":"list","data":[{"id":m,"object":"model"} for m in item["models"]]}).encode()
        self.send_response(200);self.send_header("Content-Type","application/json");self.send_header("Content-Length",str(len(body)));self.end_headers();self.wfile.write(body)
    def do_POST(self):
        match=re.fullmatch(r"/([a-z]+)/v1/chat/completions",self.path)
        if not match:return self.error_json(404)
        provider=match.group(1)
        try:
            data=json.loads(CONFIG.read_text());config=data["config"]
            item=config["providers"][provider];size=int(self.headers.get("Content-Length","0"))
            if not 0<size<=MAX_BODY:raise ValueError()
            raw=self.rfile.read(size)
            if len(raw)!=size:raise ValueError()
            body,tokens=request_body(raw,item,provider)
            host,base=endpoint(provider,data["region"]);key=credentials(provider,data)
        except (OSError,ValueError,KeyError,TypeError):return self.error_json(400)
        try:METER.begin(provider,tokens,config)
        except Limited as exc:return self.error_json(429,exc.seconds)
        conn=None;status=502;usage=None;retry=0;headers_sent=False
        try:
            conn=http.client.HTTPSConnection(host,timeout=120)
            # Fixed HTTPS destinations. Never forward client headers, query strings, or redirects.
            conn.request("POST",base+"/chat/completions",body=body,headers={"Authorization":"Bearer "+key,"Content-Type":"application/json","Accept":"application/json, text/event-stream"})
            response=conn.getresponse();status=response.status
            if status!=200:
                if status==429:
                    try:retry=min(300,max(1,int(response.getheader("Retry-After","30"))))
                    except ValueError:retry=30
                return self.error_json(status if status in {400,429,503} else 502,retry)
            mime=response.getheader("Content-Type","application/json").split(";")[0]
            if mime not in {"application/json","text/event-stream"}:return self.error_json(502)
            if mime=="application/json":
                out=response.read(16*1024*1024+1)
                if len(out)>16*1024*1024:return self.error_json(502)
                try:usage=json.loads(out).get("usage")
                except (ValueError,TypeError,AttributeError):pass
                self.send_response(200);self.send_header("Content-Type",mime);self.send_header("Cache-Control","no-store");self.send_header("Content-Length",str(len(out)));self.end_headers();headers_sent=True
                self.wfile.write(out)
            else:
                self.send_response(200);self.send_header("Content-Type",mime);self.send_header("Cache-Control","no-store");self.end_headers();headers_sent=True
                while line:=response.readline(1024*1024+1):
                    if len(line)>1024*1024:break
                    if line.startswith(b"data:"):
                        try:
                            value=json.loads(line[5:]).get("usage")
                            if value:usage=value
                        except (ValueError,TypeError,AttributeError):pass
                    self.wfile.write(line);self.wfile.flush()
        except (OSError,http.client.HTTPException):
            if not headers_sent:self.error_json(502)
        finally:
            if conn:conn.close()
            METER.end(provider,status,tokens,usage,retry)

if __name__=="__main__":
    os.umask(0o077)
    ThreadingHTTPServer(("127.0.0.1",8091),Handler).serve_forever()
