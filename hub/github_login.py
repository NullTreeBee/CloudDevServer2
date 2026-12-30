"""Optional interactive GitHub CLI device flow; only the one-time code is returned."""
import errno
import os
import pty
import re
import select
import signal
import subprocess
import threading
import time


class GitHubLogin:
    def __init__(self,root):
        self.root=root;self.lock=threading.RLock();self.proc=None
        self.state={"status":"idle"}
    def env(self):
        return {k:v for k,v in os.environ.items() if k not in {"OPENCODE_PASSWORD","OPENCODE_SERVER_PASSWORD","PASSWORD","GH_TOKEN","GITHUB_TOKEN"}}|{"BROWSER":"/bin/true","GH_BROWSER":"/bin/true","NO_COLOR":"1"}
    def status(self):
        try:return {"signed_in":subprocess.run(["gh","auth","status","--hostname","github.com"],cwd=self.root,env=self.env(),timeout=10,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0}
        except (OSError,subprocess.SubprocessError):return {"signed_in":False}
    def setup(self):
        subprocess.run(["gh","auth","setup-git","--hostname","github.com"],cwd=self.root,env=self.env(),timeout=20,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    def start(self):
        with self.lock:
            if self.proc and self.proc.poll() is None:raise ValueError("Sign-in already in progress")
            if self.status()["signed_in"]:
                self.setup();self.state={"status":"completed"};return
            master,slave=pty.openpty()
            try:
                self.proc=subprocess.Popen(["gh","auth","login","--hostname","github.com","--git-protocol","https","--web"],
                    cwd=self.root,env=self.env(),stdin=slave,stdout=slave,stderr=slave,start_new_session=True)
            except OSError:
                os.close(master);raise ValueError("GitHub CLI is unavailable")
            finally:os.close(slave)
            self.state={"status":"starting"};threading.Thread(target=self.read,args=(self.proc,master),daemon=True).start()
    def read(self,proc,master):
        deadline=time.monotonic()+900;window="";submitted=False
        try:
            while time.monotonic()<deadline:
                readable,_,_=select.select([master],[],[],1)
                if readable:
                    try:data=os.read(master,4096)
                    except OSError as e:
                        if e.errno==errno.EIO:break
                        raise
                    if not data:break
                    window=(window+data.decode("utf-8","replace"))[-8192:]
                    found=re.search(r"(?:one-time code|device code)\s*[: ]+\s*([A-Z0-9]{4}-[A-Z0-9]{4})",window,re.I)
                    if found and not submitted:
                        with self.lock:self.state={"status":"waiting","code":found.group(1).upper()}
                        # The gh CLI prompts to open the browser; the phone opens
                        # the fixed GitHub URL instead. Never accept user passwords.
                        os.write(master,b"\n");submitted=True
                if proc.poll() is not None:break
            if proc.poll() is None:
                try:os.killpg(proc.pid,signal.SIGTERM)
                except ProcessLookupError:pass
            if proc.wait(timeout=5)==0:
                self.setup()
                with self.lock:self.state={"status":"completed"}
            else:
                with self.lock:self.state={"status":"failed"}
        except (OSError,subprocess.SubprocessError):
            with self.lock:self.state={"status":"failed"}
        finally:
            os.close(master)
            if proc.poll() is None:
                try:os.killpg(proc.pid,signal.SIGKILL)
                except ProcessLookupError:pass
                proc.wait()
    def cancel(self):
        with self.lock:
            if self.proc and self.proc.poll() is None:
                try:os.killpg(self.proc.pid,signal.SIGTERM)
                except ProcessLookupError:pass
    def snapshot(self):
        with self.lock:return dict(self.state)
