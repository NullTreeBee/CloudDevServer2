"""Git operations for an authenticated developer; no shell or arbitrary remote protocols."""
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

MAX_OUTPUT = 256 * 1024
BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./-]{0,119}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")


def run(argv, cwd, timeout=120):
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0",
           "GIT_SSH_COMMAND": "ssh -o BatchMode=yes -o StrictHostKeyChecking=yes"}
    # Drain output without storing arbitrary amounts of repository/remote output.
    import selectors
    import signal
    import time
    p = subprocess.Popen(["git", "-c", "core.hooksPath=/dev/null", "-c",
                          "protocol.file.allow=never", "-c", "protocol.ext.allow=never",
                          "-c", "core.fsmonitor=false", "--no-pager", *argv],
                         cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, start_new_session=True)
    data=bytearray();truncated=False;deadline=time.monotonic()+timeout
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(p.stdout,selectors.EVENT_READ)
            while True:
                remaining=deadline-time.monotonic()
                if remaining<=0 or not selector.select(remaining):raise subprocess.TimeoutExpired(argv,timeout)
                chunk=os.read(p.stdout.fileno(),65536)
                if not chunk:break
                space=MAX_OUTPUT-len(data)
                if len(chunk)>space:truncated=True
                if space>0:data.extend(chunk[:space])
        p.wait(timeout=max(0.1,deadline-time.monotonic()))
    except subprocess.TimeoutExpired:
        try: os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError: pass
        p.wait()
        raise ValueError("Git operation timed out")
    finally:p.stdout.close()
    result=data.decode("utf-8","replace")+("\n[Output truncated]" if truncated else "")
    if p.returncode:raise ValueError(result.strip()[:3000] or "Git operation failed")
    return result


def remote_url(value):
    if not isinstance(value, str) or len(value)>2048 or any(c.isspace() or ord(c)<32 for c in value):
        raise ValueError("Enter an HTTPS or SSH Git remote")
    if re.fullmatch(r"[A-Za-z0-9_.-]+@[A-Za-z0-9.-]+:[A-Za-z0-9_./-]+", value):
        return value
    u = urlsplit(value)
    if (u.scheme not in {"https", "ssh"} or not u.hostname or u.password or
        u.query or u.fragment or not u.path or (u.scheme=="https" and u.username)):
        raise ValueError("Use an HTTPS or SSH remote without embedded credentials")
    return value


