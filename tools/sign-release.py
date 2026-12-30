#!/usr/bin/env python3
"""Create a signed, offline-importable release. Keep publisher key external."""
import argparse
import base64
import io
import json
import re
import subprocess
import tempfile
import zipfile
from pathlib import Path
import build

def zip_component(component):
    template=build.template()["Resources"]
    source=template[component.title()+"Function"]["Properties"]["Code"]["ZipFile"]
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,"w",compression=zipfile.ZIP_DEFLATED,compresslevel=9) as bundle:
        info=zipfile.ZipInfo("index.py",(2020,1,1,0,0,0))
        info.compress_type=zipfile.ZIP_DEFLATED
        bundle.writestr(info,source)
    return stream.getvalue()

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--key",required=True)
    parser.add_argument("--version",required=True)
    parser.add_argument("--component",required=True,choices=["api","runner","opencode","code-server","codex"])
    parser.add_argument("--tool-version")
    parser.add_argument("--sha256",help="Verified upstream Linux x64 archive SHA-256 (tool releases)")
    parser.add_argument("--output",required=True)
    args=parser.parse_args()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+",args.version):
        parser.error("Expected semantic release version")
    if args.component in {"api","runner"}:
        payload={"schema":2,"version":args.version,"api_version":1,"component":args.component,
                 "code":base64.b64encode(zip_component(args.component)).decode()}
    else:
        if not args.tool_version or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+",args.tool_version) or not args.sha256 or not re.fullmatch(r"[0-9a-f]{64}",args.sha256):
            parser.error("Tool requires exact version and verified lowercase SHA-256")
        payload={"schema":3,"version":args.version,"api_version":1,"component":args.component,
                 "tool_version":args.tool_version,"sha256":args.sha256}
    data=json.dumps(payload,sort_keys=True,separators=(",",":")).encode()
    with tempfile.TemporaryDirectory() as temp:
        path=Path(temp)/"payload";path.write_bytes(data)
        signature=subprocess.check_output(["openssl","dgst","-sha256","-sign",args.key,str(path)])
    bundle={"payload":base64.b64encode(data).decode(),"signature":base64.b64encode(signature).decode()}
    if len(data)>180000 or len(json.dumps(bundle))>250000:
        parser.error("Release exceeds controller import limits")
    Path(args.output).write_text(json.dumps(bundle,separators=(",",":")))
    print("Signed "+args.component+" release")

if __name__=="__main__":main()
