"""Immutable GitHub release packages and a private content-addressed staging cache.

The installer pins the repository identity. GitHub HTTPS release metadata and
asset SHA-256 digests establish provenance; only selected catalogue assets can
be staged. Workers verify the approved digest again without GitHub credentials.
Packages cannot change IAM, networking or recovery/updater functions.
"""
import base64
import hashlib
import json
import re
import urllib.request

FILES = {"/": "text/html; charset=utf-8", "/app.js": "text/javascript; charset=utf-8",
         "/style.css": "text/css; charset=utf-8", "/manifest.webmanifest": "application/manifest+json",
         "/sw.js": "text/javascript; charset=utf-8"}
MAX_BYTES = 180000
DEFAULT_REPOSITORY = "NullTreeBee/CloudDevServer2"
DEFAULT_REPOSITORY_ID = 1518455212


def canonical(package):
    return json.dumps(package,sort_keys=True,separators=(",",":"),allow_nan=False).encode()


class GitHubRedirect(urllib.request.HTTPRedirectHandler):
    """GitHub asset redirects use signed URLs; never forward the token."""
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        from urllib.parse import urlsplit
        url=urlsplit(newurl)
        if url.scheme!="https" or url.username or url.password or url.port not in (None,443) or url.hostname not in {
            "api.github.com","github.com","objects.githubusercontent.com","release-assets.githubusercontent.com"}:
            raise ValueError("Unexpected GitHub asset redirect")
        redirected=super().redirect_request(req,fp,code,msg,headers,newurl)
        if redirected is not None:redirected.remove_header("Authorization")
        return redirected


class GitHubReleaseSource:
    """Read immutable release assets from the one installer-pinned repository.

    Only API requests to GitHub carry the read-only credential. A bounded
    download is verified against the API's asset digest before it can enter
    the private S3 staging bucket.
    """
    def __init__(self,repository,token_reader=lambda:None,opener=None,repository_id=DEFAULT_REPOSITORY_ID):
        if not isinstance(repository,str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}",repository):
            raise ValueError("Invalid release repository")
        if type(repository_id) is not int or repository_id<=0:raise ValueError("Invalid release repository ID")
        self.repository_id=repository_id
        self.repository=repository
        self.token_reader=token_reader
        if opener is None:
            import urllib.request
            opener=urllib.request.build_opener(GitHubRedirect())
        self.opener=opener

    def request(self,path,limit,accept="application/vnd.github+json",token=None):
        import urllib.request
        import urllib.error
        if not isinstance(path,str) or not re.fullmatch(r"(?:|/releases/latest|/releases/assets/[0-9]+)",path):
            raise ValueError("Invalid GitHub resource")
        headers={"Accept":accept,"User-Agent":"CloudDevServer2-Releases","X-GitHub-Api-Version":"2026-03-10"}
        credential= self.token_reader() if token is None else token
        if credential:headers["Authorization"]="Bearer "+credential
        req=urllib.request.Request("https://api.github.com/repos/"+self.repository+path,headers=headers)
        try:
            with self.opener.open(req,timeout=8) as response:
                data=response.read(limit+1)
        except (urllib.error.URLError,TimeoutError,OSError):
            raise ValueError("GitHub release unavailable or access denied; check repository access") from None
        if len(data)>limit:raise ValueError("GitHub response too large")
        return data

    def check_access(self,token=None):
        details=json.loads(self.request("",100000,token=token))
        if not isinstance(details,dict) or details.get("full_name","").lower()!=self.repository.lower() or details.get("id")!=self.repository_id:
            raise ValueError("GitHub token cannot read the release repository")

    def latest(self):
        self.check_access()
        release=json.loads(self.request("/releases/latest",300000))
        if not isinstance(release,dict) or release.get("immutable") is not True or release.get("draft") or release.get("prerelease"):
            raise ValueError("No stable immutable GitHub release available")
        if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+",str(release.get("tag_name"))):
            raise ValueError("Invalid GitHub release tag")
        assets={}
        for asset in release.get("assets",[]):
            name=asset.get("name") if isinstance(asset,dict) else None
            if not isinstance(name,str) or not re.fullmatch(r"(?:catalog|[0-9a-f]{64})\.json",name):
                continue
            if name in assets or type(asset.get("id")) is not int or asset["id"]<=0 or type(asset.get("size")) is not int or not 1<=asset["size"]<=MAX_BYTES or not re.fullmatch(r"sha256:[0-9a-f]{64}",str(asset.get("digest"))):
                raise ValueError("Invalid GitHub release asset")
            assets[name]=asset
        return release["tag_name"][1:],assets

    def bundle(self,assets,name):
        asset=assets.get(name)
        if not asset:raise ValueError("Package missing from GitHub release")
        data=self.request("/releases/assets/"+str(asset["id"]),MAX_BYTES,accept="application/octet-stream")
        if len(data)!=asset["size"] or "sha256:"+hashlib.sha256(data).hexdigest()!=asset["digest"]:
            raise ValueError("GitHub asset content changed")
        return json.loads(data)


