#!/usr/bin/env python3
"""Build and publish an explicit complete, signed release catalogue using AWS KMS.

Run only in an authorized publisher environment, never the development host.
The manifest lists all catalogue entries to publish; no release is activated.
"""
import argparse
import base64
import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path
import build

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from clouddev.releases import FILES, validate_release, kms_modulus

spec=importlib.util.spec_from_file_location("sign_release",ROOT/"tools/sign-release.py")
sign_release=importlib.util.module_from_spec(spec);spec.loader.exec_module(sign_release)

def canonical(obj):
    return json.dumps(obj,sort_keys=True,separators=(",",":")).encode()

def packages(manifest):
    if set(manifest)!={"version","releases"} or not isinstance(manifest["releases"],list) or not 1<=len(manifest["releases"])<=30:
        raise ValueError("Provide a complete catalogue manifest with 1–30 releases")
    for item in manifest["releases"]:
        component=item["component"]
        common={"version":item.get("version",manifest["version"]),"api_version":1}
        summary=item["summary"]
        if component=="controller":
            names={"/":"index.html","/app.js":"app.js","/style.css":"style.css","/manifest.webmanifest":"manifest.webmanifest","/sw.js":"sw.js"}
            payload={**common,"schema":1,"assets":{path:(ROOT/"controller"/name).read_text() for path,name in names.items()}}
        elif component in {"api","runner"}:
            payload={**common,"schema":2,"component":component,"code":base64.b64encode(sign_release.zip_component(component)).decode()}
        elif component in {"opencode","code-server","codex"}:
            payload={**common,"schema":3,"component":component,"tool_version":item["tool_version"],"sha256":item["sha256"]}
        elif component=="infrastructure":
            payload={**common,"schema":4,"settings":item["settings"]}
        else:raise ValueError("Unknown release component")
        data=canonical(payload)
        digest=hashlib.sha256(data).hexdigest()
        yield {"digest":digest,"component":component,"version":common["version"],"summary":summary},data

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest",required=True,type=Path)
    parser.add_argument("--region")
    parser.add_argument("--bucket")
    parser.add_argument("--key")
    parser.add_argument("--publish",action="store_true",help="Replace the private signed catalogue after uploading all packages")
    args=parser.parse_args()
    manifest=json.loads(args.manifest.read_text())
    artifacts=list(packages(manifest))
    catalog=canonical({"schema":5,"api_version":1,"version":manifest["version"],"entries":[entry for entry,_ in artifacts]})
    print(json.dumps([e for e,_ in artifacts],indent=2))
    if not args.publish:
        print("Dry run: no AWS calls or signatures. Supply --publish and the installation outputs to publish.")
        return
    if not all((args.region,args.bucket,args.key)):parser.error("--publish requires --region, --bucket and --key")
    def aws(*params):
        return subprocess.check_output(["aws","--region",args.region,"--no-cli-pager",*params])
    class Key:
        def get_public_key(self,KeyId):
            result=json.loads(aws("kms","get-public-key","--key-id",KeyId,"--output","json"))
            result["PublicKey"]=base64.b64decode(result["PublicKey"])
            return result
    modulus=kms_modulus(Key(),args.key)
    with tempfile.TemporaryDirectory() as temp:
        digest_file=Path(temp)/"digest";bundle_file=Path(temp)/"bundle.json"
        signed=[]
        for name,data in [("releases/"+entry["digest"]+".json",data) for entry,data in artifacts]+[("catalog.json",catalog)]:
            digest_file.write_bytes(hashlib.sha256(data).digest())
            signature=aws("kms","sign","--key-id",args.key,"--message","fileb://"+str(digest_file),"--message-type","DIGEST","--signing-algorithm","RSASSA_PKCS1_V1_5_SHA_256","--query","Signature","--output","text").decode().strip()
            bundle={"payload":base64.b64encode(data).decode(),"signature":signature}
            validate_release(bundle,modulus)
            signed.append((name,canonical(bundle)))
        # Validate every package before publishing; catalogue last, never current.json.
        for name,data in signed:
            bundle_file.write_bytes(data)
            aws("s3api","put-object","--bucket",args.bucket,"--key",name,"--body",str(bundle_file),"--content-type","application/json","--server-side-encryption","AES256")
    print("Published signed catalogue. Review and approve individual releases in Maintenance.")

if __name__=="__main__":main()
