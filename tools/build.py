#!/usr/bin/env python3
"""Generate a self-contained AWS CloudFormation installer; no AWS/network calls."""
import base64
import gzip
import hashlib
import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
sys.path.insert(0,str(ROOT))


AMI="{{resolve:ssm:/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id}}"
def installation_id():
    return {"Fn::Select":[0,{"Fn::Split":["-",{"Fn::Select":[2,{"Fn::Split":["/",{"Ref":"AWS::StackId"}]}]}]}]}
def ref(v):
    if v=="InstallationId":return installation_id()
    if v=="Ami":return AMI
    return {"Ref":v}
def get(v, attr): return {"Fn::GetAtt": [v, attr]}
def sub(v):
    variables={}
    if "${InstallationId}" in v:variables["InstallationId"]=installation_id()
    if "${Ami}" in v:variables["Ami"]=AMI
    return {"Fn::Sub":[v,variables] if variables else v}
def iff(condition, yes, no): return {"Fn::If": [condition, yes, no]}
def resource(kind, props, **extra): return {"Type": kind, "Properties": props, **extra}
def arn(service, suffix): return sub("arn:${AWS::Partition}:" + service + ":${AWS::Region}:${AWS::AccountId}:" + suffix)
def policy(action, resource="*", condition=None):
    out = {"Effect": "Allow", "Action": action, "Resource": resource}
    if condition: out["Condition"] = condition
    return out


