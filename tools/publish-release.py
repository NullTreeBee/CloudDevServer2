#!/usr/bin/env python3
"""Build immutable GitHub Release assets and a repository-pinned installer.

Run in GitHub Actions or locally; no signing keys are required.
No AWS APIs, keys or credentials are needed. This prepares assets; nothing is uploaded.
"""
import argparse
import base64
import hashlib
import io
import zipfile
import json
import sys
from pathlib import Path
import build

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from clouddev.releases import validate_release, canonical, DEFAULT_REPOSITORY, DEFAULT_REPOSITORY_ID

def zip_component(component,version=None):
    template=build.template(release_version=version)["Resources"]
    source=template[component.title()+"Function"]["Properties"]["Code"]["ZipFile"]
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,"w",compression=zipfile.ZIP_DEFLATED,compresslevel=9) as bundle:
        info=zipfile.ZipInfo("index.py",(2020,1,1,0,0,0))
        info.compress_type=zipfile.ZIP_DEFLATED
        bundle.writestr(info,source)
    return stream.getvalue()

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
            payload={**common,"schema":2,"component":component,"code":base64.b64encode(zip_component(component,common["version"])).decode()}
        elif component in {"opencode","code-server","codex"}:
            payload={**common,"schema":3,"component":component,"tool_version":item["tool_version"],"sha256":item["sha256"]}
        elif component=="infrastructure":
            payload={**common,"schema":4,"settings":item["settings"]}
        else:raise ValueError("Unknown release component")
        data=canonical(payload)
        digest=hashlib.sha256(data).hexdigest()
        yield {"digest":digest,"component":component,"version":common["version"],"summary":summary},data

def build_release(manifest,output,repository=DEFAULT_REPOSITORY,repository_id=DEFAULT_REPOSITORY_ID):
    artifacts=list(packages(manifest))
    catalog=canonical({"schema":5,"api_version":1,"version":manifest["version"],"entries":[entry for entry,_ in artifacts]})
    output.mkdir(parents=True,exist_ok=True)
    if any(output.iterdir()):raise ValueError("Use a fresh release output directory")
    for name,data in [(entry["digest"]+".json",data) for entry,data in artifacts]+[("catalog.json",catalog)]:
        validate_release(json.loads(data))
        (output/name).write_bytes(data)
    (output/"clouddev2-bootstrap.json").write_bytes(canonical(build.template(repository,repository_id,manifest["version"])))
    return [entry for entry,_ in artifacts]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    source=parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--manifest",type=Path)
    source.add_argument("--version",help="Build controller, API and runner for this semantic version")
    parser.add_argument("--output",type=Path,default=ROOT/"dist"/"github-release")
    parser.add_argument("--repository",default=DEFAULT_REPOSITORY)
    parser.add_argument("--repository-id",type=int,default=DEFAULT_REPOSITORY_ID)
    args=parser.parse_args()
    manifest=json.loads(args.manifest.read_text()) if args.manifest else {
        "version":args.version,"releases":[{"component":name,"summary":"CloudDevServer2 "+args.version+" "+name}
                    for name in ("controller","api","runner")]}
    import re
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+",str(manifest.get("version"))):
        parser.error("Release version must be semantic x.y.z")
    entries=build_release(manifest,args.output,args.repository,args.repository_id)
    print(json.dumps(entries,indent=2))
    print("Prepared assets and installer. Publish as an immutable GitHub Release; no AWS calls.")

if __name__=="__main__":main()
