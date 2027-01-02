"""Private, unprivileged workspace browser. No host filesystem traversal."""
import base64
import hmac
import html
import json
import os
import secrets
import stat
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlsplit

ROOT="/srv/dev/home/workspace"
LIMIT=32*1024*1024
TOKEN=secrets.token_urlsafe(32)
FLAGS=os.O_DIRECTORY|os.O_NOFOLLOW|os.O_RDONLY
STYLE="body{font:16px system-ui;background:#111;color:#eee;margin:auto;padding:20px;max-width:800px}a{color:#8cbaff}li{padding:12px;border-bottom:1px solid #333;overflow-wrap:anywhere}button,input{font:inherit;padding:10px;margin:4px}button{cursor:pointer}h1{font-size:22px}form{margin:12px 0}small{color:#bbb}nav{display:flex;gap:12px;flex-wrap:wrap;align-items:center}#filter{box-sizing:border-box;width:100%;margin:0 0 8px;color:#eee;background:#222;border:1px solid #555;border-radius:8px}li[hidden],a[hidden]{display:none}"
SCRIPT=r"""const path=document.body.dataset.path,token=document.body.dataset.token;
const folder='/srv/dev/home/workspace'+(path?'/'+path:'');
const editor=document.querySelector('#editor');
if(location.protocol==='https:'&&/^[a-z0-9.-]+\.ts\.net$/.test(location.hostname)){const url=new URL('https://'+location.hostname+':8445/');url.searchParams.set('folder',folder);editor.href=url.href;editor.hidden=false;}
document.querySelector('#copy-path').onclick=async()=>{try{await navigator.clipboard.writeText(folder);document.querySelector('#file-status').textContent='Folder path copied';}catch{document.querySelector('#file-status').textContent=folder;}};
document.querySelector('#filter').oninput=e=>{const query=e.target.value.toLowerCase();for(const row of document.querySelectorAll('li'))row.hidden=!row.textContent.toLowerCase().includes(query);};
async function request(method,route,name,body){const p=path?path+'/'+name:name;const res=await fetch(route+'?path='+encodeURIComponent(p),{method,headers:{'X-CloudDev-File-Action':token},body});if(!res.ok){alert(await res.text());return false;}return true;}
document.querySelector('#upload').onsubmit=async e=>{e.preventDefault();for(const f of document.querySelector('#files').files){if(!await request('PUT','/file',f.name,f))return;}location.reload();};
document.querySelector('#mkdir').onsubmit=async e=>{e.preventDefault();if(await request('POST','/directory',document.querySelector('#name').value))location.reload();};
for(const b of document.querySelectorAll('[data-delete]'))b.onclick=async()=>{if(confirm('Delete '+b.dataset.delete+'?')&&await request('DELETE','/file',b.dataset.delete))location.reload();};"""

def parts(path):
    if not isinstance(path,str) or len(path)>4096 or path.startswith("/") or "\x00" in path:
        raise ValueError("Invalid path")
    if not path:
        return []
    names=path.split("/")
    if any(x in {"",".",".."} or len(os.fsencode(x))>255 or "\\" in x for x in names):
        raise ValueError("Invalid path")
    return names

def open_dir(path,root=ROOT):
    fd=os.open(root,FLAGS)
    try:
        for name in parts(path):
            next_fd=os.open(name,FLAGS,dir_fd=fd)
            os.close(fd);fd=next_fd
        return fd
    except Exception:
        os.close(fd)
        raise

def parent(path,root=ROOT):
    names=parts(path)
    if not names:
        raise ValueError("Choose a filename")
    return open_dir("/".join(names[:-1]),root),names[-1]

def read_file(path,root=ROOT):
    directory,name=parent(path,root)
    try:
        fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=directory)
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1:
            os.close(fd);raise ValueError("Only regular workspace files are available")
        return fd,info
    finally:
        os.close(directory)

def safe_write(directory,name,stream,size):
    # O_EXCL prevents overwriting or following a symlink. Failed writes are removed.
    fd=os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=directory)
    try:
        with os.fdopen(fd,"wb") as out:
            remaining=size
            while remaining:
                data=stream.read(min(65536,remaining))
                if not data:
                    raise ValueError("Incomplete upload")
                out.write(data);remaining-=len(data)
    except Exception:
        os.unlink(name,dir_fd=directory)
        raise

