"""Signed controller-shell release format.

An installation-specific KMS RSA signing key supplies the trusted public modulus.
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

FILES = {"/": "text/html; charset=utf-8", "/app.js": "text/javascript; charset=utf-8",
         "/style.css": "text/css; charset=utf-8", "/manifest.webmanifest": "application/manifest+json",
         "/sw.js": "text/javascript; charset=utf-8"}
MAX_BYTES = 180000
SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")


# Strict minimal DER reader for KMS GetPublicKey SubjectPublicKeyInfo (RSA).
# Reject unexpected algorithm, exponent, trailing bytes and modulus length.
_PUBLIC_KEYS={}
def kms_modulus(client,key):
    if key in _PUBLIC_KEYS:return _PUBLIC_KEYS[key]
    result=client.get_public_key(KeyId=key)
    if result.get("KeyUsage")!="SIGN_VERIFY" or result.get("KeySpec") not in {"RSA_3072","RSA_4096"} or "RSASSA_PKCS1_V1_5_SHA_256" not in result.get("SigningAlgorithms",[]):
        raise ValueError("Unexpected signing key")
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
    outer,end=tlv(result["PublicKey"],0,0x30)
    if end!=len(result["PublicKey"]):raise ValueError("Invalid key envelope")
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
    value=format(n,"x");_PUBLIC_KEYS[key]=value
    return value

def from_env(boto3,env):
    return ReleaseStore(boto3.client("s3"),env["RELEASE_BUCKET"],lambda:kms_modulus(boto3.client("kms"),env["RELEASE_KEY"]))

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
    if not isinstance(public_modulus,str) or not re.fullmatch(r"[0-9a-f]{768,1024}", public_modulus):
        raise ValueError("Release signing key not configured")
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
    def __init__(self, client, bucket, modulus):
        self.client,self.bucket,self.modulus=client,bucket,modulus

    def stage(self,bundle):
        digest,package=validate_release(bundle,self.modulus)
        result=metadata(digest,package)
        body=json.dumps(bundle,separators=(",",":")).encode()
        # Key is content-addressed. A later read verifies the signature and hash again.
        self.client.put_object(Bucket=self.bucket,Key="releases/"+digest+".json",Body=body,
                               ContentType="application/json",ServerSideEncryption="AES256")
        return result

    def catalog(self):
        try:
            obj=self.client.get_object(Bucket=self.bucket,Key="catalog.json")
        except Exception as exc:
            if getattr(exc,"response",{}).get("Error",{}).get("Code") in {"NoSuchKey","404","NotFound"}:
                return []
            raise
        _,package=validate_release(json.loads(obj["Body"].read(MAX_BYTES*2)),self.modulus)
        if package["schema"]!=5:raise ValueError("Not a signed release catalogue")
        return package["entries"]

    def listed(self,digest):
        entry=next((e for e in self.catalog() if e["digest"]==digest),None)
        if entry is None:raise ValueError("Release no longer in the signed catalogue")
        package=self.load(digest)
        if component_of(package)!=entry["component"] or package["version"]!=entry["version"]:
            raise ValueError("Release does not match catalogue")
        return metadata(digest,package)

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
