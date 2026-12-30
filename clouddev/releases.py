"""Signed controller-shell release format.

A trusted publisher's RSA-3072+ public modulus is pinned at installation.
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


def validate_release(bundle, public_modulus):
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
        if set(package)!={"schema","version","api_version","component","tool_version","sha256"} or package["component"] not in {"opencode","code-server"}:
            raise ValueError("Unknown workspace tool")
        if not isinstance(package["tool_version"],str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+",package["tool_version"]):
            raise ValueError("Invalid tool version")
        if not isinstance(package["sha256"],str) or not re.fullmatch(r"[0-9a-f]{64}",package["sha256"]):
            raise ValueError("Invalid artifact checksum")
    else:
        raise ValueError("Unknown release schema")
    return hashlib.sha256(data).hexdigest(),package


class ReleaseStore:
    def __init__(self, client, bucket, modulus):
        self.client,self.bucket,self.modulus=client,bucket,modulus

    def stage(self,bundle):
        digest,package=validate_release(bundle,self.modulus)
        body=json.dumps(bundle,separators=(",",":")).encode()
        # Key is content-addressed. A later read verifies the signature and hash again.
        self.client.put_object(Bucket=self.bucket,Key="releases/"+digest+".json",Body=body,
                               ContentType="application/json",ServerSideEncryption="AES256")
        result={"digest":digest,"version":package["version"]}
        if package["schema"]==2:
            result.update(component=package["component"])
        elif package["schema"]==3:
            result.update(tool=package["component"],tool_version=package["tool_version"])
        return result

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