class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup();self.connection.settimeout(30)
    def log_message(self,*args):
        pass  # avoid logging private file names and auth headers
    def response_headers(self,status,mime="text/plain; charset=utf-8",length=None,extra=None):
        self.send_response(status)
        for k,v in {"Content-Type":mime,"Cache-Control":"no-store","X-Content-Type-Options":"nosniff",
            "Referrer-Policy":"no-referrer","X-Frame-Options":"DENY",
            "Content-Security-Policy":"default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'",
            **(extra or {})}.items():
            self.send_header(k,v)
        if length is not None:self.send_header("Content-Length",str(length))
        self.end_headers()
    def send(self,status,data,mime="text/plain; charset=utf-8"):
        data=data.encode();self.response_headers(status,mime,len(data));self.wfile.write(data)
    def authorized(self):
        password=os.environ.get("OPENCODE_PASSWORD","")
        expected="Basic "+base64.b64encode(("dev:"+password).encode()).decode()
        if password and hmac.compare_digest(self.headers_get("Authorization"),expected):
            return True
        self.response_headers(401,extra={"WWW-Authenticate":'Basic realm="CloudDev workspace"'})
        return False
    def headers_get(self,name):
        # BaseHTTPRequestHandler instance attribute 'headers' is the request.
        return self.headers.get(name,"")
    def target(self):
        u=urlsplit(self.path);q=parse_qs(u.query,keep_blank_values=True)
        return u.path,q.get("path",[""])[0]
    def do_GET(self):
        if not self.authorized():return
        route,path=self.target()
        try:
            if route=="/style.css":return self.send(200,STYLE,"text/css")
            if route=="/app.js":return self.send(200,SCRIPT,"text/javascript")
            if route=="/file":
                fd,info=read_file(path)
                with os.fdopen(fd,"rb") as stream:
                    self.response_headers(200,"application/octet-stream",info.st_size,{"Content-Disposition":"attachment; filename*=UTF-8''"+quote(parts(path)[-1],safe="")})
                    while chunk:=stream.read(65536):self.wfile.write(chunk)
                return
            if route!="/":return self.send(404,"Not found")
            fd=open_dir(path)
            try:
                rows=[]
                for name in sorted(os.listdir(fd),key=str.casefold):
                    try:info=os.stat(name,dir_fd=fd,follow_symlinks=False)
                    except FileNotFoundError:continue
                    rel=(path+"/" if path else "")+name
                    label=html.escape(name)
                    href="?path="+quote(rel,safe="")
                    if stat.S_ISDIR(info.st_mode):rows.append(f'<li><a href="/{href}">{label}/</a></li>')
                    elif stat.S_ISREG(info.st_mode) and info.st_nlink==1:
                        rows.append(f'<li><a href="/file{href}">{label}</a> <small>{info.st_size:,} B</small> <button data-delete="{html.escape(name,quote=True)}">Delete</button></li>')
            finally:os.close(fd)
            parent_path="/".join(parts(path)[:-1])
            self.send(200,'<!doctype html><html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Workspace files · Dev Workshop</title><link rel="stylesheet" href="/style.css"><body data-path="'+html.escape(path,quote=True)+'" data-token="'+TOKEN+'"><h1>Workspace files</h1><p>/'+html.escape(path)+'</p><nav><a href="/?path='+quote(parent_path,safe="")+'">Parent folder</a><a id="editor" hidden target="_blank" rel="noreferrer">Open in VS Code</a><button id="copy-path" type="button">Copy folder path</button></nav><p id="file-status" role="status"></p><label for="filter">Filter this folder</label><input id="filter" type="search" placeholder="File or folder name"><form id="upload"><label>Upload <input id="files" type="file" multiple required></label><button>Upload</button></form><form id="mkdir"><input id="name" placeholder="New folder" required><button>Create folder</button></form><ul>'+''.join(rows)+'</ul><script src="/app.js" defer></script></body></html>',"text/html; charset=utf-8")
        except (OSError,ValueError,UnicodeError):self.send(404,"Path unavailable")
    def mutation(self,method):
        if not self.authorized():return
        if not hmac.compare_digest(self.headers_get("X-CloudDev-File-Action"),TOKEN):
            return self.send(403,"Request rejected")
        route,path=self.target();fd=None
        try:
            fd,name=parent(path)
            if method=="PUT" and route=="/file":
                size=int(self.headers_get("Content-Length"))
                if not 0<=size<=LIMIT:return self.send(413,"File exceeds 32 MiB")
                safe_write(fd,name,self.rfile,size)
            elif method=="POST" and route=="/directory":
                os.mkdir(name,0o700,dir_fd=fd)
            elif method=="DELETE" and route=="/file":
                info=os.stat(name,dir_fd=fd,follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1:return self.send(400,"Only regular files can be deleted")
                os.unlink(name,dir_fd=fd)
            else:return self.send(404,"Unknown operation")
            self.send(200,"OK")
        except (ValueError,OSError,UnicodeError):self.send(400,"Operation refused; check path, existing files or disk space")
        finally:
            if fd is not None:os.close(fd)
    def do_PUT(self):self.mutation("PUT")
    def do_POST(self):self.mutation("POST")
    def do_DELETE(self):self.mutation("DELETE")

if __name__=="__main__":
    ThreadingHTTPServer(("127.0.0.1",8090),Handler).serve_forever()
