"""Serve an installable PWA with no credentials or private data in assets."""
import json
import os


def serve(event, context):
    path = event.get("rawPath", "/")
    if path == "/config.json":
        content = json.dumps({"clientId": os.environ["CLIENT_ID"],
                              "authOrigin": os.environ["AUTH_ORIGIN"],
                              "installation": os.environ["INSTALLATION"],
                              "builtinVersion":globals().get("BUILD_RELEASE")})
        mime = "application/json"
    else:
        assets = STATIC_ASSETS
        recovery = path == "/recovery" or path.startswith("/recovery/")
        if recovery:
            path = path.removeprefix("/recovery") or "/"
        else:
            try:
                import boto3
                from clouddev.releases import from_env, FILES
                releases=from_env(boto3,os.environ)
                requested=(event.get("queryStringParameters") or {}).get("release")
                if requested and path != "/":
                    digest=requested
                    package=releases.load(digest)
                else:
                    digest,package=releases.current()
                if package:
                    assets={name:[FILES[name],content] for name,content in package["assets"].items()}
                    if path=="/":
                        # Pin dependencies to the verified release during the page load.
                        html=assets["/"][1]
                        for filename in ("app.js","style.css","manifest.webmanifest"):
                            html=html.replace('"/'+filename+'"','"/'+filename+'?release='+digest+'"')
                        assets["/"]=[FILES["/"],html]
            except Exception:
                assets=STATIC_ASSETS
        if recovery and path=="/":
            html=STATIC_ASSETS["/"][1]
            for filename in ("app.js","style.css","manifest.webmanifest"):
                html=html.replace('"/'+filename+'"','"/recovery/'+filename+'"')
            assets={**STATIC_ASSETS,"/":[STATIC_ASSETS["/"][0],html]}
        if path not in assets:
            return {"statusCode": 404, "body": "Not found"}
        mime, content = assets[path]
    return {"statusCode": 200, "headers": {
        "Content-Type": mime, "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
        "X-Frame-Options": "DENY",
        "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; connect-src 'self' " + os.environ["AUTH_ORIGIN"] +
            "; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
    }, "body": content}
