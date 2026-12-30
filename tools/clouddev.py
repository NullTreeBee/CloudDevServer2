#!/usr/bin/env python3
"""Optional same-API CLI. Never stores an AWS key or Cognito password."""
import argparse
import getpass
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path


def http(url, data=None, headers=None):
    request=urllib.request.Request(url,data=None if data is None else json.dumps(data).encode(),
        headers={"Content-Type":"application/json",**(headers or {})})
    try:
        with urllib.request.urlopen(request,timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        try: message=json.load(exc).get("error","Request rejected")
        except Exception: message="Request rejected"
        raise SystemExit(f"HTTP {exc.code}: {message}") from None


def login(endpoint, token_file):
    url=urllib.parse.urlsplit(endpoint)
    match=re.fullmatch(r"[a-z0-9]+\.execute-api\.([a-z0-9-]+)\.amazonaws\.com",url.hostname or "")
    if not match: raise SystemExit("Login requires the AWS controller URL")
    client=http(endpoint+"/config.json")["clientId"]
    issuer="https://cognito-idp."+match.group(1)+".amazonaws.com/"
    username=input("Cognito email: ").strip()
    password=getpass.getpass("Cognito password: ")
    headers={"Content-Type":"application/x-amz-json-1.1"}
    result=http(issuer,{"AuthFlow":"USER_PASSWORD_AUTH","ClientId":client,
        "AuthParameters":{"USERNAME":username,"PASSWORD":password}},
        {**headers,"X-Amz-Target":"AWSCognitoIdentityProviderService.InitiateAuth"})
    del password
    if result.get("ChallengeName")=="SOFTWARE_TOKEN_MFA":
        result=http(issuer,{"ClientId":client,"ChallengeName":"SOFTWARE_TOKEN_MFA","Session":result["Session"],
            "ChallengeResponses":{"USERNAME":username,"SOFTWARE_TOKEN_MFA_CODE":getpass.getpass("Authenticator code: ")}},
            {**headers,"X-Amz-Target":"AWSCognitoIdentityProviderService.RespondToAuthChallenge"})
    token=result.get("AuthenticationResult",{}).get("AccessToken")
    if not token: raise SystemExit("Complete first-time enrollment in the phone controller.")
    # Refuse symlinks and never change permissions on an existing file.
    fd=os.open(token_file,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,"w") as out: out.write(token+"\n")
    print("Short-lived token stored; delete it after use.")


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--endpoint",required=True)
    parser.add_argument("--token-file",type=Path)
    parser.add_argument("--recovery",action="store_true",help="Use immutable management API")
    sub=parser.add_subparsers(dest="command",required=True)
    sub.add_parser("login")
    sub.add_parser("status")
    sub.add_parser("usage")
    sub.add_parser("stop-now")
    sub.add_parser("pair-tailscale")
    sub.add_parser("diagnose")
    for name in ("install","start","stop","backup","destroy-workspace","rollback-controller"):
        sub.add_parser(name)
    configure=sub.add_parser("configure");configure.add_argument("file",type=Path)
    restore=sub.add_parser("restore");restore.add_argument("snapshot")
    delete_backup=sub.add_parser("delete-backup");delete_backup.add_argument("snapshot")
    delete_volume=sub.add_parser("delete-retained-volume");delete_volume.add_argument("volume")
    rollback=sub.add_parser("rollback-backend");rollback.add_argument("component",choices=["api","runner"])
    approve=sub.add_parser("approve");approve.add_argument("id");approve.add_argument("digest");approve.add_argument("--confirm",action="store_true")
    cancel=sub.add_parser("cancel");cancel.add_argument("id")
    release=sub.add_parser("update-controller",aliases=["import-release"]);release.add_argument("file",type=Path)
    args=parser.parse_args();endpoint=args.endpoint.rstrip("/")
    parsed=urllib.parse.urlsplit(endpoint)
    if parsed.scheme!="https" or not re.fullmatch(r"[a-z0-9]+\.execute-api\.[a-z0-9-]+\.amazonaws\.com",parsed.hostname or "") or parsed.port not in (None,443) or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path:
        raise SystemExit("Use the controller HTTPS origin")
    if args.command=="login":
        if not args.token_file: raise SystemExit("--token-file required")
        if args.token_file.exists(): raise SystemExit("Remove the old token file first")
        return login(endpoint,args.token_file)
    if args.token_file:
        if args.token_file.is_symlink() or args.token_file.stat().st_mode&0o077:
            raise SystemExit("Token file must be private (0600) and not a symlink")
        token=args.token_file.read_text().strip()
    else:
        token=os.environ.get("CLOUDDEV_ACCESS_TOKEN","")
    if not token:raise SystemExit("Login or set CLOUDDEV_ACCESS_TOKEN")
    url=endpoint+("/api/recovery/" if args.recovery else "/api/")
    head={"Authorization":"Bearer "+token}
    if args.command in {"status","usage"}:result=http(url+args.command,headers=head)
    elif args.command=="stop-now":result=http(url+"stop-now",{},head)
    elif args.command=="pair-tailscale":result=http(url+"pair",{"id":str(uuid.uuid4()),"key":getpass.getpass("One-use Tailscale key: ")},head)
    elif args.command=="approve":result=http(url+"approve",{"id":args.id,"digest":args.digest,"confirm":args.confirm},head)
    elif args.command=="cancel":result=http(url+"cancel",{"id":args.id},head)
    elif args.command in {"update-controller","import-release"}:result=http(url+"release",{"id":str(uuid.uuid4()),"bundle":json.loads(args.file.read_text())},head)
    else:
        data={"id":str(uuid.uuid4()),"action":args.command}
        if args.command=="configure":data["config"]=json.loads(args.file.read_text())
        if args.command in {"restore","delete-backup"}:data["snapshot_id"]=args.snapshot
        if args.command=="delete-retained-volume":data["volume_id"]=args.volume
        if args.command=="rollback-backend":data["component"]=args.component
        result=http(url+"jobs",data,head)
    print(json.dumps(result,indent=2))


if __name__=="__main__":main()
