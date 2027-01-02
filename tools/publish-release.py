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
import os
import sys
from pathlib import Path
import build

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from clouddev.releases import validate_release, canonical, DEFAULT_REPOSITORY, DEFAULT_REPOSITORY_ID, GitHubReleaseSource, component_of

def zip_component(component,version=None):
    template=build.template(release_version=version)["Resources"]
    source=template[component.title()+"Function"]["Properties"]["Code"]["ZipFile"]
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,"w",compression=zipfile.ZIP_DEFLATED,compresslevel=9) as bundle:
        info=zipfile.ZipInfo("index.py",(2020,1,1,0,0,0))
        info.compress_type=zipfile.ZIP_DEFLATED
        bundle.writestr(info,source)
    return stream.getvalue()

def component_payload(item, version):
    component=item["component"]
    common={"version":version,"api_version":1}
    if component=="controller":
        names={"/":"index.html","/app.js":"app.js","/style.css":"style.css","/manifest.webmanifest":"manifest.webmanifest","/sw.js":"sw.js"}
        return {**common,"schema":1,"assets":{path:(ROOT/"controller"/name).read_text() for path,name in names.items()}}
    if component in {"api","runner"}:
        return {**common,"schema":2,"component":component,"code":base64.b64encode(zip_component(component,version)).decode()}
    if component in {"opencode","code-server","codex"}:
        return {**common,"schema":3,"component":component,"tool_version":item["tool_version"],"sha256":item["sha256"]}
    if component=="infrastructure":
        return {**common,"schema":4,"settings":item["settings"]}
    raise ValueError("Unknown release component")


def previous_packages(source, components, requested_version):
    """Only reuse bytes from a verified, older immutable GitHub release.

    A missing/invalid previous release is an optimisation miss, never a reason
    to publish unverified packages or omit a component from the new catalogue.
    """
    def version_tuple(v):return tuple(map(int,v.split(".")))
    version,assets=source.latest()
    if version_tuple(version)>=version_tuple(requested_version):
        return {}
    _,catalog=validate_release(source.bundle(assets,"catalog.json"))
    if catalog["schema"]!=5 or catalog["version"]!=version:
        raise ValueError("Previous catalogue does not match its immutable tag")
    result={}
    for component in components:
        options=[entry for entry in catalog["entries"] if entry["component"]==component]
        if not options:continue
        entry=max(options,key=lambda e:version_tuple(e["version"]))
        if version_tuple(entry["version"])>version_tuple(version):
            raise ValueError("Previous component version exceeds its release")
        digest,payload=validate_release(source.bundle(assets,entry["digest"]+".json"))
        if digest!=entry["digest"] or component_of(payload)!=component or payload["version"]!=entry["version"]:
            raise ValueError("Previous package does not match its catalogue")
        result[component]=payload
    return result


def packages(manifest, previous=None):
    if set(manifest)!={"version","releases"} or not isinstance(manifest["releases"],list) or not 1<=len(manifest["releases"])<=30:
        raise ValueError("Provide a complete catalogue manifest with 1–30 releases")
    previous=previous or {}
    for item in manifest["releases"]:
        component=item["component"]
        version=item.get("version",manifest["version"])
        payload=None
        old=previous.get(component)
        # Compare the *entire* candidate package with the previous package,
        # built using its original version. This excludes the version-only
        # change without trying to guess which source files affect a backend.
        # A compression/build change can cause a safe false-positive rebuild.
        if old and "version" not in item:
            old_version=old["version"]
            if tuple(map(int,old_version.split(".")))<tuple(map(int,version.split("."))):
                candidate=component_payload(item,old_version)
                if candidate==old:
                    payload=candidate
        if payload is None:
            payload=component_payload(item,version)
        data=canonical(payload)
        digest=hashlib.sha256(data).hexdigest()
        summary=item["summary"] if payload["version"]==version else ("Unchanged "+component+" "+payload["version"])
        yield {"digest":digest,"component":component,"version":payload["version"],"summary":summary},data


def build_release(manifest,output,repository=DEFAULT_REPOSITORY,repository_id=DEFAULT_REPOSITORY_ID,previous=None):
    artifacts=list(packages(manifest,previous))
    catalog=canonical({"schema":5,"api_version":1,"version":manifest["version"],"entries":[entry for entry,_ in artifacts]})
    output.mkdir(parents=True,exist_ok=True)
    if any(output.iterdir()):raise ValueError("Use a fresh release output directory")
    for name,data in [(entry["digest"]+".json",data) for entry,data in artifacts]+[("catalog.json",catalog)]:
        validate_release(json.loads(data))
        (output/name).write_bytes(data)
    # Fresh installs must report the same real per-component versions as the
    # catalogue, including a carried-forward controller/API/runner.
    versions={entry["component"]:entry["version"] for entry,_ in artifacts if entry["component"] in {"controller","api","runner"}}
    (output/"clouddev2-bootstrap.json").write_bytes(canonical(build.template(repository,repository_id,manifest["version"],versions)))
    return [entry for entry,_ in artifacts]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    source=parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--manifest",type=Path)
    source.add_argument("--version",help="Build controller, API and runner for this semantic version")
    parser.add_argument("--output",type=Path,default=ROOT/"dist"/"github-release")
    parser.add_argument("--repository",default=DEFAULT_REPOSITORY)
    parser.add_argument("--repository-id",type=int,default=DEFAULT_REPOSITORY_ID)
    parser.add_argument("--reuse-unchanged",action="store_true",help="Reuse verified unchanged packages from the latest immutable release")
    args=parser.parse_args()
    manifest=json.loads(args.manifest.read_text()) if args.manifest else {
        "version":args.version,"releases":[{"component":name,"summary":"Dev Workshop "+args.version+" "+name}
                    for name in ("controller","api","runner")]}
    import re
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+",str(manifest.get("version"))):
        parser.error("Release version must be semantic x.y.z")
    previous={}
    if args.reuse_unchanged:
        try:
            source=GitHubReleaseSource(args.repository,lambda:os.environ.get("GH_TOKEN"),repository_id=args.repository_id)
            previous=previous_packages(source,{item["component"] for item in manifest["releases"]},manifest["version"])
        except (ValueError,KeyError,TypeError,OSError):
            # First release, unavailable GitHub or invalid old package: build
            # everything from current reviewed source (never reuse bad bytes).
            print("No verified previous release available; building all components.")
    entries=build_release(manifest,args.output,args.repository,args.repository_id,previous)
    print(json.dumps(entries,indent=2))
    print("Prepared assets and installer. Publish as an immutable GitHub Release; no AWS calls.")

if __name__=="__main__":main()
