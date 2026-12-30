"""Signed controller-shell release format.

A reviewed installer pins the publisher's RSA public modulus. Private keys
never enter the installed AWS account.
No user-supplied URL, zip extraction, executable command or private key is
accepted. Signature is strict RSASSA-PKCS1-v1_5 with SHA-256 (RFC 8017).
Packages can update the browser shell or one pre-authorized backend component.
No package changes IAM, networking or the recovery/updater functions.
"""
import base64
import hashlib
import hmac
import json
import re
import urllib.request

FILES = {"/": "text/html; charset=utf-8", "/app.js": "text/javascript; charset=utf-8",
         "/style.css": "text/css; charset=utf-8", "/manifest.webmanifest": "application/manifest+json",
         "/sw.js": "text/javascript; charset=utf-8"}
MAX_BYTES = 180000
SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")


# Strict minimal DER reader for a publisher SubjectPublicKeyInfo (RSA).
# Reject unexpected algorithm, exponent, trailing bytes and modulus length.
def rsa_modulus(der):
    def tlv(data,offset,tag):
        if offset+2>len(data) or data[offset]!=tag:raise ValueError("Invalid public key")
        length=data[offset+1];offset+=2
        if length&128:
            count=length&127
            if not 1<=count<=4 or offset+count>len(data):raise ValueError("Invalid DER length")
            length=int.from_bytes(data[offset:offset+count],"big");offset+=count
        end=offset+length
        if end>len(data):raise ValueError("Truncated public key")
        return data[offset:end],end
    outer,end=tlv(der,0,0x30)
    if end!=len(der):raise ValueError("Invalid key envelope")
    algo,offset=tlv(outer,0,0x30)
    if algo!=bytes.fromhex("06092a864886f70d0101010500"):raise ValueError("Not an RSA key")
    bits,end=tlv(outer,offset,0x03)
    if end!=len(outer) or bits[:1]!=b"\x00":raise ValueError("Invalid RSA bit string")
    rsa,end=tlv(bits,1,0x30)
    if end!=len(bits):raise ValueError("Invalid RSA key")
    n,offset=tlv(rsa,0,0x02);e,end=tlv(rsa,offset,0x02)
    if end!=len(rsa) or int.from_bytes(e,"big")!=65537:raise ValueError("Unexpected RSA exponent")
    n=int.from_bytes(n,"big")
    if n.bit_length() not in {3072,4096}:raise ValueError("Unexpected key size")
    return format(n,"x")