def from_env(boto3,env,github=False):
    source=None
    if github and env.get("RELEASE_REPO"):
        # A release operation reads one repository credential snapshot. In the
        # public-repository case this also caches ParameterNotFound, avoiding
        # several unnecessary SSM calls per catalogue/bulk update. from_env is
        # instantiated per API invocation; nothing is cached across requests.
        missing=object()
        credential=missing
        def token():
            nonlocal credential
            if credential is missing:
                try:
                    credential=boto3.client("ssm").get_parameter(Name=release_token_name(env["INSTALLATION"]),WithDecryption=True)["Parameter"]["Value"]
                except Exception as exc:
                    if getattr(exc,"response",{}).get("Error",{}).get("Code")!="ParameterNotFound":raise
                    credential=None
            return credential
        source=GitHubReleaseSource(env["RELEASE_REPO"],token,repository_id=int(env["RELEASE_REPO_ID"]))
    return ReleaseStore(boto3.client("s3"),env["RELEASE_BUCKET"],source)


def release_token_name(installation):
    if not isinstance(installation,str) or not re.fullmatch(r"[a-z0-9-]{1,64}",installation):
        raise ValueError("Invalid installation")
    return f"/clouddev2/{installation}/releases/github-token"

def metadata(digest,package):
    result={"digest":digest,"version":package["version"]}
    if package["schema"]==2:result["component"]=package["component"]
    elif package["schema"]==3:result.update(tool=package["component"],tool_version=package["tool_version"])
    elif package["schema"]==4:result["infrastructure"]=package["settings"]
    elif package["schema"]!=1:raise ValueError("Not an installable release")
    return result

def component_of(package):
    return {1:"controller",2:package.get("component"),3:package.get("component"),4:"infrastructure"}.get(package["schema"])

def validate_infrastructure(settings):
    if not isinstance(settings,dict) or set(settings)!={"log_retention_days","api_rate","api_burst"}:
        raise ValueError("Invalid infrastructure settings")
    if settings["log_retention_days"] not in {7,14,30,60,90,180} or type(settings["log_retention_days"]) is not int:
        raise ValueError("Invalid log retention")
    if type(settings["api_rate"]) is not int or type(settings["api_burst"]) is not int or not 1<=settings["api_rate"]<=100 or not settings["api_rate"]<=settings["api_burst"]<=200:
        raise ValueError("Invalid API throttle")
    return settings


