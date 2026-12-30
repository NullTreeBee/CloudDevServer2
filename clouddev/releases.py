"""Signed controller-shell release format.

A trusted publisher's RSA-3072+ public modulus is pinned at installation.
No user-supplied URL, zip extraction, executable command or private key is
accepted. Signature is strict RSASSA-PKCS1-v1_5 with SHA-256 (RFC 8017).
This only updates the browser shell, not Lambda or IAM code.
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
    if not isinstance(package,dict) or set(package)!={"schema","version","api_version","assets"}:
        raise ValueError("Invalid release payload")
    if type(package["schema"]) is not int or package["schema"]!=1 or type(package["api_version"]) is not int or package["api_version"]!=1:
        raise ValueError("Incompatible release")
    if not isinstance(package["version"],str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+",package["version"]):
        raise ValueError("Invalid release version")
    if not isinstance(package["assets"],dict) or set(package["assets"])!=set(FILES):
        raise ValueError("Incomplete controller assets")
    if not all(isinstance(value,str) and len(value.encode())<=MAX_BYTES for value in package["assets"].values()):
        raise ValueError("Invalid controller assets")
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
        return {"digest":digest,"version":package["version"]}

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
            self.load(digest)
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
        return (digest,None) if digest=="builtin" else (digest,self.load(digest))