def role(service, statements, managed=None):
    props = {"AssumeRolePolicyDocument": {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Principal": {"Service": service}, "Action": "sts:AssumeRole"}]},
        "Policies": [{"PolicyName": "CloudDevPermissions", "PolicyDocument": {
            "Version": "2012-10-17", "Statement": statements}}]}
    if managed: props["ManagedPolicyArns"] = managed
    return resource("AWS::IAM::Role", props)


def pack_json(value):
    """Use a platform-independent gzip header (mtime=0, OS=255).

    gzip.compress(mtime=0) emitted zlib's OS byte on Python 3.11–3.12,
    while newer Python uses 255. GzipFile gives the same header on both.
    """
    output=io.BytesIO()
    with gzip.GzipFile(fileobj=output,mode="wb",mtime=0) as stream:
        stream.write(json.dumps(value).encode())
    return base64.b64encode(output.getvalue()).decode()


def bundle(modules, entry, extras=None):
    """Only build-time repository sources. No dynamic loading of untrusted code."""
    sources = {name: (ROOT / "clouddev" / (name + ".py")).read_text() for name in modules}
    payload = pack_json(sources)
    constants = pack_json(extras or {})
    return (
        "import base64,gzip,json,sys,types\n"
        f"_sources=json.loads(gzip.decompress(base64.b64decode({payload!r})))\n"
        f"_extras=json.loads(gzip.decompress(base64.b64decode({constants!r})))\n"
        "_package=types.ModuleType('clouddev');_package.__path__=[];sys.modules['clouddev']=_package\n"
        "for _name,_source in _sources.items():\n"
        "    _module=types.ModuleType('clouddev.'+_name);sys.modules[_module.__name__]=_module;setattr(_package,_name,_module)\n"
        "    _module.__dict__.update(_extras);exec(compile(_source,_name+'.py','exec'),_module.__dict__)\n"
        f"handler=getattr(sys.modules['clouddev.{entry[0]}'],{entry[1]!r})\n")


def lambda_fn(name, code, role_name, env, timeout=30, concurrency=None):
    props = {"FunctionName": sub("clouddev2-${InstallationId}-" + name), "Runtime": "python3.12",
             "Handler": "index.handler", "Code": {"ZipFile": code}, "Role": get(role_name, "Arn"),
             "Timeout": timeout, "MemorySize": 256, "Environment": {"Variables": env}}
    if concurrency is not None: props["ReservedConcurrentExecutions"] = concurrency
    # These two scheduled functions run every minute. Keep warnings, errors and
    # application-level logs but omit routine successful system invocation logs.
    if name in {"runner","updater"}:
        props["LoggingConfig"]={"LogFormat":"JSON","SystemLogLevel":"WARN","ApplicationLogLevel":"INFO"}
    return resource("AWS::Lambda::Function", props)


def template(release_repo="NullTreeBee/CloudDevServer2",release_repo_id=1518455212,release_version=None,component_versions=None):
    component_versions=component_versions or {}
    from clouddev.releases import GitHubReleaseSource
    GitHubReleaseSource(release_repo,repository_id=release_repo_id)
    r = {}
    parameters = {
        "AdminEmail": {"Type": "String", "AllowedPattern": "[^\\s@]+@[^\\s@]+\\.[^\\s@]+", "Description": "Cognito invitation and cost alerts"},
        "AllowBedrock": {"Type": "String", "AllowedValues": ["true", "false"], "Default": "true",
                     "Description": "Authorize Bedrock model inference only; no calls until a model is configured."},
    }
    tag = {"Key": "CloudDevServer2", "Value": ref("InstallationId")}
    common_tags = [tag, {"Key": "Name", "Value": sub("clouddev2-${InstallationId}")}]
    # Preserve real installations on deletion/replacement, but roll back newly
    # provisioned resources if the operation that created them fails.
    retain = {"DeletionPolicy": "RetainExceptOnCreate", "UpdateReplacePolicy": "Retain"}
    r["State"] = resource("AWS::DynamoDB::Table", {
        "BillingMode": "PAY_PER_REQUEST", "AttributeDefinitions": [{"AttributeName": "pk", "AttributeType": "S"}],
        "KeySchema": [{"AttributeName": "pk", "KeyType": "HASH"}],
        "PointInTimeRecoverySpecification": {"PointInTimeRecoveryEnabled": True},
        "SSESpecification": {"SSEEnabled": True}, "Tags": common_tags}, **retain)
    r["Releases"] = resource("AWS::S3::Bucket", {"PublicAccessBlockConfiguration":{
        "BlockPublicAcls":True,"BlockPublicPolicy":True,"IgnorePublicAcls":True,"RestrictPublicBuckets":True},
        "BucketEncryption":{"ServerSideEncryptionConfiguration":[{"ServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"}}]},
        "VersioningConfiguration":{"Status":"Enabled"},"LifecycleConfiguration":{"Rules":[{"Id":"ExpireOldCatalogueVersions","Status":"Enabled","Prefix":"catalog.json","NoncurrentVersionExpiration":{"NoncurrentDays":90}}]},"Tags":common_tags},**retain)
    r["ReleasesPolicy"] = resource("AWS::S3::BucketPolicy", {"Bucket":ref("Releases"),"PolicyDocument":{"Version":"2012-10-17",
        "Statement":[{"Effect":"Deny","Principal":"*","Action":"s3:*","Resource":[get("Releases","Arn"),sub("${Releases.Arn}/*")],
                      "Condition":{"Bool":{"aws:SecureTransport":"false"}}}]}})
    r["Vpc"] = resource("AWS::EC2::VPC", {"CidrBlock": "10.78.0.0/24", "EnableDnsSupport": True,
        "EnableDnsHostnames": True, "Tags": common_tags})
    r["Subnet"] = resource("AWS::EC2::Subnet", {"VpcId": ref("Vpc"), "CidrBlock": "10.78.0.0/26",
        "AvailabilityZone": {"Fn::Select": [0, {"Fn::GetAZs": ""}]}, "MapPublicIpOnLaunch": True, "Tags": common_tags})
    r["Gateway"] = resource("AWS::EC2::InternetGateway", {"Tags": common_tags})
    r["GatewayAttachment"] = resource("AWS::EC2::VPCGatewayAttachment", {"VpcId": ref("Vpc"), "InternetGatewayId": ref("Gateway")})
    r["RouteTable"] = resource("AWS::EC2::RouteTable", {"VpcId": ref("Vpc"), "Tags": common_tags})
    r["DefaultRoute"] = resource("AWS::EC2::Route", {"RouteTableId": ref("RouteTable"), "DestinationCidrBlock": "0.0.0.0/0",
        "GatewayId": ref("Gateway")}, DependsOn="GatewayAttachment")
    r["SubnetRoute"] = resource("AWS::EC2::SubnetRouteTableAssociation", {"RouteTableId": ref("RouteTable"), "SubnetId": ref("Subnet")})
    r["SecurityGroup"] = resource("AWS::EC2::SecurityGroup", {"GroupDescription": "CloudDevServer2 outbound only",
        "VpcId": ref("Vpc"), "SecurityGroupEgress": [{"IpProtocol": "-1", "CidrIp": "0.0.0.0/0"}], "Tags": common_tags})
    r["WorkspaceDisk"] = resource("AWS::EC2::Volume", {"AvailabilityZone": get("Subnet", "AvailabilityZone"), "Size": 40,
        "VolumeType": "gp3", "Encrypted": True, "Tags": common_tags}, **retain)
    # Infra and controller survive deleting a workspace instance. Keep role separation.
    profile_scope = sub("arn:${AWS::Partition}:bedrock:${AWS::Region}:${AWS::AccountId}:inference-profile/*")
    regional_model = sub("arn:${AWS::Partition}:bedrock:${AWS::Region}::foundation-model/*")
    destination_models=[sub("arn:${AWS::Partition}:bedrock:*::foundation-model/*"),sub("arn:${AWS::Partition}:bedrock:::foundation-model/*")]
    invoke=["bedrock:InvokeModel","bedrock:InvokeModelWithResponseStream"]
    bedrock_statements=[policy(["bedrock:ListFoundationModels","bedrock:ListInferenceProfiles"],"*",{"StringEquals":{"aws:RequestedRegion":ref("AWS::Region")}}),
        policy(invoke,[profile_scope,regional_model],{"StringEquals":{"aws:RequestedRegion":ref("AWS::Region")}}),
        policy(invoke,destination_models,{"ArnLike":{"bedrock:InferenceProfileArn":profile_scope}}),
        policy("bedrock:CallWithBearerToken","*",{"StringEquals":{"bedrock:bearerTokenType":"SHORT_TERM"}}),
        {"Effect":"Deny","Action":"bedrock-mantle:*","Resource":"*"}]
    pair_parameter=arn("ssm","parameter/clouddev2/${InstallationId}/pair/*")
    provider_stage=arn("ssm","parameter/clouddev2/${InstallationId}/providers/stage/*")
    provider_credentials=arn("ssm","parameter/clouddev2/${InstallationId}/providers/provider-credentials")
    secret_scope=[pair_parameter,provider_stage,provider_credentials]
    instance_constraints=[policy(["ssm:GetParameter","ssm:DeleteParameter"],secret_scope),
        policy("ssm:PutParameter",provider_credentials),policy("s3:GetObject",sub("${Releases.Arn}/releases/*")),
        {"Effect":"Deny","Action":"ssm:GetParameter","NotResource":secret_scope},
        {"Effect":"Deny","Action":["ssm:GetParameters","ssm:GetParametersByPath"],"Resource":"*"}]
    r["InstanceRole"]=role("ec2.amazonaws.com",iff("BedrockAllowed",bedrock_statements+instance_constraints,
        [{"Effect":"Deny","Action":["bedrock:*","bedrock-mantle:*"],"Resource":"*"}]+instance_constraints),
        [sub("arn:${AWS::Partition}:iam::aws:policy/AmazonSSMManagedInstanceCore")])
    r["InstanceRole"]["Properties"]["Tags"] = common_tags
    r["InstanceProfile"] = resource("AWS::IAM::InstanceProfile", {"Roles": [ref("InstanceRole")]})
    # API and auth are independent of the development host.
    r["HttpApi"] = resource("AWS::ApiGatewayV2::Api", {"Name": sub("clouddev2-${InstallationId}"), "ProtocolType": "HTTP", "Tags": {"CloudDevServer2":ref("InstallationId")}})
    origin = sub("https://${HttpApi}.execute-api.${AWS::Region}.${AWS::URLSuffix}")
    callback = sub("https://${HttpApi}.execute-api.${AWS::Region}.${AWS::URLSuffix}/")
    recovery_callback = sub("https://${HttpApi}.execute-api.${AWS::Region}.${AWS::URLSuffix}/recovery")
    domain = sub("clouddev2-${AWS::AccountId}-${InstallationId}")
    auth_origin = sub("https://clouddev2-${AWS::AccountId}-${InstallationId}.auth.${AWS::Region}.amazoncognito.com")
    r["Pool"] = resource("AWS::Cognito::UserPool", {
        "UserPoolName": sub("clouddev2-${InstallationId}"), "UserPoolTags":{"CloudDevServer2":ref("InstallationId")}, "UsernameAttributes": ["email"], "AutoVerifiedAttributes": ["email"],
        "AdminCreateUserConfig": {"AllowAdminCreateUserOnly": True},
        "MfaConfiguration": "ON", "EnabledMfas": ["SOFTWARE_TOKEN_MFA"],
        "Policies": {"PasswordPolicy": {"MinimumLength": 12, "RequireLowercase": True, "RequireUppercase": True,
            "RequireNumbers": True, "RequireSymbols": True, "TemporaryPasswordValidityDays": 7}},
        "AccountRecoverySetting": {"RecoveryMechanisms": [{"Name": "verified_email", "Priority": 1}]}}, **retain)
    r["PoolDomain"] = resource("AWS::Cognito::UserPoolDomain", {"Domain": domain, "UserPoolId": ref("Pool")})
    r["Client"] = resource("AWS::Cognito::UserPoolClient", {"UserPoolId": ref("Pool"), "GenerateSecret": False,
        "AllowedOAuthFlowsUserPoolClient": True, "AllowedOAuthFlows": ["code"], "AllowedOAuthScopes": ["openid"],
        "CallbackURLs": [callback,recovery_callback], "LogoutURLs": [callback,recovery_callback], "SupportedIdentityProviders": ["COGNITO"],
        "ExplicitAuthFlows":["ALLOW_USER_PASSWORD_AUTH","ALLOW_REFRESH_TOKEN_AUTH"],"PreventUserExistenceErrors": "ENABLED", "EnableTokenRevocation": True, "AccessTokenValidity": 30,
        "IdTokenValidity": 30, "TokenValidityUnits": {"AccessToken": "minutes", "IdToken": "minutes", "RefreshToken": "days"},
        "RefreshTokenValidity": 1})
    r["AdminGroup"] = resource("AWS::Cognito::UserPoolGroup", {"GroupName": "administrators", "UserPoolId": ref("Pool")})
    r["AdminUser"] = resource("AWS::Cognito::UserPoolUser", {"UserPoolId": ref("Pool"), "Username": ref("AdminEmail"),
        "DesiredDeliveryMediums": ["EMAIL"], "UserAttributes": [{"Name": "email", "Value": ref("AdminEmail")},
            {"Name": "email_verified", "Value": "true"}]}, **retain)
    r["AdminMembership"] = resource("AWS::Cognito::UserPoolUserToGroupAttachment", {
        "UserPoolId": ref("Pool"), "GroupName": ref("AdminGroup"), "Username": ref("AdminUser")})
    r["Authorizer"] = resource("AWS::ApiGatewayV2::Authorizer", {"ApiId": ref("HttpApi"), "Name": "CognitoAccess",
        "AuthorizerType": "JWT", "IdentitySource": ["$request.header.Authorization"],
        "JwtConfiguration": {"Audience": [ref("Client")], "Issuer": sub("https://cognito-idp.${AWS::Region}.${AWS::URLSuffix}/${Pool}")}})
    r["HealthDocument"] = resource("AWS::SSM::Document", {"DocumentType": "Command", "DocumentFormat": "JSON",
        "Content": {"schemaVersion": "2.2", "description": "Read fixed bootstrap health flag",
            "mainSteps": [{"action": "aws:runShellScript", "name": "health", "inputs": {"runCommand": [
                "if test -f /var/lib/dev-platform-failed; then echo failed; elif test -f /var/lib/dev-platform-ready; then echo ready; else echo initializing; fi"]}}]}})
    feature_source=(ROOT/"clouddev"/"features.py").read_text()
    feature_runtime=(ROOT/"cloud-init"/"feature_runtime.py").read_text()
    feature_task=base64.b64encode((feature_source+"\n"+feature_runtime+"\n"+(ROOT/"cloud-init"/"feature_task.py").read_text()).encode()).decode()
    r["FeatureDocument"]=resource("AWS::SSM::Document",{"DocumentType":"Command","DocumentFormat":"JSON","UpdateMethod":"NewVersion",
        "Content":{"schemaVersion":"2.2","description":"Apply validated optional workspace feature settings",
            "parameters":{"Settings":{"type":"String","allowedPattern":"^[A-Za-z0-9+/=]+$","minChars":1,"maxChars":4096,"interpolationType":"ENV_VAR"}},
            "mainSteps":[{"action":"aws:runShellScript","name":"featureSettings","inputs":{"timeoutSeconds":"600","runCommand":[
                "set -eu; test -n \"$SSM_Settings\"; printf %s '"+feature_task+"' | base64 -d | python3 -I -"]}}]}})
    pair_source = base64.b64encode((feature_source+"\n"+feature_runtime+"\n"+(ROOT/"cloud-init"/"pair.py").read_text()).encode()).decode()
    r["PairDocument"] = resource("AWS::SSM::Document", {"DocumentType":"Command","DocumentFormat":"JSON","UpdateMethod":"NewVersion",
        "Content":{"schemaVersion":"2.2","description":"Enroll only this workspace in Tailscale",
            "parameters":{"JobId":{"type":"String","allowedPattern":"^[a-zA-Z0-9-]{16,64}$","interpolationType":"ENV_VAR"}},
            "mainSteps":[{"action":"aws:runShellScript","name":"pair","inputs":{"timeoutSeconds":"300","runCommand":[
                sub("set -eu; umask 077; test -n \"$SSM_JobId\"; printf %s '"+pair_source+"' | base64 -d > /run/clouddev2-pair.py; "
                    "trap 'rm -f /run/clouddev2-pair.py' EXIT; python3 -I /run/clouddev2-pair.py '${InstallationId}' \"$SSM_JobId\" '${AWS::Region}'") ]}}]}})
    codex_source=(ROOT/"cloud-init"/"codex_setup.py").read_text()
    codex_encoded=base64.b64encode((feature_source+"\nif not effective(read_policy())['codex']: raise ValueError('Codex disabled in feature policy')\n"+codex_source).encode()).decode()
    r["CodexDocument"]=resource("AWS::SSM::Document",{"DocumentType":"Command","DocumentFormat":"JSON","UpdateMethod":"NewVersion",
        "Content":{"schemaVersion":"2.2","description":"Install the pinned, checksum-verified Codex CLI as the developer",
            "mainSteps":[{"action":"aws:runShellScript","name":"codexSetup","inputs":{"timeoutSeconds":"600","runCommand":[
                "set -eu; mountpoint -q /srv/dev; id dev >/dev/null; printf %s '"+codex_encoded+"' | base64 -d | runuser -u dev -- env HOME=/srv/dev/home AWS_EC2_METADATA_DISABLED=true python3 -I -"]}}]}})
    hub_files={name:(ROOT/"hub"/name).read_text() for name in ("server.py","gitops.py","agents.py","previews.py","github_login.py","index.html","style.css","app.js")}
    hub_files["files.py"]=(ROOT/"cloud-init"/"files.py").read_text()
    hub_files["features.py"]=feature_source
    hub_bundle=pack_json(hub_files)
    hub_source=base64.b64encode(("HUB_BUNDLE="+repr(hub_bundle)+"\n"+feature_source+"\n"+feature_runtime+"\n"+(ROOT/"cloud-init"/"hub_setup.py").read_text()).encode()).decode()
    r["HubDocument"]=resource("AWS::SSM::Document",{"DocumentType":"Command","DocumentFormat":"JSON","UpdateMethod":"NewVersion",
        "Content":{"schemaVersion":"2.2","description":"Install the fixed versioned private development hub",
            "mainSteps":[{"action":"aws:runShellScript","name":"hubSetup","inputs":{"timeoutSeconds":"300","runCommand":[
                "set -eu; printf %s '"+hub_source+"' | base64 -d | python3 -I -"]}}]}})
    activity_source=feature_source+"\n"+(ROOT/"cloud-init"/"idle_check.py").read_text()
    idle_source=base64.b64encode((activity_source+"\nif activity().get('idle'):\n    subprocess.run(['systemctl','poweroff'],check=True,timeout=15)\nelse: print('busy')\n").encode()).decode()
    r["IdleDocument"]=resource("AWS::SSM::Document",{"DocumentType":"Command","DocumentFormat":"JSON","UpdateMethod":"NewVersion",
        "Content":{"schemaVersion":"2.2","description":"Recheck inactivity on the instance before an optional idle stop",
            "mainSteps":[{"action":"aws:runShellScript","name":"idleStop","inputs":{"timeoutSeconds":"60","runCommand":[
                "printf %s '"+idle_source+"' | base64 -d | python3 -I -"]}}]}})
    r["AgentNotifications"]=resource("AWS::SNS::Topic",{"Subscription":[{"Protocol":"email","Endpoint":ref("AdminEmail")}],"Tags":common_tags})
    tool_source=base64.b64encode((feature_source+"\n"+(ROOT/"clouddev"/"releases.py").read_text()+"\nCODEX_SOURCE="+repr(codex_source)+"\n"+(ROOT/"cloud-init"/"tool_update.py").read_text()).encode()).decode()
    r["ToolDocument"]=resource("AWS::SSM::Document",{"DocumentType":"Command","DocumentFormat":"JSON","UpdateMethod":"NewVersion",
        "Content":{"schemaVersion":"2.2","description":"Install one verified workspace tool release",
            "parameters":{"Digest":{"type":"String","allowedPattern":"^[0-9a-f]{64}$","interpolationType":"ENV_VAR"}},
            "mainSteps":[{"action":"aws:runShellScript","name":"toolUpdate","inputs":{"timeoutSeconds":"600","runCommand":[
                sub("set -eu; umask 077; test -n \"$SSM_Digest\"; tmp=$(mktemp /run/clouddev2-tool-update.XXXXXX.py); printf %s '"+tool_source+"' | base64 -d > \"$tmp\"; "
                    "trap 'rm -f \"$tmp\"' EXIT; python3 -I \"$tmp\" '${Releases}' '${AWS::Region}' \"$SSM_Digest\"")]}}]}})
    diagnostics_source=base64.b64encode((activity_source+"\n"+(ROOT/"cloud-init"/"diagnostics.py").read_text()).encode()).decode()
    r["DiagnosticsDocument"]=resource("AWS::SSM::Document",{"DocumentType":"Command","DocumentFormat":"JSON","UpdateMethod":"NewVersion",
        "Content":{"schemaVersion":"2.2","description":"Read only non-secret service and storage health",
            "mainSteps":[{"action":"aws:runShellScript","name":"diagnostics","inputs":{"timeoutSeconds":"60","runCommand":[
                "printf %s '"+diagnostics_source+"' | base64 -d | python3 -I -"]}}]}})
    provider_source=base64.b64encode((feature_source+"\n"+(ROOT/"clouddev"/"providers.py").read_text()+"\nGATEWAY_SOURCE="+repr(base64.b64encode((ROOT/"cloud-init"/"ai_gateway.py").read_bytes()).decode())+"\n"+(ROOT/"cloud-init"/"provider_task.py").read_text()).encode()).decode()
    r["ProvidersDocument"]=resource("AWS::SSM::Document",{"DocumentType":"Command","DocumentFormat":"JSON","UpdateMethod":"NewVersion",
        "Content":{"schemaVersion":"2.2","description":"Apply approved AI provider settings without disclosing secrets",
            "parameters":{"JobId":{"type":"String","allowedPattern":"^[a-zA-Z0-9-]{16,64}$","interpolationType":"ENV_VAR"},
                          "Settings":{"type":"String","allowedPattern":"^[A-Za-z0-9+/=]{4,}$","minChars":4,"maxChars":32768,"interpolationType":"ENV_VAR"}},
            "mainSteps":[{"action":"aws:runShellScript","name":"providerUpdate","inputs":{"timeoutSeconds":"600","runCommand":[
                sub("set -eu; umask 077; test -n \"$SSM_JobId\"; test -n \"$SSM_Settings\"; tmp=$(mktemp /run/clouddev2-ai.XXXXXX.py); "
                    "trap 'rm -f \"$tmp\"' EXIT; printf %s '"+provider_source+"' | base64 -d > \"$tmp\"; "
                    "python3 -I \"$tmp\" '${InstallationId}' '${AWS::Region}' '${AllowBedrock}' \"$SSM_JobId\" \"$SSM_Settings\"")]}}]}})
    discovery_source=base64.b64encode((feature_source+"\n"+(ROOT/"cloud-init"/"provider_discovery.py").read_text()).encode()).decode()
    r["DiscoveryDocument"]=resource("AWS::SSM::Document",{"DocumentType":"Command","DocumentFormat":"JSON","UpdateMethod":"NewVersion",
        "Content":{"schemaVersion":"2.2","description":"Discover provider models without inference",
            "parameters":{"Provider":{"type":"String","allowedPattern":"^(bedrock|gemini|openai|anthropic|openrouter|mistral|deepseek)$","interpolationType":"ENV_VAR"}},
            "mainSteps":[{"action":"aws:runShellScript","name":"discover","inputs":{"timeoutSeconds":"90","runCommand":[
                sub("set -eu; umask 077; tmp=$(mktemp /run/clouddev2-discovery.XXXXXX.py); trap 'rm -f \"$tmp\"' EXIT; "
                    "printf %s '"+discovery_source+"' | base64 -d > \"$tmp\"; python3 -I \"$tmp\" \"$SSM_Provider\" '${AWS::Region}'")]}}]}})
    # Worker can operate only on tagged V2 objects in this region and fixed VPC/profile/AMI.
    region = {"StringEquals": {"aws:RequestedRegion": ref("AWS::Region")}}
    owned = {"StringEquals": {"ec2:ResourceTag/CloudDevServer2": ref("InstallationId"), "aws:RequestedRegion": ref("AWS::Region")}}
    requested = {"StringEquals": {"aws:RequestTag/CloudDevServer2": ref("InstallationId"), "aws:RequestedRegion": ref("AWS::Region")}}
    logs = lambda name: policy(["logs:CreateLogStream", "logs:PutLogEvents"],
        sub("arn:${AWS::Partition}:logs:${AWS::Region}:${AWS::AccountId}:log-group:/aws/lambda/clouddev2-${InstallationId}-" + name + ":*"))
    ddb = policy(["dynamodb:GetItem", "dynamodb:PutItem"], get("State", "Arn"),
        {"ForAllValues:StringEquals": {"dynamodb:LeadingKeys": [ref("InstallationId")]}})
    github_release_token=arn("ssm","parameter/clouddev2/${InstallationId}/releases/github-token")
    update_wake=sub("clouddev2-${InstallationId}-runner:live")
    r["ApiRole"] = role("lambda.amazonaws.com", [logs("api"),ddb,
        policy("s3:GetObject",sub("${Releases.Arn}/releases/*")), policy(["ssm:PutParameter","ssm:DeleteParameter"], [pair_parameter,provider_stage]),
        policy("s3:PutObject",sub("${Releases.Arn}/releases/*")),
        policy("lambda:InvokeFunction",arn("lambda","function:clouddev2-${InstallationId}-runner:live")),
        policy("iam:GetOutboundWebIdentityFederationInfo","*"),
        policy(["ssm:GetParameter","ssm:PutParameter","ssm:DeleteParameter"],github_release_token),
        policy("budgets:ViewBudget",[sub("arn:${AWS::Partition}:budgets::${AWS::AccountId}:budget/clouddev2-${InstallationId}-cost-"+x) for x in ("total","bedrock")])])
    r["StaticRole"] = role("lambda.amazonaws.com", [logs("static"),
        policy("s3:GetObject",[sub("${Releases.Arn}/current.json"),sub("${Releases.Arn}/releases/*")])])
    env = {"INSTALLATION": ref("InstallationId"), "TABLE": ref("State"), "VOLUME": ref("WorkspaceDisk"),
           "INITIAL_DISK_GB": "40", "ACCOUNT":ref("AWS::AccountId"), "RELEASE_BUCKET":ref("Releases"), "BUDGET_MANAGED":"true"}
    worker_env = {**env, "TAILSCALE_FEDERATION":"true", "RESET_PROVIDER_CREDENTIALS":"true", "BUDGET_EMAIL":ref("AdminEmail"), "SUBNET": ref("Subnet"), "SECURITY_GROUP": ref("SecurityGroup"),
                  "PROFILE": ref("InstanceProfile"), "AMI": ref("Ami"), "ERGO_ALLOWED": ref("AllowBedrock"),
                  "HEALTH_DOCUMENT": ref("HealthDocument"), "PAIR_DOCUMENT": ref("PairDocument"), "TOOL_DOCUMENT":ref("ToolDocument"),"CODEX_DOCUMENT":ref("CodexDocument"),"HUB_DOCUMENT":ref("HubDocument"),"FEATURE_DOCUMENT":ref("FeatureDocument"),"STANDARD_CREDITS":"true","IDLE_DOCUMENT":ref("IdleDocument"),"AGENT_TOPIC":ref("AgentNotifications"),"PRICE_LOOKUP":"true","PROVIDERS_DOCUMENT":ref("ProvidersDocument"),"DISCOVERY_DOCUMENT":ref("DiscoveryDocument"),"DIAGNOSTICS_DOCUMENT":ref("DiagnosticsDocument"), "ACCOUNT": ref("AWS::AccountId"),"UPDATER_FUNCTION":sub("clouddev2-${InstallationId}-updater"),"FAST_UPDATER_BATCH":"true","UPDATE_WAKE_RUNNER":update_wake}
    r["RunnerRole"] = role("lambda.amazonaws.com", [logs("runner"),ddb,
        policy("s3:GetObject",sub("${Releases.Arn}/releases/*")),policy("s3:PutObject",sub("${Releases.Arn}/current.json")),
        policy(["ec2:DescribeInstances", "ec2:DescribeVolumes", "ec2:DescribeSnapshots", "ec2:DescribeVolumesModifications"], "*", region),
        policy("ec2:RunInstances", [sub("arn:${AWS::Partition}:ec2:${AWS::Region}::image/${Ami}"),
            arn("ec2", "subnet/${Subnet}"), arn("ec2", "security-group/${SecurityGroup}")], region),
        policy("ec2:RunInstances", [arn("ec2", x+"/*") for x in ("instance","volume","network-interface")], requested),
        policy("ec2:CreateTags", [arn("ec2",x+"/*") for x in ("instance","volume","network-interface","snapshot")],
            {"StringEquals": {"ec2:CreateAction": ["RunInstances","CreateSnapshot","CreateVolume"], "aws:RequestTag/CloudDevServer2": ref("InstallationId")}}),
        policy(["ec2:StartInstances","ec2:StopInstances","ec2:ModifyInstanceAttribute","ec2:ModifyInstanceCreditSpecification","ec2:TerminateInstances"], arn("ec2","instance/*"), owned),
        policy(["ec2:AttachVolume","ec2:DetachVolume"], [arn("ec2","instance/*"),arn("ec2","volume/*")], owned),
        policy("ec2:ModifyVolume", arn("ec2","volume/*"), owned),
        policy("ec2:DeleteVolume",arn("ec2","volume/*"),owned),
        policy("ec2:DeleteSnapshot",arn("ec2","snapshot/*"),owned),
        policy("ec2:CreateSnapshot", arn("ec2","volume/*"), owned),
        policy("ec2:CreateVolume", arn("ec2","volume/*"), requested),
        policy("ec2:CreateVolume", arn("ec2","snapshot/*"), owned),
        policy("ec2:CreateSnapshot", arn("ec2","snapshot/*"), requested),
        policy("iam:PassRole", get("InstanceRole", "Arn"), {"StringEquals": {"iam:PassedToService": "ec2.amazonaws.com"}}),
        policy("ssm:DescribeInstanceInformation", "*", region),
        policy("ssm:SendCommand", [arn("ssm","document/${HealthDocument}"),arn("ssm","document/${PairDocument}"),arn("ssm","document/${ToolDocument}"),arn("ssm","document/${DiagnosticsDocument}"),arn("ssm","document/${ProvidersDocument}"),arn("ssm","document/${DiscoveryDocument}"),arn("ssm","document/${CodexDocument}"),arn("ssm","document/${HubDocument}"),arn("ssm","document/${FeatureDocument}"),arn("ssm","document/${IdleDocument}")]),
        policy("sns:Publish",ref("AgentNotifications")),policy("pricing:GetProducts","*"),
        policy("lambda:InvokeFunction",arn("lambda","function:clouddev2-${InstallationId}-updater")),
        policy("ssm:SendCommand", arn("ec2","instance/*"), {"StringEquals": {"ssm:resourceTag/CloudDevServer2": ref("InstallationId")}}),
        policy("ssm:GetCommandInvocation", "*", region), policy("ssm:DeleteParameter",[pair_parameter,provider_stage,provider_credentials]),
        policy("ssm:PutParameter",pair_parameter),
        policy("sts:GetWebIdentityToken","*",{"ForAllValues:StringEquals":{"sts:IdentityTokenAudience":sub("api.tailscale.com/clouddev2-${InstallationId}")},"Null":{"sts:IdentityTokenAudience":"false"},"NumericLessThanEquals":{"sts:DurationSeconds":300},"StringEquals":{"sts:SubjectMode":"AWSIdentity"}}),
        policy(["budgets:ViewBudget","budgets:ModifyBudget"], [sub("arn:${AWS::Partition}:budgets::${AWS::AccountId}:budget/clouddev2-${InstallationId}-cost-"+x) for x in ("total","bedrock")])])
    for name in ("api", "runner", "static", "recovery", "updater"):
        r[name.title()+"Logs"] = resource("AWS::Logs::LogGroup", {
            "LogGroupName": sub("/aws/lambda/clouddev2-${InstallationId}-"+name), "RetentionInDays": 14, "Tags":common_tags})
    assets = {}
    for file, mime in (("index.html","text/html; charset=utf-8"),("app.js","text/javascript; charset=utf-8"),
                      ("style.css","text/css; charset=utf-8"),("manifest.webmanifest","application/manifest+json"),
                      ("sw.js","text/javascript; charset=utf-8")):
        assets["/" if file=="index.html" else "/"+file] = [mime, (ROOT/"controller"/file).read_text()]
    bootstrap = {dest:(ROOT/"cloud-init"/src).read_text() for dest,src in (
        ("dev-bootstrap","bootstrap.sh"),("dev-runtime.py","runtime_guard.py"),("dev-ergo-token.py","ergo_token.py"),("dev-files.py","files.py"))}
    # The updater cannot update itself, recovery, IAM or function configuration.
    functions=[arn("lambda","function:clouddev2-${InstallationId}-"+name) for name in ("api","runner")]
    aliases=[arn("lambda","function:clouddev2-${InstallationId}-"+name+":live") for name in ("api","runner")]
    qualifiers=[arn("lambda","function:clouddev2-${InstallationId}-"+name+":*") for name in ("api","runner")]
    r["UpdaterRole"]=role("lambda.amazonaws.com",[logs("updater"),ddb,
        policy("s3:GetObject",sub("${Releases.Arn}/releases/*")),
        policy(["lambda:GetFunctionConfiguration","lambda:UpdateFunctionCode","lambda:PublishVersion","lambda:ListVersionsByFunction"],functions),
        policy(["lambda:GetAlias","lambda:UpdateAlias"],aliases+functions),
        policy("lambda:InvokeFunction",qualifiers),
        policy("logs:DescribeLogGroups","*",region),
        policy("logs:PutRetentionPolicy",[sub("arn:${AWS::Partition}:logs:${AWS::Region}:${AWS::AccountId}:log-group:/aws/lambda/clouddev2-${InstallationId}-"+name+":*") for name in ("api","runner","static","recovery","updater")]),
        policy(["apigateway:GET","apigateway:PATCH"],sub("arn:${AWS::Partition}:apigateway:${AWS::Region}::/apis/${HttpApi}/stages/$default"))])
    r["RecoveryRole"]=role("lambda.amazonaws.com",[logs("recovery")]+r["ApiRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"][1:])
    r["ApiFunction"] = lambda_fn("api", bundle(["budgeting","config","providers","infrastructure","features","state","store","tailscale","api","releases","usage","aws_entry"], ("aws_entry","api_handler"), {"BUILD_RELEASE":component_versions.get("api",release_version)}),
        "ApiRole", {**env, "UPDATE_WAKE_RUNNER":update_wake, "CLIENT_ID": ref("Client"),"TAILSCALE_RUNNER_ROLE":get("RunnerRole","Arn"),"RELEASE_REPO":release_repo,"RELEASE_REPO_ID":str(release_repo_id)})
    r["RunnerFunction"] = lambda_fn("runner", bundle(["budgeting","config","providers","infrastructure","features","state","store","tailscale","runner","releases","aws_entry"], ("aws_entry","runner_handler"),
        {"BOOTSTRAP_FILES": bootstrap,"BUILD_RELEASE":component_versions.get("runner",release_version)}), "RunnerRole", worker_env, timeout=55, concurrency=1)
    r["StaticFunction"] = lambda_fn("static", bundle(["releases","static"], ("static","serve"), {"STATIC_ASSETS": assets,"BUILD_RELEASE":component_versions.get("controller",release_version)}),
        "StaticRole", {"CLIENT_ID": ref("Client"), "AUTH_ORIGIN": auth_origin, "INSTALLATION": ref("InstallationId"),"RELEASE_BUCKET":ref("Releases")})
    r["RecoveryFunction"]=lambda_fn("recovery",bundle(["budgeting","config","providers","infrastructure","features","state","store","tailscale","api","releases","usage","aws_entry"],("aws_entry","api_handler")),
        "RecoveryRole",{**env,"UPDATE_WAKE_RUNNER":update_wake,"CLIENT_ID":ref("Client"),"TAILSCALE_RUNNER_ROLE":get("RunnerRole","Arn"),"RELEASE_REPO":release_repo,"RELEASE_REPO_ID":str(release_repo_id)})
    r["UpdaterFunction"]=lambda_fn("updater",bundle(["budgeting","config","providers","infrastructure","features","state","store","releases","updater","aws_entry"],("aws_entry","updater_handler")),
        "UpdaterRole",{**env,"UPDATE_WAKE_RUNNER":update_wake,"INSTALLATION_PREFIX":sub("clouddev2-${InstallationId}-"),"HTTP_API":ref("HttpApi")},timeout=55,concurrency=1)
    for name in ("Api","Runner","Static","Recovery","Updater"):
        r[name+"Function"]["Properties"]["Tags"] = common_tags
    for name in ("Api","Runner"):
        fingerprint=hashlib.sha256(json.dumps(r[name+"Function"]["Properties"],sort_keys=True).encode()).hexdigest()
        r[name+"Version"]=resource("AWS::Lambda::Version",{"FunctionName":ref(name+"Function"),"Description":"CloudDevServer2 bundled "+fingerprint})
        r[name+"Alias"]=resource("AWS::Lambda::Alias",{"Name":"live","FunctionName":ref(name+"Function"),"FunctionVersion":get(name+"Version","Version")})
    for name in ("Api", "Runner", "Static","Recovery","Updater"):
        r[name+"Function"]["DependsOn"] = name+"Logs"
    for name in ("Api","Static","Recovery"):
        target=ref("ApiAlias") if name=="Api" else get(name+"Function","Arn")
        r[name+"Integration"] = resource("AWS::ApiGatewayV2::Integration", {"ApiId":ref("HttpApi"),
            "IntegrationType":"AWS_PROXY","IntegrationUri": target,"PayloadFormatVersion":"2.0"})
        r[name+"Invoke"] = resource("AWS::Lambda::Permission", {"Action":"lambda:InvokeFunction",
            "FunctionName":target,"Principal":"apigateway.amazonaws.com",
            "SourceArn":sub("arn:${AWS::Partition}:execute-api:${AWS::Region}:${AWS::AccountId}:${HttpApi}/*/"+("*/api/*" if name!="Static" else "GET/*"))})
    for idx,path in enumerate(sorted(assets.keys() | {"/config.json","/recovery","/recovery/app.js","/recovery/style.css","/recovery/manifest.webmanifest"})):
        r["StaticRoute"+str(idx)] = resource("AWS::ApiGatewayV2::Route", {"ApiId":ref("HttpApi"),
            "RouteKey":"GET "+path,"Target":sub("integrations/${StaticIntegration}")})
    for idx,(method,path) in enumerate((("GET","status"),("GET","usage"),("GET","catalog"),("POST","catalog-release"),("POST","jobs"),("POST","approve"),("POST","cancel"),("POST","pair"),("POST","providers"),("POST","release"),("POST","stop-now"),("POST","release-source"))):
        if path=="release":continue  # Retired unrestricted upload route; preserve logical IDs.
        r["ApiRoute"+str(idx)] = resource("AWS::ApiGatewayV2::Route", {"ApiId":ref("HttpApi"),
            "RouteKey":method+" /api/"+path,"Target":sub("integrations/${ApiIntegration}"),
            "AuthorizationType":"JWT","AuthorizerId":ref("Authorizer"),"AuthorizationScopes":["openid","aws.cognito.signin.user.admin"]})
        r["RecoveryRoute"+str(idx)] = resource("AWS::ApiGatewayV2::Route", {"ApiId":ref("HttpApi"),
            "RouteKey":method+" /api/recovery/"+path,"Target":sub("integrations/${RecoveryIntegration}"),
            "AuthorizationType":"JWT","AuthorizerId":ref("Authorizer"),"AuthorizationScopes":["openid","aws.cognito.signin.user.admin"]})
    r["Stage"] = resource("AWS::ApiGatewayV2::Stage", {"ApiId":ref("HttpApi"),"StageName":"$default","AutoDeploy":True,
        "DefaultRouteSettings":{"ThrottlingBurstLimit":20,"ThrottlingRateLimit":10},"Tags":{"CloudDevServer2":ref("InstallationId")}})
    r["Tick"] = resource("AWS::Events::Rule", {"ScheduleExpression":"rate(1 minute)","State":"ENABLED",
        "Targets":[{"Id":"Runner","Arn":ref("RunnerAlias"),"RetryPolicy":{"MaximumRetryAttempts":0}}]})
    r["TickInvoke"] = resource("AWS::Lambda::Permission", {"Action":"lambda:InvokeFunction","FunctionName":ref("RunnerAlias"),
        "Principal":"events.amazonaws.com","SourceArn":get("Tick","Arn")})
    # Dedicated updater remains separately privileged. Immediate update wakes
    # are bounded and the original minute tick remains the safety/retry path.
    r["RunnerWakeAsyncConfig"]=resource("AWS::Lambda::EventInvokeConfig",{
        "FunctionName":ref("RunnerFunction"),"Qualifier":"live",
        "MaximumRetryAttempts":0,"MaximumEventAgeInSeconds":60},DependsOn="RunnerAlias")

    r["UpdaterAsyncConfig"]=resource("AWS::Lambda::EventInvokeConfig",{
        "FunctionName":ref("UpdaterFunction"),"Qualifier":"$LATEST",
        "MaximumRetryAttempts":0,"MaximumEventAgeInSeconds":60})
    return {"AWSTemplateFormatVersion":"2010-09-09","Description":"CloudDevServer2 isolated mobile management plane (preview)",
            "Parameters":parameters,"Conditions":{"BedrockAllowed":{"Fn::Equals":[ref("AllowBedrock"),"true"]}},
            "Resources":r,"Outputs":{"ControllerURL":{"Value":callback},"InstallationId":{"Value":ref("InstallationId")},"ReleaseBucket":{"Value":ref("Releases")},"ReleaseRepository":{"Value":release_repo}}}


def main():
    import argparse,subprocess,sys
    sys.path.insert(0,str(ROOT))
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release-repo",default="NullTreeBee/CloudDevServer2")
    parser.add_argument("--release-repo-id",type=int,default=1518455212)
    args=parser.parse_args()
    DIST.mkdir(exist_ok=True)
    data=json.dumps(template(args.release_repo,args.release_repo_id),sort_keys=True,separators=(",",":")).encode()
    path=DIST/"clouddev2-bootstrap.json";path.write_bytes(data)
    print(f"{path}: {len(data):,} bytes")
    if len(data)>51200:
        print("Use CloudFormation console Upload a template file (it uploads to private S3), not the inline TemplateBody API.")


if __name__=="__main__":main()
