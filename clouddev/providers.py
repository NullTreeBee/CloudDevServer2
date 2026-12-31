"""Public provider settings and managed OpenCode V2 config. Never store credentials."""
import re
import copy

PROVIDERS={"bedrock":"Amazon Bedrock","gemini":"Google Gemini","openai":"OpenAI",
           "anthropic":"Anthropic","openrouter":"OpenRouter","mistral":"Mistral","deepseek":"DeepSeek"}
ALLOWANCE_FIELDS={"daily_reserved_tokens","monthly_reserved_tokens"}
MODEL_PATTERN=r"[A-Za-z0-9][A-Za-z0-9._:/+-]{0,190}"

def initial():
    return {"providers":{},"default":None,"concurrency":2,"rpm":30,"tpm":120000}

def validate(value):
    if not isinstance(value,dict) or set(value)!={"providers","default","concurrency","rpm","tpm"}:
        raise ValueError("Invalid AI configuration")
    for name,low,high in (("concurrency",1,16),("rpm",1,600),("tpm",1000,10000000)):
        if type(value[name]) is not int or not low<=value[name]<=high:
            raise ValueError("Invalid AI rate limit")
    if not isinstance(value["providers"],dict) or len(value["providers"])>len(PROVIDERS):
        raise ValueError("Invalid providers")
    for name,settings in value["providers"].items():
        if name not in PROVIDERS or not isinstance(settings,dict) or not {"models","context","output"}<=set(settings)<=({"models","context","output"}|ALLOWANCE_FIELDS):
            raise ValueError("Unsupported provider")
        for field in ALLOWANCE_FIELDS:
            if field in settings and (type(settings[field]) is not int or not 0<=settings[field]<=10**9):
                raise ValueError("Invalid AI token allowance")
        models=settings["models"]
        if not isinstance(models,list) or not 0<=len(models)<=12 or any(not isinstance(m,str) or not re.fullmatch(MODEL_PATTERN,m) for m in models) or len(set(models))!=len(models):
            raise ValueError("Enter valid, unique model IDs")
        if not all(type(settings[k]) is int for k in ("context","output")) or not 1024<=settings["context"]<=4000000 or not 1<=settings["output"]<=min(200000,settings["context"]):
            raise ValueError("Invalid model context or output limit")
    default=value["default"]
    if default is not None:
        if not isinstance(default,str) or "/" not in default:
            raise ValueError("Invalid default model")
        name,model=default.split("/",1)
        if name not in value["providers"] or model not in value["providers"][name]["models"]:
            raise ValueError("Select a configured default model")
    return copy.deepcopy(value)

def proposal(previous, config, rotate, has_key):
    previous=validate(previous);config=validate(config)
    if type(has_key) is not bool or (rotate is not None and (rotate not in PROVIDERS or rotate=="bedrock" or rotate not in config["providers"])):
        raise ValueError("Invalid provider credential change")
    if has_key!=(rotate is not None):
        raise ValueError("Enter a key only for the selected external provider")
    added=set(config["providers"])-set(previous["providers"])-{"bedrock"}
    if added and added!={rotate}:
        raise ValueError("Connect one external provider at a time with its API key")
    # Older controllers do not know the allowance fields. Never silently
    # clear a saved limit merely because their form omitted it.
    for name,item in config["providers"].items():
        for field in ALLOWANCE_FIELDS:
            if field not in item and field in previous["providers"].get(name,{}):
                item[field]=previous["providers"][name][field]
    return {"config":config,"rotate":rotate}

def managed_config(settings):
    settings=validate(settings)
    config={"$schema":"https://opencode.ai/config.json","autoupdate":False,"providers":{}}
    for name,item in settings["providers"].items():
        if not item["models"]:continue
        # No provider credentials in OpenCode, even in process environment.
        config["providers"]["clouddev-"+name]={"name":PROVIDERS[name]+" (CloudDev)",
            "package":"@opencode/ai/providers/openai-compatible",
            "settings":{"baseURL":"http://127.0.0.1:8091/"+name+"/v1","apiKey":"clouddev-local"},
            "models":{m:{"modelID":m,"name":m,"capabilities":{"tools":True,"input":["text"],"output":["text"]},
                         "limit":{"context":item["context"],"output":item["output"]}} for m in item["models"]}}
    if settings["default"]:
        config["model"]="clouddev-"+settings["default"]
    return config
