"""Read available model IDs from fixed provider catalog APIs. No inference."""
import http.client
import json
import re
import sys
from pathlib import Path

def discover(provider,region):
    if not effective(read_policy())["managed_ai"]:raise ValueError("Managed AI disabled in feature policy")
    data=json.loads(Path("/etc/clouddev2-ai/gateway.json").read_text())
    if provider not in data["config"]["providers"]:raise ValueError("Provider not configured")
    if provider=="bedrock":
        import boto3
        client=boto3.client("bedrock",region_name=region)
        items=[m["modelId"] for m in client.list_foundation_models().get("modelSummaries",[]) if "TEXT" in m.get("outputModalities",[])]
        for page in client.get_paginator("list_inference_profiles").paginate(typeEquals="SYSTEM_DEFINED"):
            items.extend(p["inferenceProfileId"] for p in page.get("inferenceProfileSummaries",[]) if p.get("status")=="ACTIVE")
    else:
        key=data["keys"][provider]
        endpoints={"gemini":("generativelanguage.googleapis.com","/v1beta/models?pageSize=100"),
                   "openai":("api.openai.com","/v1/models"),"anthropic":("api.anthropic.com","/v1/models?limit=100"),
                   "openrouter":("openrouter.ai","/api/v1/models"),"mistral":("api.mistral.ai","/v1/models"),"deepseek":("api.deepseek.com","/v1/models")}
        host,path=endpoints[provider]
        headers={"Authorization":"Bearer "+key}
        if provider=="gemini":headers={"x-goog-api-key":key}
        if provider=="anthropic":headers={"x-api-key":key,"anthropic-version":"2023-06-01"}
        connection=http.client.HTTPSConnection(host,timeout=20)
        try:
            connection.request("GET",path,headers=headers);response=connection.getresponse()
            if response.status!=200:raise ValueError("Catalogue request failed")
            result=json.loads(response.read(4*1024*1024))
            if provider=="gemini":
                items=[m["name"].removeprefix("models/") for m in result.get("models",[]) if "generateContent" in m.get("supportedGenerationMethods",[])]
            else:items=[m["id"] for m in result.get("data",[]) if isinstance(m,dict) and "id" in m]
        finally:connection.close()
    return sorted({m for m in items if isinstance(m,str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/+-]{0,190}",m)})[:80]

if __name__=="__main__":
    try:print(json.dumps(discover(*sys.argv[1:]),separators=(",",":")))
    except Exception:
        print("Model catalogue unavailable; verify provider credentials",file=sys.stderr)
        sys.exit(1)