def validate_release(package):
    if not isinstance(package,dict):
        raise ValueError("Invalid release package")
    data=canonical(package)
    if len(data)>MAX_BYTES:
        raise ValueError("Release package too large")
    if not isinstance(package,dict) or package.get("api_version")!=1 or type(package.get("api_version")) is not int:
        raise ValueError("Incompatible release")
    if not isinstance(package.get("version"),str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+",package["version"]):
        raise ValueError("Invalid release version")
    if type(package.get("schema")) is not int:
        raise ValueError("Invalid release schema")
    if package["schema"]==1:
        if set(package)!={"schema","version","api_version","assets"}:
            raise ValueError("Invalid controller package")
        if not isinstance(package["assets"],dict) or set(package["assets"])!=set(FILES):
            raise ValueError("Incomplete controller assets")
        if not all(isinstance(value,str) and len(value.encode())<=MAX_BYTES for value in package["assets"].values()):
            raise ValueError("Invalid controller assets")
    elif package["schema"]==2:
        if set(package)!={"schema","version","api_version","component","code"} or package["component"] not in {"api","runner"}:
            raise ValueError("Unknown backend component")
        code=base64.b64decode(package["code"],validate=True)
        if not code.startswith(b"PK\x03\x04") or len(code)>120000:
            raise ValueError("Invalid Lambda artifact")
    elif package["schema"]==3:
        if set(package)!={"schema","version","api_version","component","tool_version","sha256"} or package["component"] not in {"opencode","code-server","codex"}:
            raise ValueError("Unknown workspace tool")
        if not isinstance(package["tool_version"],str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+",package["tool_version"]):
            raise ValueError("Invalid tool version")
        if not isinstance(package["sha256"],str) or not re.fullmatch(r"[0-9a-f]{64}",package["sha256"]):
            raise ValueError("Invalid artifact checksum")
    elif package["schema"]==4:
        if set(package)!={"schema","version","api_version","settings"}:raise ValueError("Invalid infrastructure release")
        validate_infrastructure(package["settings"])
    elif package["schema"]==5:
        if set(package)!={"schema","version","api_version","entries"} or not isinstance(package["entries"],list) or len(package["entries"])>30:
            raise ValueError("Invalid release catalogue")
        found=set()
        for entry in package["entries"]:
            if not isinstance(entry,dict) or set(entry)!={"digest","component","version","summary"} or entry["component"] not in {"controller","api","runner","opencode","code-server","codex","infrastructure"} or not isinstance(entry["digest"],str) or not re.fullmatch(r"[0-9a-f]{64}",entry["digest"]) or not isinstance(entry["version"],str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+",entry["version"]) or not isinstance(entry["summary"],str) or len(entry["summary"])>500 or entry["digest"] in found:
                raise ValueError("Invalid release catalogue entry")
            found.add(entry["digest"])
    else:
        raise ValueError("Unknown release schema")
    return hashlib.sha256(data).hexdigest(),package


class ReleaseStore:
    def __init__(self, client, bucket, source=None):
        self.client,self.bucket,self.source=client,bucket,source

    def _catalog(self):
        if self.source is None:raise ValueError("GitHub release source unavailable")
        version,assets=self.source.latest()
        _,package=validate_release(self.source.bundle(assets,"catalog.json"))
        if package["schema"]!=5 or package["version"]!=version:
            raise ValueError("Release catalogue does not match its GitHub tag")
        return package["entries"],assets

    def catalog(self):
        entries,_=self._catalog()
        return entries

    def listed(self,digest):
        entries,assets=self._catalog()
        return self._listed(entries,assets,digest)

    def listed_many(self,digests):
        # Single immutable catalogue snapshot, bounded concurrency; queue state
        # is written only once every selected package verifies successfully.
        from concurrent.futures import ThreadPoolExecutor
        entries,assets=self._catalog()
        with ThreadPoolExecutor(max_workers=min(3,len(digests))) as pool:
            return list(pool.map(lambda digest:self._listed(entries,assets,digest),digests))

    def _listed(self,entries,assets,digest):
        entry=next((e for e in entries if e["digest"]==digest),None)
        if entry is None:raise ValueError("Release no longer in the immutable catalogue")
        bundle=self.source.bundle(assets,digest+".json")
        found,package=validate_release(bundle)
        if found!=digest or component_of(package)!=entry["component"] or package["version"]!=entry["version"]:
            raise ValueError("Release does not match catalogue")
        # Only catalogue-selected, GitHub-verified bytes enter the private cache.
        # The caller cannot upload package bytes or choose a download URL.
        self.client.put_object(Bucket=self.bucket,Key="releases/"+digest+".json",
                               Body=canonical(package),ContentType="application/json",
                               ServerSideEncryption="AES256")
        return metadata(digest,package)

    def load(self,digest):
        if not isinstance(digest,str) or not re.fullmatch(r"[0-9a-f]{64}",digest):
            raise ValueError("Invalid release reference")
        obj=self.client.get_object(Bucket=self.bucket,Key="releases/"+digest+".json")
        data=obj["Body"].read(MAX_BYTES+1)
        if len(data)>MAX_BYTES or hashlib.sha256(data).hexdigest()!=digest:
            raise ValueError("Release content changed")
        bundle=json.loads(data)
        found,package=validate_release(bundle)
        if found!=digest:
            raise ValueError("Release content changed")
        return package

    def activate(self,digest):
        # Revalidate immediately before pointer switch. S3 object PUT is atomic.
        if digest!="builtin":
            if self.load(digest)["schema"]!=1:
                raise ValueError("Not a controller release")
        self.client.put_object(Bucket=self.bucket,Key="current.json",
            Body=json.dumps({"digest":digest}).encode(),ContentType="application/json",
            ServerSideEncryption="AES256")

    def current(self):
        try:
            obj=self.client.get_object(Bucket=self.bucket,Key="current.json")
        except Exception as exc:
            if getattr(exc,"response",{}).get("Error",{}).get("Code") in {"NoSuchKey","404","NotFound"}:
                return "builtin",None
            raise
        pointer=json.loads(obj["Body"].read(4096))
        digest=pointer["digest"]
        if digest=="builtin":
            return digest,None
        package=self.load(digest)
        if package["schema"]!=1:
            raise ValueError("Not a controller release")
        return digest,package