def publisher_modulus(value):
    if not isinstance(value,str) or not re.fullmatch(r"[0-9a-f]{768,1024}",value):
        raise ValueError("Publisher key is not configured; install a reviewed signed-release installer")
    n=int(value,16)
    if n.bit_length() not in {3072,4096} or n%2==0:
        raise ValueError("Invalid publisher public key")
    return value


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
    download is verified against the API's asset digest and the independent
    publisher signature before it can enter the private S3 staging bucket.
    """
    def __init__(self,repository,token_reader=lambda:None,opener=None):
        if not isinstance(repository,str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}",repository):
            raise ValueError("Invalid release repository")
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

    def check_access(self,token):
        details=json.loads(self.request("",100000,token=token))
        if not isinstance(details,dict) or details.get("full_name","").lower()!=self.repository.lower():
            raise ValueError("GitHub token cannot read the release repository")

    def latest(self):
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
            if name in assets or type(asset.get("id")) is not int or asset["id"]<=0 or type(asset.get("size")) is not int or not 1<=asset["size"]<=MAX_BYTES*2 or not re.fullmatch(r"sha256:[0-9a-f]{64}",str(asset.get("digest"))):
                raise ValueError("Invalid GitHub release asset")
            assets[name]=asset
        return release["tag_name"][1:],assets

    def bundle(self,assets,name):
        asset=assets.get(name)
        if not asset:raise ValueError("Signed package missing from GitHub release")
        data=self.request("/releases/assets/"+str(asset["id"]),MAX_BYTES*2,accept="application/octet-stream")
        if len(data)!=asset["size"] or "sha256:"+hashlib.sha256(data).hexdigest()!=asset["digest"]:
            raise ValueError("GitHub asset content changed")
        return json.loads(data)


def from_env(boto3,env,github=False):
    source=None
    if github and env.get("RELEASE_REPO"):
        def token():
            try:
                return boto3.client("ssm").get_parameter(Name=release_token_name(env["INSTALLATION"]),WithDecryption=True)["Parameter"]["Value"]
            except Exception as exc:
                if getattr(exc,"response",{}).get("Error",{}).get("Code")=="ParameterNotFound":return None
                raise
        source=GitHubReleaseSource(env["RELEASE_REPO"],token)
    return ReleaseStore(boto3.client("s3"),env["RELEASE_BUCKET"],env.get("RELEASE_MODULUS",""),source)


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


def validate_release(bundle, public_modulus):
    if callable(public_modulus):public_modulus=public_modulus()
    public_modulus=publisher_modulus(public_modulus)
    if not isinstance(bundle,dict) or set(bundle)!={"payload","signature"}:
        raise ValueError("Invalid release package")
    try:
        data=base64.b64decode(bundle["payload"],validate=True)
        signature=base64.b64decode(bundle["signature"],validate=True)
    except (ValueError,TypeError):
        raise ValueError("Invalid release encoding") from None
    if len(data)>MAX_BYTES:
        raise ValueError("Release package too large")
    n=int(public_modulus,16)
    k=(n.bit_length()+7)//8
    if n.bit_length()<3072 or n%2==0 or len(signature)!=k:
        raise ValueError("Invalid release signature")
    number=int.from_bytes(signature,"big")
    if number>=n:
        raise ValueError("Invalid release signature")
    actual=pow(number,65537,n).to_bytes(k,"big")
    digest_info=SHA256_PREFIX+hashlib.sha256(data).digest()
    expected=b"\x00\x01"+b"\xff"*(k-len(digest_info)-3)+b"\x00"+digest_info
    if not hmac.compare_digest(actual,expected):
        raise ValueError("Invalid release signature")
    try:
        package=json.loads(data)
    except (ValueError,UnicodeError):
        raise ValueError("Invalid release payload") from None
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
    def __init__(self, client, bucket, modulus, source=None):
        self.client,self.bucket,self.modulus,self.source=client,bucket,modulus,source

    def stage(self,bundle):
        digest,package=validate_release(bundle,self.modulus)
        result=metadata(digest,package)
        body=json.dumps(bundle,separators=(",",":")).encode()
        # Key is content-addressed. A later read verifies the signature and hash again.
        self.client.put_object(Bucket=self.bucket,Key="releases/"+digest+".json",Body=body,
                               ContentType="application/json",ServerSideEncryption="AES256")
        return result

    def _catalog(self):
        publisher_modulus(self.modulus)
        if self.source is None:raise ValueError("GitHub release source unavailable")
        version,assets=self.source.latest()
        _,package=validate_release(self.source.bundle(assets,"catalog.json"),self.modulus)
        if package["schema"]!=5 or package["version"]!=version:
            raise ValueError("Signed release catalogue does not match its GitHub tag")
        return package["entries"],assets

    def catalog(self):
        entries,_=self._catalog()
        return entries

    def listed(self,digest):
        entries,assets=self._catalog()
        entry=next((e for e in entries if e["digest"]==digest),None)
        if entry is None:raise ValueError("Release no longer in the signed catalogue")
        bundle=self.source.bundle(assets,digest+".json")
        found,package=validate_release(bundle,self.modulus)
        if found!=digest or component_of(package)!=entry["component"] or package["version"]!=entry["version"]:
            raise ValueError("Release does not match catalogue")
        # Only the chosen signed package enters S3. Every subsequent worker
        # read verifies its digest and publisher signature independently.
        return self.stage(bundle)

    def load(self,digest):
        if not isinstance(digest,str) or not re.fullmatch(r"[0-9a-f]{64}",digest):
            raise ValueError("Invalid release reference")
        obj=self.client.get_object(Bucket=self.bucket,Key="releases/"+digest+".json")
        bundle=json.loads(obj["Body"].read(MAX_BYTES*2))
        found,package=validate_release(bundle,self.modulus)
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
