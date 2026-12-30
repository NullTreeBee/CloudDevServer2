#!/usr/bin/env python3
"""Build a signed UI release for a separately managed RSA signing key."""
import argparse
import base64
import json
import subprocess
import tempfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
parser=argparse.ArgumentParser()
parser.add_argument("--key",required=True,help="External RSA private key PEM (never commit)")
parser.add_argument("--version",required=True)
parser.add_argument("--output",required=True)
args=parser.parse_args()
files={"/":"index.html","/app.js":"app.js","/style.css":"style.css",
       "/manifest.webmanifest":"manifest.webmanifest","/sw.js":"sw.js"}
package={"schema":1,"api_version":1,"version":args.version,
         "assets":{path:(ROOT/"controller"/name).read_text() for path,name in files.items()}}
data=json.dumps(package,sort_keys=True,separators=(",",":")).encode()
with tempfile.TemporaryDirectory() as temp:
    path=Path(temp)/"payload.json";path.write_bytes(data)
    signature=subprocess.check_output(["openssl","dgst","-sha256","-sign",args.key,str(path)])
result={"payload":base64.b64encode(data).decode(),"signature":base64.b64encode(signature).decode()}
Path(args.output).write_text(json.dumps(result,separators=(",",":")))
print("Signed controller shell release")
