#!/usr/bin/env python3
"""Build signed, immutable GitHub Release assets and a pinned public-key installer.

Run in an authorized publisher environment, never the development host.
No AWS APIs, keys or credentials are needed. This prepares assets; nothing is uploaded.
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
from clouddev.releases import FILES, validate_release, rsa_modulus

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

def build_release(manifest,key,output,repository):
    artifacts=list(packages(manifest))
    catalog=canonical({"schema":5,"api_version":1,"version":manifest["version"],"entries":[entry for entry,_ in artifacts]})
    modulus=rsa_modulus(subprocess.check_output(["openssl","pkey","-in",str(key),"-pubout","-outform","DER"]))
    output.mkdir(parents=True,exist_ok=True)
    if any(output.iterdir()):raise ValueError("Use a fresh release output directory")
    # Sign with the externally provisioned publisher identity. Never store the
    # private key in the checkout, installer, staged objects or release assets.
    for name,data in [(entry["digest"]+".json",data) for entry,data in artifacts]+[("catalog.json",catalog)]:
        signature=subprocess.check_output(["openssl","dgst","-sha256","-sign",str(key)],input=data)
        bundle={"payload":base64.b64encode(data).decode(),"signature":base64.b64encode(signature).decode()}
        validate_release(bundle,modulus)
        (output/name).write_bytes(canonical(bundle))
    (output/"clouddev2-bootstrap.json").write_bytes(canonical(build.template(modulus,repository)))
    return [entry for entry,_ in artifacts]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    source=parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--manifest",type=Path)
    source.add_argument("--version",help="Build controller, API and runner for this semantic version")
    parser.add_argument("--key",type=Path,help="External RSA publisher private PEM")
    parser.add_argument("--output",type=Path,default=ROOT/"dist"/"github-release")
    parser.add_argument("--repository",default="NullTreeBee/CloudDevServer2")
    args=parser.parse_args()
    manifest=json.loads(args.manifest.read_text()) if args.manifest else {
        "version":args.version,"releases":[{"component":name,"summary":"CloudDevServer2 "+args.version+" "+name}
                    for name in ("controller","api","runner")]}
    import re
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+",str(manifest.get("version"))):
        parser.error("Release version must be semantic x.y.z")
    artifacts=list(packages(manifest))
    print(json.dumps([e for e,_ in artifacts],indent=2))
    if not args.key:
        print("Dry run: supply the external publisher key to prepare locally signed GitHub Release assets.")
        return
    build_release(manifest,args.key,args.output,args.repository)
    print("Prepared signed assets and installer. Publish as an immutable GitHub Release; no AWS calls.")

if __name__=="__main__":main()