class Projects:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.worktrees = self.root / ".clouddev-worktrees"

    def path(self, relative, repo=True):
        if not isinstance(relative,str) or not relative or len(relative)>500:
            raise ValueError("Choose a project")
        path = self.root
        for part in relative.split("/"):
            if part in {"", ".", "..", ".git"} or "\\" in part or "\x00" in part:
                raise ValueError("Invalid project path")
            path = path / part
            if path.is_symlink():
                raise ValueError("Symlinked projects are not supported")
        if not path.is_dir() or not path.resolve().is_relative_to(self.root):
            raise ValueError("Project not found")
        if repo and ((path/".git").is_symlink() or not (path/".git").exists() or Path(run(["rev-parse","--show-toplevel"],path,10).strip()).resolve()!=path):
            raise ValueError("Not a Git project")
        return path

    def relative(self, path):
        return str(path.relative_to(self.root))

    def list(self):
        found = []
        # Discover nested repos and managed worktrees, without traversing large source trees.
        queue = [(self.root,0)]
        scanned = 0
        while queue and len(found)<100 and scanned<1000:
            path, depth = queue.pop(0)
            scanned += 1
            if path!=self.root and (path/".git").exists():
                try: found.append(self.status(self.relative(path), detailed=False))
                except (OSError, ValueError): pass
                continue
            if depth>=4: continue
            try:
                for child in sorted(path.iterdir())[:500]:
                    if child.is_dir() and not child.is_symlink() and (not child.name.startswith(".") or child==self.worktrees) and child.name not in {"node_modules","vendor","bin","obj","venv"}:
                        queue.append((child,depth+1))
            except OSError: pass
        return found

    def status(self, relative, detailed=True):
        p = self.path(relative)
        raw = run(["status","--porcelain=v1","--branch","-z","--untracked-files=normal"], p,15)
        records = raw.split("\0"); branch = records[0].removeprefix("## ")
        row = {"path":relative,"branch":branch,"dirty":any(records[1:]),"worktree":relative.startswith(".clouddev-worktrees/")}
        if detailed:
            row["changes"] = [x for x in records[1:] if x][:500]
            row["branches"] = run(["for-each-ref","--format=%(refname:short)","refs/heads"],p,10).splitlines()[:200]
            row["diff"] = run(["diff","--no-ext-diff","--no-textconv","HEAD","--"],p,20) if self.has_head(p) else run(["diff","--cached","--no-ext-diff","--no-textconv","--"],p,20)
            if row["worktree"]:
                # The oldest retained HEAD reflog entry is the worktree checkout.
                # If expired, fall back to the ordinary working diff rather than inventing a base.
                try:
                    base=run(["reflog","--format=%H","HEAD"],p,10).splitlines()[-1]
                    if re.fullmatch(r"[0-9a-f]{40,64}",base):
                        row["branch_diff"]=run(["diff","--no-ext-diff","--no-textconv",base,"--"],p,20)
                except (ValueError,IndexError):pass
            row["recent"] = run(["log","-10","--oneline","--no-color"],p,10) if self.has_head(p) else ""
        return row

    @staticmethod
    def has_head(p):
        try: run(["rev-parse","--verify","HEAD"],p,10); return True
        except ValueError: return False

    def clone(self, url, name):
        remote_url(url)
        if not isinstance(name,str) or not NAME.fullmatch(name) or name in {".",".."}:
            raise ValueError("Enter a project folder name")
        dest=self.root/name
        if dest.exists() or dest.is_symlink(): raise ValueError("Project folder already exists")
        run(["clone","--",url,str(dest)],self.root,180)
        return self.relative(dest)

    def branch(self, value, p):
        if not isinstance(value,str) or not BRANCH.fullmatch(value) or value=="HEAD":
            raise ValueError("Enter a valid branch name")
        run(["check-ref-format","--branch",value],p,10)
        return value

    def create_worktree(self, relative, branch):
        p=self.path(relative); branch=self.branch(branch,p)
        if not self.has_head(p): raise ValueError("Make an initial commit first")
        if self.worktrees.is_symlink(): raise ValueError("Invalid worktree directory")
        self.worktrees.mkdir(mode=0o700,exist_ok=True)
        import uuid
        dest=self.worktrees/(p.name[:35]+"-"+uuid.uuid4().hex[:10])
        run(["worktree","add","-b",branch,str(dest),"HEAD"],p)
        return self.relative(dest)

    def remove_worktree(self, relative):
        p=self.path(relative)
        if p.parent!=self.worktrees: raise ValueError("Only managed worktrees may be removed")
        if self.status(relative,False)["dirty"]: raise ValueError("Commit or preserve changes before removing")
        # Do not delete the branch or bypass Git's cleanliness checks.
        run(["worktree","remove",str(p)],p)

    def action(self, relative, action, data):
        p=self.path(relative)
        if action=="fetch": return run(["fetch","--prune","origin"],p)
        if action=="pull": return run(["pull","--ff-only","origin"],p)
        if action=="push": return run(["push","-u","origin","HEAD"],p)
        if action in {"switch","branch"}:
            if self.status(relative,False)["dirty"]: raise ValueError("Commit changes before switching branches")
            branch=self.branch(data.get("branch"),p)
            return run(["switch",*(["-c"] if action=="branch" else []),branch],p)
        if action=="commit":
            message=data.get("message")
            if not isinstance(message,str) or not message.strip() or len(message)>3000: raise ValueError("Enter a commit message")
            # Staging is explicit and separate. Never automatically stage or push.
            return run(["commit","-m",message],p)
        if action in {"stage","unstage"}:
            paths=data.get("paths")
            if not isinstance(paths,list) or not 1<=len(paths)<=100 or any(not isinstance(x,str) or not x or len(x)>500 or x.startswith("/") or "\x00" in x or any(y in {"","..",".git"} for y in x.split("/")) for x in paths):
                raise ValueError("Select valid relative files")
            return run(["--literal-pathspecs",*(["add","--"] if action=="stage" else ["restore","--staged","--"]),*paths],p)
        raise ValueError("Unknown Git operation")
