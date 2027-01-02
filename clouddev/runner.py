"""Scheduled, single-concurrency AWS workspace runner.

All requests are typed. EC2 IDs are discovered from this installation's exact
tag and verified against persistent state. Side effects are replayable across
Lambda retries. No arbitrary shell/API actions are accepted from the browser.
"""
import base64
import copy
import gzip
import io
import json
import re
import tarfile
from datetime import datetime, timedelta


INSTALLATION_TAG = "CloudDevServer2"
MUTABLE_STATES = {"pending", "running", "stopping", "stopped", "shutting-down"}


PROVIDER_ERRORS={
    "feature-disabled":"Managed AI is disabled. Enable OpenCode and Managed AI in Settings.",
    "bedrock-disabled":"Bedrock inference is not authorized for this AWS stack. Check the AllowBedrock stack parameter.",
    "bedrock-sdk":"Bedrock token SDK could not be installed. Check workspace internet access and retry.",
    "bedrock-token":"Bedrock signing token could not be generated. Check the instance role and Bedrock authorization.",
    "directory-permissions":"AI program directory ownership or permissions are unsafe. Update the stack and retry.",
    "credential-store":"Unable to access encrypted provider settings. Check the instance role and SSM health.",
    "missing-key":"Provider credential is missing or expired. Enter the provider key again.",
    "usage-ledger":"Protected usage ledger is unavailable. Check the encrypted workspace volume; do not delete the ledger.",
    "service-install":"Could not prepare AI services. Run a workspace health check.",
    "gateway-config":"Could not write protected AI gateway configuration.",
    "opencode-config":"Could not write managed OpenCode configuration.",
    "gateway-start":"AI gateway service could not start. Check gateway service health.",
    "gateway-health":"AI gateway did not respond on its private local port. Run a workspace health check.",
    "opencode-restart":"OpenCode could not restart with the managed configuration.",
    "rollback":"Provider change failed and recovery was incomplete. Run a health check before retrying.",
    "unexpected":"Provider setup failed at an unexpected stage; run a health check.",
}


def provider_error(result):
    if isinstance(result,str) and result.startswith("failed:"):
        return PROVIDER_ERRORS.get(result.partition(":")[2],"Provider configuration failed; check service health")
    return "Provider configuration failed; check service health"


def user_data(bootstrap_files, volume_id, config, hostname):
    if not re.fullmatch(r"vol-[0-9a-f]+", volume_id) or not re.fullmatch(r"clouddev2-[a-z0-9-]+", hostname):
        raise ValueError("Unexpected workspace identity")
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w") as tar:
        for name, content in sorted(bootstrap_files.items()):
            if name not in {"dev-bootstrap", "dev-runtime.py", "dev-ergo-token.py", "dev-files.py"}:
                raise ValueError("Unexpected bootstrap asset")
            data = content.encode()
            info = tarfile.TarInfo(name)
            info.mode, info.size = 0o700, len(data)
            tar.addfile(info, io.BytesIO(data))
    packed = base64.b64encode(gzip.compress(archive.getvalue(),mtime=0)).decode()
    args = [volume_id, config["bedrock_region"], str(config["max_session_hours"]), hostname,
            str(config["enable_ergo"]).lower(), "true", str(config["monthly_runtime_hours"])]
    # Configuration is validated before use; quote defensively.
    import shlex
    command = " ".join(map(shlex.quote, args))
    result = ("#!/bin/bash\nset -euo pipefail\numask 077\n"
              "install -d -m 0700 /usr/local/sbin\n"
              f"printf '%s' '{packed}' | base64 -d | tar -xz -C /usr/local/sbin\n"
              f"/usr/local/sbin/dev-bootstrap {command}\n")
    if len(result.encode()) > 16384:
        raise ValueError("Bootstrap exceeds EC2 user-data limit")
    return result


class Workspace:
    def __init__(self, ec2, ssm, env, bootstrap_files, budgets=None, sns=None, pricing=None):
        self.ec2, self.ssm, self.env, self.bootstrap_files = ec2, ssm, env, bootstrap_files
        self.budgets = budgets
        self.sns = sns
        self.pricing = pricing
        self.installation = env["INSTALLATION"]
        self.volume = env["VOLUME"]
        self.tag = {"Key": INSTALLATION_TAG, "Value": self.installation}

    def owned_instances(self):
        items = []
        pages = self.ec2.get_paginator("describe_instances").paginate(Filters=[
            {"Name": f"tag:{INSTALLATION_TAG}", "Values": [self.installation]},
            {"Name": "instance-state-name", "Values": sorted(MUTABLE_STATES)}])
        for page in pages:
            for reservation in page["Reservations"]:
                items.extend(reservation["Instances"])
        if len(items) > 1:
            raise ValueError("Multiple workspace instances found; manual recovery required")
        if items:
            instance = items[0]
            if instance["SubnetId"] != self.env["SUBNET"]:
                raise ValueError("Unexpected instance subnet")
        return items[0] if items else None

    def volume_info(self):
        volume = self.ec2.describe_volumes(VolumeIds=[self.volume])["Volumes"][0]
        if not volume.get("Encrypted") or self.tag not in volume.get("Tags", []):
            raise ValueError("Workspace volume ownership/encryption mismatch")
        return volume

    def launch(self, config, job_id):
        if config["enable_ergo"] and self.env.get("ERGO_ALLOWED") != "true":
            raise ValueError("Ergo must be authorized during management-plane setup")
        tags = [self.tag, {"Key": "Name", "Value": "clouddev2-" + self.installation},
                {"Key": "CloudDevJob", "Value": job_id}]
        params = dict(
            ImageId=self.env["AMI"], InstanceType=config["instance_type"],
            MinCount=1, MaxCount=1, ClientToken=job_id,
            IamInstanceProfile={"Name": self.env["PROFILE"]},
            NetworkInterfaces=[{"DeviceIndex": 0, "SubnetId": self.env["SUBNET"],
                "Groups": [self.env["SECURITY_GROUP"]], "AssociatePublicIpAddress": True,
                "DeleteOnTermination": True}],
            BlockDeviceMappings=[{"DeviceName": "/dev/sda1", "Ebs": {"VolumeSize": config["root_gb"],
                "VolumeType": "gp3", "Encrypted": True, "DeleteOnTermination": True}}],
            MetadataOptions={"HttpTokens": "required", "HttpEndpoint": "enabled",
                "HttpPutResponseHopLimit": 1, "HttpProtocolIpv6": "disabled"},
            InstanceInitiatedShutdownBehavior="stop", DisableApiTermination=True,
            TagSpecifications=[{"ResourceType": kind, "Tags": tags} for kind in ("instance", "volume", "network-interface")],
            UserData=user_data(self.bootstrap_files, self.volume, config, "clouddev2-" + self.installation))
        if config["instance_type"].startswith("t3"):
            params["CreditSpecification"] = {"CpuCredits": "standard"}
        return self.ec2.run_instances(**params)["Instances"][0]["InstanceId"]

    def attach(self, instance_id):
        volume = self.volume_info()
        if volume["State"] == "available":
            self.ec2.attach_volume(VolumeId=self.volume, InstanceId=instance_id, Device="/dev/sdf")
            return False
        attachments = volume.get("Attachments", [])
        if len(attachments) != 1 or attachments[0]["InstanceId"] != instance_id:
            raise ValueError("Workspace volume attached to unexpected instance")
        return attachments[0]["State"] == "attached"

    def resize_volume(self, desired):
        volume = self.volume_info()
        if volume["Size"] > desired:
            raise ValueError("Cannot shrink existing EBS volume")
        if volume["Size"] == desired:
            return True
        mods = self.ec2.describe_volumes_modifications(VolumeIds=[self.volume]).get("VolumesModifications", [])
        if mods and mods[0]["ModificationState"] in {"modifying", "optimizing"}:
            return False
        self.ec2.modify_volume(VolumeId=self.volume, Size=desired)
        return False

    def snapshot(self, job_id):
        tags = [self.tag, {"Key": "CloudDevJob", "Value": job_id}]
        existing = self.ec2.describe_snapshots(OwnerIds=["self"], Filters=[
            {"Name": f"tag:{INSTALLATION_TAG}", "Values": [self.installation]},
            {"Name": "tag:CloudDevJob", "Values": [job_id]}])["Snapshots"]
        if len(existing) > 1:
            raise ValueError("Ambiguous backup")
        if existing:
            if existing[0]["VolumeId"] != self.volume:
                raise ValueError("Unexpected backup volume")
            return existing[0]
        return self.ec2.create_snapshot(VolumeId=self.volume, Description="CloudDevServer2 workspace backup",
            TagSpecifications=[{"ResourceType": "snapshot", "Tags": tags}])

    def restore(self, snapshot_id, job_id, size):
        snapshots = self.ec2.describe_snapshots(SnapshotIds=[snapshot_id], OwnerIds=["self"])["Snapshots"]
        if len(snapshots) != 1 or self.tag not in snapshots[0].get("Tags", []) or snapshots[0]["State"] != "completed":
            raise ValueError("Snapshot is not owned by this installation")
        existing = self.ec2.describe_volumes(Filters=[
            {"Name": f"tag:{INSTALLATION_TAG}", "Values": [self.installation]},
            {"Name": "tag:CloudDevJob", "Values": [job_id]}])["Volumes"]
        if len(existing) > 1:
            raise ValueError("Ambiguous restore volume")
        if existing:
            return existing[0]
        original = self.volume_info()
        return self.ec2.create_volume(AvailabilityZone=original["AvailabilityZone"],
            SnapshotId=snapshot_id, Size=max(size, snapshots[0]["VolumeSize"]),
            Encrypted=True, VolumeType="gp3", ClientToken=job_id,
            TagSpecifications=[{"ResourceType":"volume", "Tags":[self.tag,
                {"Key":"CloudDevJob","Value":job_id}]}])

    def fresh_volume(self, job_id, size, create=True):
        original = self.volume_info()
        existing = self.ec2.describe_volumes(Filters=[
            {"Name": f"tag:{INSTALLATION_TAG}", "Values": [self.installation]},
            {"Name": "tag:CloudDevJob", "Values": [job_id]}])["Volumes"]
        if len(existing) > 1:
            raise ValueError("Ambiguous replacement volume")
        if not existing and not create:
            return None
        volume = existing[0] if existing else self.ec2.create_volume(
            AvailabilityZone=original["AvailabilityZone"], Size=size, Encrypted=True,
            VolumeType="gp3", ClientToken=job_id,
            TagSpecifications=[{"ResourceType":"volume", "Tags":[self.tag,
                {"Key":"CloudDevJob","Value":job_id}]}])
        if (volume["VolumeId"] == self.volume or not volume.get("Encrypted")
                or volume["AvailabilityZone"] != original["AvailabilityZone"] or volume["Size"] != size
                or self.tag not in volume.get("Tags", [])):
            raise ValueError("Replacement volume ownership/encryption mismatch")
        return volume

    def pair(self, instance_id, job_id, command_id=None):
        if command_id:
            try:
                invocation = self.ssm.get_command_invocation(CommandId=command_id, InstanceId=instance_id)
            except Exception as exc:
                if getattr(exc, "response", {}).get("Error", {}).get("Code") == "InvocationDoesNotExist":
                    return None, command_id
                raise
            if invocation["Status"] in {"Pending","InProgress","Delayed","Cancelling"}:
                return None, command_id
            if invocation["Status"] == "Success":
                name = invocation.get("StandardOutputContent", "").strip()
                if re.fullmatch(r"[a-z0-9.-]+\.ts\.net", name):
                    return name, command_id
            from clouddev.tailscale import PAIR_ERRORS
            reason = re.search(r"(?m)^CLOUDDEV2_PAIR_ERROR:([a-z-]+)$", invocation.get("StandardErrorContent", ""))
            return ("failed:"+reason.group(1) if reason and reason.group(1) in PAIR_ERRORS else "failed"), command_id
        result = self.ssm.send_command(InstanceIds=[instance_id], DocumentName=self.env["PAIR_DOCUMENT"],
            Parameters={"JobId":[job_id]}, TimeoutSeconds=300, Comment="CloudDevServer2 private enrollment")
        return None, result["Command"]["CommandId"]

    def delete_retained(self,kind,resource_id):
        if kind=="snapshot":
            if not re.fullmatch(r"snap-[0-9a-f]+",resource_id):
                raise ValueError("Invalid snapshot")
            describe=lambda:self.ec2.describe_snapshots(SnapshotIds=[resource_id],OwnerIds=["self"])["Snapshots"]
            delete=lambda:self.ec2.delete_snapshot(SnapshotId=resource_id)
            missing={"InvalidSnapshot.NotFound"}
            ready="completed"
        elif kind=="volume":
            if resource_id==self.volume or not re.fullmatch(r"vol-[0-9a-f]+",resource_id):
                raise ValueError("Invalid retained volume")
            describe=lambda:self.ec2.describe_volumes(VolumeIds=[resource_id])["Volumes"]
            delete=lambda:self.ec2.delete_volume(VolumeId=resource_id)
            missing={"InvalidVolume.NotFound"}
            ready="available"
        else:
            raise ValueError("Unsupported resource type")
        try:
            found=describe()
        except Exception as exc:
            if getattr(exc,"response",{}).get("Error",{}).get("Code") in missing:
                return True
            raise
        if not found:
            # Absence from the exact request means the prior deletion finished.
            return True
        if len(found)!=1 or self.tag not in found[0].get("Tags",[]) or not found[0].get("Encrypted"):
            raise ValueError("Retained resource ownership/encryption mismatch")
        if found[0]["State"]!=ready:
            return False
        try:
            delete()
        except Exception as exc:
            if getattr(exc,"response",{}).get("Error",{}).get("Code") not in missing:
                raise
        return False  # confirm absence on a later invocation

    def discover_models(self,instance_id,provider,command_id=None):
        if command_id:
            try:result=self.ssm.get_command_invocation(CommandId=command_id,InstanceId=instance_id)
            except Exception as exc:
                if getattr(exc,"response",{}).get("Error",{}).get("Code")=="InvocationDoesNotExist":return None,command_id
                raise
            if result["Status"] in {"Pending","InProgress","Delayed","Cancelling"}:return None,command_id
            if result["Status"]!="Success":return False,command_id
            try:
                from clouddev.providers import MODEL_PATTERN
                models=json.loads(result["StandardOutputContent"])
                if not isinstance(models,list) or len(models)>80 or not all(isinstance(m,str) and re.fullmatch(MODEL_PATTERN,m) for m in models):return False,command_id
                return models,command_id
            except (ValueError,TypeError,KeyError):return False,command_id
        command=self.ssm.send_command(InstanceIds=[instance_id],DocumentName=self.env["DISCOVERY_DOCUMENT"],
            Parameters={"Provider":[provider]},TimeoutSeconds=90,Comment="CloudDevServer2 provider model discovery")
        return None,command["Command"]["CommandId"]

    def configure_providers(self,instance_id,job_id,proposal,command_id=None):
        if command_id:
            try:result=self.ssm.get_command_invocation(CommandId=command_id,InstanceId=instance_id)
            except Exception as exc:
                if getattr(exc,"response",{}).get("Error",{}).get("Code")=="InvocationDoesNotExist":return None,command_id
                raise
            if result["Status"] in {"Pending","InProgress","Delayed","Cancelling"}:return None,command_id
            if result["Status"]=="Success" and result.get("StandardOutputContent","").strip()=="ready":return True,command_id
            match=re.search(r"(?m)^CLOUDDEV2_PROVIDER_ERROR:([a-z-]+)$",result.get("StandardErrorContent",""))
            return ("failed:"+match[1] if match and match[1] in PROVIDER_ERRORS else False),command_id
        encoded=base64.b64encode(json.dumps(proposal,separators=(",",":")).encode()).decode()
        if not 4<=len(encoded)<=32768:raise ValueError("Provider settings size invalid")
        command=self.ssm.send_command(InstanceIds=[instance_id],DocumentName=self.env["PROVIDERS_DOCUMENT"],
            Parameters={"JobId":[job_id],"Settings":[encoded]},TimeoutSeconds=600,Comment="CloudDevServer2 AI provider configuration")
        return None,command["Command"]["CommandId"]

    def install_codex(self,instance_id,command_id=None):
        if command_id:
            try:invocation=self.ssm.get_command_invocation(CommandId=command_id,InstanceId=instance_id)
            except Exception as exc:
                if getattr(exc,"response",{}).get("Error",{}).get("Code")=="InvocationDoesNotExist":return None,command_id
                raise
            if invocation["Status"] in {"Pending","InProgress","Delayed","Cancelling"}:return None,command_id
            output=invocation.get("StandardOutputContent","").strip()
            if invocation["Status"]=="Success" and re.fullmatch(r"codex [0-9]+\.[0-9]+\.[0-9]+",output):
                return output.split()[1],command_id
            return False,command_id
        result=self.ssm.send_command(InstanceIds=[instance_id],DocumentName=self.env["CODEX_DOCUMENT"],
            TimeoutSeconds=600,Comment="CloudDevServer2 verified Codex setup")
        return None,result["Command"]["CommandId"]

    def install_hub(self,instance_id,command_id=None):
        if not command_id:
            result=self.ssm.send_command(InstanceIds=[instance_id],DocumentName=self.env["HUB_DOCUMENT"],
                TimeoutSeconds=300,Comment="CloudDevServer2 private development hub")
            return None,result["Command"]["CommandId"]
        try:invocation=self.ssm.get_command_invocation(CommandId=command_id,InstanceId=instance_id)
        except Exception as exc:
            if getattr(exc,"response",{}).get("Error",{}).get("Code")=="InvocationDoesNotExist":return None,command_id
            raise
        if invocation["Status"] in {"Pending","InProgress","Delayed","Cancelling"}:return None,command_id
        output=invocation.get("StandardOutputContent","").strip()
        if invocation["Status"]=="Success" and re.fullmatch(r"hub [0-9a-f]{16}",output):
            return output.split()[1],command_id
        return False,command_id

    def apply_features(self, instance_id, settings, command_id=None):
        from clouddev.state import checksum
        if not command_id:
            encoded=base64.b64encode(json.dumps(settings,separators=(",",":")).encode()).decode()
            if not 1<=len(encoded)<=4096:raise ValueError("Feature settings size invalid")
            result=self.ssm.send_command(InstanceIds=[instance_id],DocumentName=self.env["FEATURE_DOCUMENT"],
                Parameters={"Settings":[encoded]},TimeoutSeconds=600,Comment="CloudDevServer2 optional feature policy")
            return None,result["Command"]["CommandId"]
        try: invocation=self.ssm.get_command_invocation(CommandId=command_id,InstanceId=instance_id)
        except Exception as exc:
            if getattr(exc,"response",{}).get("Error",{}).get("Code")=="InvocationDoesNotExist":return None,command_id
            raise
        if invocation["Status"] in {"Pending","InProgress","Delayed","Cancelling"}:return None,command_id
        return invocation["Status"]=="Success" and invocation.get("StandardOutputContent","").strip()=="features "+checksum(settings),command_id

    def request_idle_stop(self,instance_id):
        return self.ssm.send_command(InstanceIds=[instance_id],DocumentName=self.env["IDLE_DOCUMENT"],
            TimeoutSeconds=60,Comment="Recheck workspace inactivity before optional stop")

    def hourly_price(self,region,instance_type):
        """Public Linux shared-tenancy on-demand list price; fail closed on ambiguity."""
        from decimal import Decimal, InvalidOperation
        if not self.pricing:return None
        filters={"regionCode":region,"instanceType":instance_type,"operatingSystem":"Linux",
            "tenancy":"Shared","preInstalledSw":"NA","capacitystatus":"Used","licenseModel":"No License required"}
        page=self.pricing.get_products(ServiceCode="AmazonEC2",Filters=[
            {"Type":"TERM_MATCH","Field":k,"Value":v} for k,v in filters.items()],MaxResults=100)
        if page.get("NextToken"):return None
        values=set()
        for raw in page.get("PriceList",[]):
            product=json.loads(raw)
            if product.get("product",{}).get("productFamily")!="Compute Instance":continue
            for term in product.get("terms",{}).get("OnDemand",{}).values():
                for dim in term.get("priceDimensions",{}).values():
                    if dim.get("unit")=="Hrs" and dim.get("beginRange")=="0" and dim.get("endRange")=="Inf":
                        try:
                            x=Decimal(dim.get("pricePerUnit",{}).get("USD","invalid"))
                            if x.is_finite() and 0<x<1000:values.add(float(x))
                        except (InvalidOperation,TypeError):pass
        return values.pop() if len(values)==1 else None

    def instance_prices(self,region):
        """Fetch all selectable regional Linux on-demand prices in a bounded query."""
        from clouddev.config import INSTANCE_TYPES
        from decimal import Decimal, InvalidOperation
        if not self.pricing:return {}
        filters={"regionCode":region,"operatingSystem":"Linux","tenancy":"Shared",
            "preInstalledSw":"NA","capacitystatus":"Used","licenseModel":"No License required",
            "productFamily":"Compute Instance"}
        request={"ServiceCode":"AmazonEC2","Filters":[
            {"Type":"TERM_MATCH","Field":k,"Value":v} for k,v in filters.items()]+[
            {"Type":"ANY_OF","Field":"instanceType","Value":",".join(sorted(INSTANCE_TYPES))}],"MaxResults":100}
        values={}
        for _ in range(3):
            page=self.pricing.get_products(**request)
            for raw in page.get("PriceList",[]):
                item=json.loads(raw);product=item.get("product",{})
                size=product.get("attributes",{}).get("instanceType")
                if size not in INSTANCE_TYPES or product.get("productFamily")!="Compute Instance":continue
                for term in item.get("terms",{}).get("OnDemand",{}).values():
                    for dim in term.get("priceDimensions",{}).values():
                        if dim.get("unit")!="Hrs" or dim.get("beginRange")!="0" or dim.get("endRange")!="Inf":continue
                        try:
                            price=Decimal(dim.get("pricePerUnit",{}).get("USD","invalid"))
                            if price.is_finite() and 0<price<1000:values.setdefault(size,set()).add(float(price))
                        except (InvalidOperation,TypeError):pass
            if not page.get("NextToken"):
                return {size:rates.pop() for size,rates in values.items() if len(rates)==1}
            request["NextToken"]=page["NextToken"]
        return {}  # An incomplete catalogue is not a verified quote.

    def gp3_price(self,region):
        """Regional gp3 storage price per GB-month; never infer on ambiguity."""
        from decimal import Decimal, InvalidOperation
        if not self.pricing:return None
        filters={"regionCode":region,"volumeApiName":"gp3","productFamily":"Storage"}
        page=self.pricing.get_products(ServiceCode="AmazonEC2",Filters=[
            {"Type":"TERM_MATCH","Field":k,"Value":v} for k,v in filters.items()],MaxResults=100)
        if page.get("NextToken"):return None
        values=set()
        for raw in page.get("PriceList",[]):
            product=json.loads(raw)
            if product.get("product",{}).get("productFamily")!="Storage":continue
            for term in product.get("terms",{}).get("OnDemand",{}).values():
                for dim in term.get("priceDimensions",{}).values():
                    if dim.get("unit")=="GB-Mo" and dim.get("beginRange")=="0" and dim.get("endRange")=="Inf":
                        try:
                            x=Decimal(dim.get("pricePerUnit",{}).get("USD","invalid"))
                            if x.is_finite() and 0<x<100:values.add(float(x))
                        except (InvalidOperation,TypeError):pass
        return values.pop() if len(values)==1 else None

    def retained_storage(self,volume_ids):
        """Only summarize the installation's explicitly retained encrypted disks."""
        ids=sorted(set(volume_ids))
        if not ids:return 0
        if len(ids)>100:return None
        rows=self.ec2.describe_volumes(VolumeIds=ids).get("Volumes",[])
        if sorted(row["VolumeId"] for row in rows)!=ids:return None
        if any(self.tag not in row.get("Tags",[]) or not row.get("Encrypted") or row.get("VolumeType")!="gp3" or type(row.get("Size")) is not int for row in rows):return None
        return sum(row["Size"] for row in rows)

    def standard_credits(self,instance_id):
        result=self.ec2.modify_instance_credit_specification(InstanceCreditSpecifications=[
            {"InstanceId":instance_id,"CpuCredits":"standard"}])
        return (not result.get("UnsuccessfulInstanceCreditSpecifications") and
                any(row.get("InstanceId")==instance_id for row in result.get("SuccessfulInstanceCreditSpecifications",[])))

    def notify_completion(self,count):
        if self.sns and self.env.get("AGENT_TOPIC"):
            self.sns.publish(TopicArn=self.env["AGENT_TOPIC"],Subject="CloudDevServer2 agent update",
                Message=f"{count} Codex turn(s) finished. Open your private Development Hub to review outcomes.")
            return True
        return False

    def diagnostics(self,instance_id,command_id=None):
        if not command_id:
            result=self.ssm.send_command(InstanceIds=[instance_id],DocumentName=self.env["DIAGNOSTICS_DOCUMENT"],
                TimeoutSeconds=60,Comment="CloudDevServer2 private service health")
            return None,result["Command"]["CommandId"]
        try:
            invocation=self.ssm.get_command_invocation(CommandId=command_id,InstanceId=instance_id)
        except Exception as exc:
            if getattr(exc,"response",{}).get("Error",{}).get("Code")=="InvocationDoesNotExist":
                return None,command_id
            raise
        if invocation["Status"] in {"Pending","InProgress","Delayed","Cancelling"}:
            return None,command_id
        if invocation["Status"]!="Success":
            return False,command_id
        try:
            data=json.loads(invocation["StandardOutputContent"])
            safe={}
            for name in ("dev-opencode","dev-code-server","dev-files","tailscaled","dev-imds-guard","bootstrap"):
                if data.get(name) in ("active","inactive","ready","not ready"):
                    safe[name]=data[name]
            for name in ("workspace_disk_used_percent","root_disk_used_percent"):
                if type(data.get(name)) is int and 0<=data[name]<=100:
                    safe[name]=data[name]
            if len(safe)!=8:return False,command_id
            for name in ("clouddev-ai","clouddev-ai-token.timer"):
                if data.get(name) in ("active","inactive"):safe[name]=data[name]
            for name,low,high in (("memory_used_percent",0,100),("memory_total_mib",1,10485760),("cpu_count",1,4096)):
                value=data.get(name)
                if type(value) is int and low<=value<=high:safe[name]=value
            load=data.get("load_1m")
            if type(load) in (float,int) and 0<=load<=100000:safe["load_1m"]=load
            version=data.get("codex_version")
            if isinstance(version,str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+",version):safe["codex_version"]=version
            activity=data.get("hub_activity")
            if isinstance(activity,dict) and all(type(activity.get(k)) is bool for k in ("known","idle")) and all(type(activity.get(k)) is int and 0<=activity[k]<=limit for k,limit in (("agents",40),("previews",4),("completed",10**12))):
                safe["hub_activity"]={k:activity[k] for k in ("known","idle","agents","previews","completed")}
            if isinstance(data.get("ai_usage"),dict):
                from clouddev.providers import PROVIDERS
                usage=data["ai_usage"];rows=usage.get("providers",{})
                fields=("requests","throttled","reserved_tokens","reported_input_tokens","reported_output_tokens","reported_requests")
                if isinstance(rows,dict) and usage.get("month") and re.fullmatch(r"[0-9]{4}-[0-9]{2}",str(usage["month"])):
                    safe["ai_usage"]={"month":usage["month"],"providers":{name:{k:row[k] for k in fields} for name,row in rows.items() if name in PROVIDERS and isinstance(row,dict) and all(type(row.get(k)) is int and 0<=row[k]<=10**15 for k in fields)}}
                    day=usage.get("day")
                    if isinstance(day,str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",day) and day[:7]==usage["month"]:
                        safe["ai_usage"]["day"]=day
                        for name,row in safe["ai_usage"]["providers"].items():
                            count=rows[name].get("daily_reserved_tokens")
                            if type(count) is int and 0<=count<=row["reserved_tokens"]:row["daily_reserved_tokens"]=count
            return safe,command_id
        except (ValueError,TypeError,KeyError):
            return False,command_id

    def tool_update(self,instance_id,digest,command_id=None):
        if command_id:
            try:
                invocation=self.ssm.get_command_invocation(CommandId=command_id,InstanceId=instance_id)
            except Exception as exc:
                if getattr(exc,"response",{}).get("Error",{}).get("Code")=="InvocationDoesNotExist":
                    return None,command_id
                raise
            if invocation["Status"] in {"Pending","InProgress","Delayed","Cancelling"}:
                return None,command_id
            return invocation["Status"]=="Success",command_id
        result=self.ssm.send_command(InstanceIds=[instance_id],DocumentName=self.env["TOOL_DOCUMENT"],
            Parameters={"Digest":[digest]},TimeoutSeconds=600,Comment="CloudDevServer2 verified tool update")
        return None,result["Command"]["CommandId"]

    def health(self, instance_id, command_id=None):
        if command_id:
            try:
                invocation = self.ssm.get_command_invocation(CommandId=command_id, InstanceId=instance_id)
            except Exception as exc:
                if getattr(exc, "response", {}).get("Error", {}).get("Code") == "InvocationDoesNotExist":
                    return None, command_id
                raise
            if invocation["Status"] == "Success":
                output = invocation.get("StandardOutputContent", "").strip()
                return (output if output in {"ready","failed"} else "initializing"), None
            if invocation["Status"] in {"Pending", "InProgress", "Delayed", "Cancelling"}:
                return None, command_id
            return "initializing", None
        infos = self.ssm.describe_instance_information(Filters=[{"Key": "InstanceIds", "Values": [instance_id]}])
        if not any(x["PingStatus"] == "Online" for x in infos["InstanceInformationList"]):
            return None, None
        command = self.ssm.send_command(InstanceIds=[instance_id], DocumentName=self.env["HEALTH_DOCUMENT"],
            TimeoutSeconds=60, Comment="CloudDevServer2 bootstrap health")["Command"]
        return None, command["CommandId"]


def step(state, workspace, now):
    """One bounded reconciliation step. May perform at most a few AWS calls."""
    from clouddev.state import active, meter, iso, checksum, schedule_backup, promote_update, RESET_ACTIONS
    from clouddev.features import desired, effective, DEFAULT
    out = copy.deepcopy(state)
    instance = workspace.owned_instances()
    iid = instance["InstanceId"] if instance else None
    power = instance["State"]["Name"] if instance else "absent"
    out["power"] = power
    # Never adopt a resource created outside an in-flight install. A failed install
    # can resume when its job is still active; unrelated tagged hosts are refused.
    job = active(out)
    resetting = bool(job and job["action"] in RESET_ACTIONS)
    installing = bool(job and (job["action"] == "install" or resetting and job.get("reset_phase") == "install"))
    if iid and iid != out["instance_id"]:
        tags = {t["Key"]: t["Value"] for t in instance.get("Tags", [])}
        if not installing or job["status"] != "running" or job["id"] != tags.get("CloudDevJob"):
            raise ValueError("Unexpected workspace identity; manual recovery required")
        out["instance_id"] = iid
    config = out["config"]
    flags = effective(desired(out))
    running = power in {"running", "pending", "stopping"}
    out = meter(out, now, running)
    if running and not out.get("session_start"):
        out["session_start"] = iso(now)
    if not running:
        out["session_start"] = None
        out.pop("stop_at",None)
        out.pop("idle_since",None)
    session = (now - datetime.fromisoformat(out["session_start"])).total_seconds() if out.get("session_start") else 0
    limit = out["runtime_seconds"] >= config["monthly_runtime_hours"] * 3600
    def clean_pair():
        if job and job.get("action")=="pair-tailscale":
            try:workspace.ssm.delete_parameter(Name=f"/clouddev2/{workspace.installation}/pair/{job['id']}")
            except Exception:pass
    if out.get("stop_requested"):
        if iid and power in {"running","pending"}:
            workspace.ec2.stop_instances(InstanceIds=[iid])
            out["power"]="stopping"
            return out
        if power=="stopping" or (resetting and iid and job.get("reset_phase")=="destroy" and job.get("step")=="terminating") or (resetting and power=="shutting-down") or (not iid and installing and job["status"]=="running" and (out.get("instance_id") or (now-datetime.fromisoformat(out["stop_requested"]["at"])).total_seconds()<180)):
            return out
        if resetting and job["status"] == "running" and job.get("reset_phase") == "clear-credentials":
            # Complete the bounded credential cleanup even when stopping;
            # do not launch a replacement server.
            try:
                workspace.ssm.delete_parameter(Name=f"/clouddev2/{workspace.installation}/providers/provider-credentials")
            except Exception as exc:
                if getattr(exc, "response", {}).get("Error", {}).get("Code") != "ParameterNotFound":
                    job.update(error="Stopped before old AI credential cleanup; reconnect providers with new credentials")
        if resetting and job["status"] == "running" and job.get("reset_phase") == "prepare":
            replacement = workspace.fresh_volume(job["id"], job["proposed"]["config"]["workspace_gb"], create=False)
            if replacement:
                out["retained_volumes"] = list(dict.fromkeys([replacement["VolumeId"], *out.get("retained_volumes", [])]))
        if resetting and not iid and job.get("reset_phase") == "destroy":
            # If termination already happened, clear old identity; the original
            # disk remains the active workspace for a subsequent install.
            out["instance_id"] = None
            for key in ("tailnet_dns", "tailscale_auto_attempt", "features_applied", "feature_policy_ready", "tool_versions", "hub_version"):
                out.pop(key, None)
        if job and job["action"] in RESET_ACTIONS | {"install","start","pair-tailscale","stop","configure-providers","update-tool","install-codex","install-hub","configure-features","schedule-stop","cancel-scheduled-stop"}:
            clean_pair()
            active(out).update(status="cancelled" if job["status"] in {"queued","awaiting-approval"} else "failed",
                step="emergency-stop",error=job.get("error") or "Stopped at operator request")
        out.pop("stop_requested",None)
        out.pop("stop_at",None)
        return out
    scheduled=bool(out.get("stop_at") and now>=datetime.fromisoformat(out["stop_at"]))
    if iid and power in {"running", "pending"} and (limit or session >= config["max_session_hours"] * 3600 or scheduled):
        workspace.ec2.stop_instances(InstanceIds=[iid])
        out["power"] = "stopping"
        out.pop("stop_at",None)
        if job and job["status"] == "running" and job["action"] not in {"update-backend","rollback-backend","update-infrastructure","rollback-infrastructure","configure-infrastructure"}:
            clean_pair()
            active(out).update(status="failed", step="scheduled-stop" if scheduled else "runtime-limit", error="Scheduled stop reached" if scheduled else "Runtime allowance reached")
        return out
    # The stop/runtime guards above always run first. Promote just one persisted
    # approved update, then let the ordinary worker/updater handle it.
    if not active(out) and out.get("update_queue"):
        return promote_update(out,now)
    job = active(out)
    if job:out.pop("idle_since",None)
    if not job:
        # Once per instance (explicit retries remain available). The runtime and
        # emergency-stop guards have already run; never start a stopped server.
        lock=out.get("tailscale_setup_lock") or {}
        if (iid and power=="running" and out.get("tailscale_federation") and not out.get("tailnet_dns")
                and out.get("tailscale_auto_attempt")!=iid and getattr(workspace,"sts",None)
                and (not lock or now.timestamp()-lock.get("at",0)>=90)):
            import uuid
            from clouddev.state import new_request
            out,_=new_request(out,"pair-tailscale",str(uuid.uuid4()),"system",{"mode":"federated"},now)
            out["tailscale_auto_attempt"]=iid
            return out
        if workspace.env.get("BUDGET_MANAGED")=="true":
            from clouddev.budgeting import reconcile
            synced=reconcile(out,workspace.budgets,workspace.env,now)
            if synced!=out.get("budget_sync"):
                out["budget_sync"]=synced
                return out  # keep billing calls bounded; other work resumes next tick
        out=schedule_backup(out,now)
        if not active(out) and flags["cost_insights"] and workspace.env.get("PRICE_LOOKUP")=="true":
            last=out.get("compute_price_checked_at")
            identity=config["region"]+"/"+config["instance_type"]
            if not last or out.get("compute_price_schema")!=1 or out.get("compute_price_identity")!=identity or (now-datetime.fromisoformat(last)).total_seconds()>=86400:
                out["compute_price_checked_at"]=iso(now);out["compute_price_identity"]=identity
                out["compute_price_schema"]=1
                out.pop("compute_price_usd",None);out.pop("compute_alternatives",None)
                try:
                    prices=workspace.instance_prices(config["region"]) if not config.get("hourly_compute_cents") or flags["sizing_advice"] else {}
                    if isinstance(prices,dict) and prices:
                        out["compute_catalog"]={"region":config["region"],"checked_at":iso(now),"prices":prices}
                except Exception:pass
                catalog=out.get("compute_catalog",{})
                prices=catalog.get("prices",{}) if catalog.get("region")==config["region"] else {}
                if not config.get("hourly_compute_cents") and config["instance_type"] in prices:
                    out["compute_price_usd"]=prices[config["instance_type"]]
                out["compute_alternatives"]={size:price for size,price in prices.items()
                    if flags["sizing_advice"] and size!=config["instance_type"]}
                try:
                    storage=workspace.gp3_price(config["region"]) if not config.get("gp3_monthly_mills_per_gib") else None
                    if storage is not None:out["storage_price_usd"]=storage
                except Exception:pass
        if not active(out) and flags["cost_insights"] and workspace.env.get("PRICE_LOOKUP")=="true":
            retained=sorted(out.get("retained_volumes",[]))
            last=out.get("retained_storage_checked_at")
            if out.get("retained_storage_ids")!=retained or not last or (now-datetime.fromisoformat(last)).total_seconds()>=86400:
                out["retained_storage_checked_at"]=iso(now)
                out["retained_storage_ids"]=retained
                out.pop("retained_storage_gb",None)
                try:
                    size=workspace.retained_storage(retained)
                    if type(size) is int and size>=0:out["retained_storage_gb"]=size
                except Exception:pass
        if not active(out) and iid and power=="running" and workspace.env.get("DIAGNOSTICS_DOCUMENT"):
            last=out.get("diagnostic_attempt_at") or out.get("diagnostic_at")
            needs_activity=flags["hub"] and ((flags["docker"] and config.get("idle_minutes")) or (flags["codex"] and config.get("notify_agent_completion")))
            configured=config.get("diagnostic_interval_minutes",5)
            diagnostic_interval=300 if needs_activity else max(300 if flags["usage_display"] or flags["cost_insights"] else 900, configured*60)
            if out.get("diagnostic_command") or ((configured or needs_activity) and (not last or (now-datetime.fromisoformat(last)).total_seconds()>=diagnostic_interval)):
                result,command=workspace.diagnostics(iid,out.get("diagnostic_command"))
                if result is None:out["diagnostic_command"]=command
                else:
                    out.pop("diagnostic_command",None);out["diagnostic_attempt_at"]=iso(now)
                    if isinstance(result,dict):
                        previous_check=out.get("diagnostic_at")
                        if previous_check and (now-datetime.fromisoformat(previous_check)).total_seconds()>600:out.pop("idle_since",None)
                        out["diagnostic_at"]=iso(now)
                        out["ai_usage"]=result.pop("ai_usage",None)
                        out["diagnostics"]=result
                        if flags["sizing_advice"] and "memory_used_percent" in result and "load_1m" in result and "memory_total_mib" in result:
                            history=out.get("sizing_samples",[])
                            history=[x for x in history if x.get("type")==config["instance_type"]][-11:]
                            history.append({"type":config["instance_type"],"memory_mib":round(result["memory_used_percent"]*result["memory_total_mib"]/100),"load":result["load_1m"]})
                            out["sizing_samples"]=history
                        activity=result.get("hub_activity",{})
                        if activity.get("known"):
                            count=activity["completed"]
                            previous=out.get("agent_completion_cursor",0 if config.get("notify_agent_completion") else count)
                            if flags["hub"] and flags["codex"] and config.get("notify_agent_completion") and count>previous:
                                try:
                                    if workspace.notify_completion(count-previous):out["agent_completion_cursor"]=count
                                except Exception:pass # notification is best-effort, retry next diagnostic
                            else:out["agent_completion_cursor"]=count
                        if flags["hub"] and flags["docker"] and config.get("idle_minutes",0) and activity.get("known") and activity.get("idle") and workspace.env.get("IDLE_DOCUMENT"):
                            since=out.setdefault("idle_since",iso(now))
                            if (now-datetime.fromisoformat(since)).total_seconds()>=config["idle_minutes"]*60:
                                workspace.request_idle_stop(iid)
                                out.pop("idle_since",None)
                                out["idle_stop_requested_at"]=iso(now)
                        else:out.pop("idle_since",None)
                    else:out.pop("idle_since",None)
        return out
    if job["action"] in {"update-backend","rollback-backend","update-infrastructure","rollback-infrastructure","configure-infrastructure"}: 
        return out  # independent immutable updater owns this job
    if job["status"] == "awaiting-approval":
        if (now - datetime.fromisoformat(job["created"])).total_seconds() > 1800:
            job.update(status="cancelled", step="plan-expired")
            if job["action"]=="configure-providers" and job["proposed"]["rotate"]:
                try:workspace.ssm.delete_parameter(Name=f"/clouddev2/{workspace.installation}/providers/stage/{job['id']}")
                except Exception:pass
        return out
    if job.get("status") == "queued":
        if job.get("plan_digest"):
            if (checksum(job["plan"]) != job["plan_digest"]
                    or job["config_revision"] != out["config_revision"]
                    or job["instance_id"] != out["instance_id"] or not job.get("approved_by")
                    or (resetting and out.get("volume_id") != job["plan"].get("volume_id"))
                    or (now - datetime.fromisoformat(job["created"])).total_seconds() > 1800):
                job.update(status="failed", step="stale-plan", error="Plan no longer valid")
                if job["action"]=="configure-providers" and job["proposed"]["rotate"]:
                    try:workspace.ssm.delete_parameter(Name=f"/clouddev2/{workspace.installation}/providers/stage/{job['id']}")
                    except Exception:pass
                return out
        if job["action"]=="install" and workspace.env.get("BUDGET_MANAGED")=="true":
            out["budget_approved"]=True
        if resetting:
            if limit:
                job.update(status="failed", step="runtime-limit", error="Monthly runtime allowance reached; workspace unchanged")
                return out
            job["reset_phase"] = "destroy"
        job.update(status="running", step="begin")
        return out  # persist before making side effects
    action = job["action"]
    if resetting:
        phase = job.get("reset_phase")
        if phase == "prepare":
            if iid or workspace.volume != job["plan"]["volume_id"]:
                raise ValueError("Workspace changed during reset")
            volume = workspace.fresh_volume(job["id"], job["proposed"]["config"]["workspace_gb"])
            job["step"] = "creating-fresh-storage"
            if volume["State"] == "error":
                job.update(status="failed", step="failed", error="Fresh disk creation failed; previous disk retained")
            elif volume["State"] == "available":
                out["retained_volumes"] = list(dict.fromkeys([workspace.volume, *out.get("retained_volumes", [])]))
                out["volume_id"] = volume["VolumeId"]
                for name in ("config", "features", "ai"):
                    out[name] = copy.deepcopy(job["proposed"][name])
                out["config_revision"] += 1
                out.pop("model_catalog", None)
                # Persist the new disk and settings before launching anything.
                job.update(reset_phase="clear-credentials" if workspace.env.get("RESET_PROVIDER_CREDENTIALS") == "true" else "install", step="begin")
            return out
        if phase == "clear-credentials":
            try:
                workspace.ssm.delete_parameter(Name=f"/clouddev2/{workspace.installation}/providers/provider-credentials")
            except Exception as exc:
                if getattr(exc, "response", {}).get("Error", {}).get("Code") != "ParameterNotFound":
                    raise
            job.update(reset_phase="install", step="begin", provider_finished=True)
            return out
        if phase not in {"destroy", "install"}:
            raise ValueError("Invalid reset phase")
        action = "destroy-workspace" if phase == "destroy" else "install"
    def done(message):
        if resetting and action == "destroy-workspace":
            job.update(reset_phase="prepare" if job["action"] == "factory-reset" else "install", step="begin")
            return

        job.update(status="succeeded", step=message, completed=iso(now))
    def fail(message):
        job.update(status="failed", step="failed", error=message, completed=iso(now))
    def reconcile_features(settings):
        """A pending policy is applied on start/install or an approved live change.
        Never claim success until the bounded fixed SSM document confirms it."""
        if not workspace.env.get("FEATURE_DOCUMENT"):
            if settings == DEFAULT and action in {"install","start"}:return True
            fail("Feature support requires the current management stack; update it first")
            return False
        if not out.get("feature_policy_ready"):
            if not job.get("hub_finished"):
                result, command=workspace.install_hub(iid,job.get("hub_command"))
                job.update(hub_command=command,step="preparing-feature-aware-hub")
                if result is None:return None
                if result is False:
                    fail("Hub setup deferred; stop active agents or previews and retry")
                    return False
                job["hub_finished"]=True
                out["hub_version"]=result
            elif out.get("hub_setup_error"):
                fail("Feature-aware Hub setup was unsuccessful; retry Settings")
                return False
            out["feature_policy_ready"]=True
        # Skip downloading Codex if the operator disabled its managed feature.
        if settings["codex"] and not out.get("tool_versions",{}).get("codex") and not job.get("codex_finished") and workspace.env.get("CODEX_DOCUMENT"):
            result,command=workspace.install_codex(iid,job.get("codex_command"))
            job.update(codex_command=command,step="installing-optional-codex")
            if result is None:return None
            job["codex_finished"]=True
            if result is False:out["codex_setup_error"]="Codex unavailable; retry from Workspace."
            else:
                out.setdefault("tool_versions",{})["codex"]=result
                out.pop("codex_setup_error",None)
        result, command=workspace.apply_features(iid,settings,job.get("feature_command"))
        job.update(feature_command=command,step="applying-feature-settings")
        if result is None:return None
        if not result:
            out["feature_policy_ready"]=True
            out.pop("features_applied",None)
            fail("Feature settings not verified; stop active tasks and retry Settings")
            return False
        out["features_applied"]=dict(settings)
        out["feature_policy_ready"]=True
        out.pop("hub_setup_error",None)
        return True

    if action == "install":
        if limit:
            fail("Monthly runtime allowance reached")
        elif not iid:
            if out.get("instance_id") and job["step"] == "launching":
                return out  # EC2 describe is eventually consistent
            elif job["step"] != "begin":
                fail("Workspace disappeared while provisioning")
            else:
                if not workspace.resize_volume(config["workspace_gb"]):
                    job["step"] = "resizing-storage"
                    # Remain resumable until the volume is ready.
                    job["step"] = "begin"
                else:
                    out["instance_id"] = workspace.launch(config, job["id"])
                    job["step"] = "launching"
        elif power in {"pending", "running"}:
            if not workspace.attach(iid):
                job["step"] = "attaching-storage"
            elif power == "running":
                health, command = ("ready",job.get("health_command")) if job.get("provider_command") or job.get("codex_command") or job.get("codex_finished") or job.get("hub_command") or job.get("hub_finished") else workspace.health(iid, job.get("health_command"))
                job["health_command"] = command
                job["step"] = "initializing-tools"
                if health == "ready" or job.get("provider_command"):
                    # Optional tool setup is a separate fixed SSM operation,
                    # so failure never makes OpenCode/VS Code inaccessible.
                    if flags["codex"] and workspace.env.get("CODEX_DOCUMENT") and not job.get("codex_finished"):
                        result,command=workspace.install_codex(iid,job.get("codex_command"))
                        job.update(codex_command=command,step="installing-codex")
                        if result is None:return out
                        job["codex_finished"]=True
                        if result is False:out["codex_setup_error"]="Codex unavailable; retry from Workspace."
                        else:
                            out.setdefault("tool_versions",{})["codex"]=result
                            out.pop("codex_setup_error",None)
                    if workspace.env.get("HUB_DOCUMENT") and not job.get("hub_finished"):
                        result,command=workspace.install_hub(iid,job.get("hub_command"))
                        job.update(hub_command=command,step="installing-hub")
                        if result is None:return out
                        job["hub_finished"]=True
                        if result is False:out["hub_setup_error"]="Hub unavailable; retry from Workspace."
                        else:
                            out["hub_version"]=result;out.pop("hub_setup_error",None)
                    if (out.get("ai",{}).get("providers") or job["action"] == "factory-reset") and not job.get("provider_finished"):
                        success,command=workspace.configure_providers(iid,job["id"],{"config":out["ai"],"rotate":None},job.get("provider_command"))
                        job.update(provider_command=command,step="restoring-ai-settings")
                        if success is False or isinstance(success,str):
                            fail("Workspace ready but restoring AI providers failed: "+provider_error(success));return out
                        if success is None:return out
                        job["provider_finished"]=True
                    if workspace.env.get("FEATURE_DOCUMENT") and out.get("features_applied") != desired(out):
                        if reconcile_features(desired(out)) is not True:return out
                    done("Workspace ready; Tailscale enrollment required")
                elif health == "failed":
                    fail("Workspace bootstrap failed; inspect SSM recovery logs")
        else:
            fail("Workspace stopped before provisioning completed")
    elif action == "start":
        if not iid:
            fail("Workspace not found")
        elif limit:
            fail("Monthly runtime allowance reached")
        elif power == "stopped":
            if instance.get("InstanceType",config["instance_type"]).startswith("t3") and workspace.env.get("STANDARD_CREDITS")=="true":
                if not workspace.standard_credits(iid):
                    fail("Could not confirm standard CPU-credit mode; retry start")
                    return out
            workspace.ec2.start_instances(InstanceIds=[iid])
            job["step"] = "starting"
        elif power == "running":
            if workspace.env.get("FEATURE_DOCUMENT") and "features" in out and out.get("features_applied") != desired(out):
                health,command=workspace.health(iid,job.get("health_command"))
                job["health_command"]=command
                if health=="failed":fail("Workspace bootstrap failed");return out
                if health!="ready":return out
                if reconcile_features(desired(out)) is not True:return out
            done("Workspace running")
    elif action=="configure-features":
        settings=job["proposed"]
        if not workspace.env.get("FEATURE_DOCUMENT"):
            fail("Update the management stack before changing feature settings")
        elif not iid or power=="stopped":
            out["features"]=settings
            out["config_revision"]+=1
            done("Feature settings saved; applied on next start or install")
        elif power=="running":
            # Persist intent before dispatch; retain it if application fails so
            # Settings can show the discrepancy and the operator can retry.
            if out.get("features") != settings:
                out["features"]=settings
                out["config_revision"]+=1
                return out
            if reconcile_features(settings) is True:done("Feature settings applied")
        else:fail("Wait for the workspace to start or stop")
    elif action=="schedule-stop":
        if power!="running":fail("Workspace must be running")
        else:
            out["stop_at"]=iso(now+timedelta(minutes=job["proposed"]["minutes"]))
            done("Automatic stop scheduled")
    elif action=="cancel-scheduled-stop":
        out.pop("stop_at",None)
        done("Scheduled stop cancelled")
    elif action == "stop":
        out.pop("stop_at",None)
        if not iid or power == "stopped":
            done("Workspace stopped")
        elif power in {"pending", "running"}:
            workspace.ec2.stop_instances(InstanceIds=[iid])
            job["step"] = "stopping"
    elif action == "configure-recommended":
        from clouddev.state import recommended_setup
        from clouddev.budgeting import settings as budget_settings
        if iid or out.get("instance_id") or power!="absent":
            fail("Recommended settings are only available before installation")
        elif job["proposed"]!=recommended_setup(out):
            fail("Recommended setup no longer matches the approved plan")
        else:
            proposal=job["proposed"]
            # No resource creation, resizing, billing action, or provider change.
            # Installation approval handles the actual budget reconciliation.
            if budget_settings(proposal["config"])!=budget_settings(config):
                out.pop("budget_sync",None)
            out["config"]=proposal["config"]
            out["features"]=proposal["features"]
            if not out.get("ai",{}).get("providers"):
                from clouddev.providers import initial
                out["ai"]={**out.get("ai",initial()),"concurrency":proposal["ai_concurrency"]}
            for key in ("compute_price_checked_at","compute_price_identity","compute_price_usd","storage_price_usd","compute_alternatives","sizing_samples","diagnostic_attempt_at","idle_since"):
                out.pop(key,None)
            out["config_revision"]+=1
            done("Recommended settings saved; review and install when ready")
    elif action == "configure-budget":
        from clouddev.budgeting import validate
        out["config"]={**config,**validate(job["proposed"])}
        out["budget_approved"]=True
        out.pop("budget_sync",None)
        out["config_revision"]+=1
        done("Budget preferences saved; alert synchronization continues automatically")
    elif action == "configure":
        desired = job["proposed"]
        if desired["enable_ergo"] and workspace.env.get("ERGO_ALLOWED") != "true":
            fail("Ergo was not authorized at setup")
        elif iid and power != "stopped":
            fail("Stop workspace before changing its configuration")
        elif not workspace.resize_volume(desired["workspace_gb"]):
            job["step"] = "resizing-storage"
        else:
            if iid and instance["InstanceType"] != desired["instance_type"]:
                workspace.ec2.modify_instance_attribute(InstanceId=iid, InstanceType={"Value": desired["instance_type"]})
                job["step"] = "changing-instance-type"
            else:
                if iid and desired["instance_type"].startswith("t3") and workspace.env.get("STANDARD_CREDITS")=="true":
                    if not workspace.standard_credits(iid):
                        fail("Could not confirm standard CPU-credit mode; retry before starting")
                        return out
                if any(desired.get(key)!=config.get(key) for key in ("hourly_compute_cents","gp3_monthly_mills_per_gib","instance_type","region")):
                    for key in ("compute_price_checked_at","compute_price_identity","compute_price_usd","storage_price_usd","compute_alternatives","sizing_samples"):
                        out.pop(key,None)
                if desired.get("diagnostic_interval_minutes",5)!=config.get("diagnostic_interval_minutes",5):
                    out.pop("diagnostic_attempt_at",None)
                    out.pop("idle_since",None)
                from clouddev.budgeting import settings as budget_settings
                if budget_settings(desired)!=budget_settings(config):
                    out["budget_approved"]=True
                    out.pop("budget_sync",None)
                out["config"] = desired
                out["config_revision"] += 1
                done("Configuration saved")
    elif action == "backup":
        if power != "stopped":
            fail("Stop workspace for a consistent backup")
        else:
            snap = workspace.snapshot(job["id"])
            job["step"] = "snapshot-" + snap["State"]
            if snap["State"] == "completed":
                if snap["SnapshotId"] not in out["snapshots"]:
                    out["snapshots"] = [snap["SnapshotId"]] + out["snapshots"]
                out["last_backup"]=iso(now)
                done("Backup completed")
            elif snap["State"] == "error":
                fail("Snapshot failed")
    elif action == "destroy-workspace":
        if not iid:
            if resetting and (not job.get("reset_backup") or job["reset_backup"] not in out["snapshots"]):
                fail("Original server disappeared before a verified backup; recover the retained workspace disk")
                return out
            if resetting and workspace.volume_info()["State"] != "available":
                return out
            out["instance_id"] = None
            out.pop("tailnet_dns", None)
            out.pop("tailscale_auto_attempt", None)
            out.pop("tool_versions",None)
            out.pop("hub_version",None)
            out.pop("feature_policy_ready",None)
            out.pop("features_applied",None)
            out.pop("hub_setup_error",None)
            out.pop("agent_completion_cursor",None)
            out.pop("sizing_samples",None)
            out.pop("diagnostics",None)
            out.pop("diagnostic_at",None)
            out.pop("diagnostic_attempt_at",None)
            out.pop("diagnostic_command",None)
            out.pop("codex_setup_error",None)
            done("Compute destroyed; workspace disk retained")
        elif power == "stopped":
            # Backup and disk retention precede disabling termination protection.
            snap = workspace.snapshot(job["id"])
            if snap["State"] != "completed":
                job["step"] = "backup-before-destroy"
                if snap["State"] == "error":
                    fail("Required backup failed")
            else:
                if resetting and job.get("reset_backup") != snap["SnapshotId"]:
                    job["reset_backup"] = snap["SnapshotId"]
                    if snap["SnapshotId"] not in out["snapshots"]:
                        out["snapshots"] = [snap["SnapshotId"]] + out["snapshots"]
                    out["last_backup"] = iso(now)
                    return out  # backup receipt must survive termination
                volume = workspace.volume_info()
                if volume["State"] == "in-use":
                    attachments = volume.get("Attachments", [])
                    if len(attachments) != 1 or attachments[0]["InstanceId"] != iid:
                        raise ValueError("Unexpected volume attachment")
                    if attachments[0]["State"] == "attached":
                        workspace.ec2.detach_volume(VolumeId=workspace.volume, InstanceId=iid)
                    job["step"] = "detaching-retained-storage"
                elif volume["State"] == "available":
                    if snap["SnapshotId"] not in out["snapshots"]:
                        out["snapshots"] = [snap["SnapshotId"]] + out["snapshots"]
                    workspace.ec2.modify_instance_attribute(InstanceId=iid, DisableApiTermination={"Value": False})
                    workspace.ec2.terminate_instances(InstanceIds=[iid])
                    job["step"] = "terminating"
        elif power in {"running", "pending"}:
            workspace.ec2.stop_instances(InstanceIds=[iid])
            job["step"] = "stopping-before-backup"
    elif action == "pair-tailscale":
        from clouddev.tailscale import PAIR_ERRORS, federated_key
        if power != "running":
            clean_pair()
            fail("Workspace must be running for enrollment")
        else:
            out["tailscale_auto_attempt"]=iid
            name=f"/clouddev2/{workspace.installation}/pair/{job['id']}"
            if (job.get("proposed") or {}).get("mode")=="federated" and not job.get("pair_key_staged"):
                try:
                    trust=out.get("tailscale_federation")
                    if not trust or not getattr(workspace,"sts",None):
                        raise ValueError("Workload federation is not configured in this deployment.")
                    # Create once; if a previous state commit was interrupted,
                    # do not overwrite the still-valid key.
                    try:
                        key=federated_key(workspace.sts,trust,workspace.installation)
                        workspace.ssm.put_parameter(Name=name,Value=key,Type="SecureString",Overwrite=False)
                    except Exception as exc:
                        if getattr(exc,"response",{}).get("Error",{}).get("Code")!="ParameterAlreadyExists":
                            raise
                    job["pair_key_staged"]=True
                    job["step"]="enrollment-key-prepared"
                except ValueError as exc:
                    fail(str(exc))
                except Exception:
                    fail("Could not stage a short-lived enrollment key; check the updated runner permissions.")
                return out
            result, command = workspace.pair(iid, job["id"], job.get("pair_command"))
            job["pair_command"] = command
            job["step"] = "enrolling-private-network"
            if result and result.startswith("failed"):
                try:
                    workspace.ssm.delete_parameter(Name=name)
                except Exception:
                    pass
                code=result.partition(":")[2]
                fail(PAIR_ERRORS.get(code,"Enrollment failed; if the machine is connected, retry without a key. Check tag, HTTPS and tailnet policy."))
            elif result:
                out["tailnet_dns"] = result
                done("Private connections enabled")
    elif action == "restore":
        if iid:
            fail("Compute must be destroyed before restoring")
        else:
            volume = workspace.restore(job["proposed"]["snapshot_id"], job["id"], config["workspace_gb"])
            job["step"] = "restoring-" + volume["State"]
            if volume["State"] == "available":
                if out.get("volume_id") != volume["VolumeId"]:
                    out["retained_volumes"] = [workspace.volume] + out.get("retained_volumes", [])
                out["volume_id"] = volume["VolumeId"]
                out["config"]["workspace_gb"] = volume["Size"]
                out["config_revision"] += 1
                done("Backup restored; previous volume retained")
            elif volume["State"] == "error":
                fail("Restore volume failed")
    elif action in {"delete-backup","delete-retained-volume"}:
        snapshot=action=="delete-backup"
        key,field,kind=("snapshots","snapshot_id","snapshot") if snapshot else ("retained_volumes","volume_id","volume")
        resource_id=job["proposed"][field]
        if resource_id not in out.get(key,[]) or (not snapshot and resource_id==out.get("volume_id")):
            fail("Retained resource no longer matches the plan")
        elif workspace.delete_retained(kind,resource_id):
            out[key].remove(resource_id)
            done("Retained resource deleted")
        else:
            job["step"]="waiting-for-deletion"
    elif action=="discover-models":
        if power!="running":fail("Workspace must remain running")
        else:
            provider=job["proposed"]["provider"]
            result,command=workspace.discover_models(iid,provider,job.get("command_id"))
            job.update(command_id=command,step="fetching-model-catalog")
            if result is False:fail("Model list unavailable; check credential or provider availability")
            elif isinstance(result,list):
                out.setdefault("model_catalog",{})[provider]=result
                done("Provider catalogue updated")
    elif action=="configure-providers":
        if power!="running":fail("Workspace must remain running")
        elif "bedrock" in job["proposed"]["config"]["providers"] and workspace.env.get("ERGO_ALLOWED")=="false":
            if job["proposed"]["rotate"]:
                try:workspace.ssm.delete_parameter(Name=f"/clouddev2/{workspace.installation}/providers/stage/{job['id']}")
                except Exception:pass
            fail(PROVIDER_ERRORS["bedrock-disabled"])
        else:
            result,command=workspace.configure_providers(iid,job["id"],job["proposed"],job.get("command_id"))
            job.update(command_id=command,step="applying-ai-settings")
            if result is True:
                out["ai"]=job["proposed"]["config"]
                done("Provider settings updated")
            elif result is False or isinstance(result,str):
                if job["proposed"]["rotate"]:
                    try:workspace.ssm.delete_parameter(Name=f"/clouddev2/{workspace.installation}/providers/stage/{job['id']}")
                    except Exception:pass
                fail(provider_error(result))
    elif action=="diagnose":
        if power!="running":
            fail("Workspace must be running")
        else:
            result,command=workspace.diagnostics(iid,job.get("command_id"))
            job.update(command_id=command,step="checking-services")
            if result is False:
                fail("Private health check failed")
            elif result:
                out["ai_usage"]=result.pop("ai_usage",None)
                out["diagnostics"]=result
                out["diagnostic_at"]=iso(now)
                done("Workspace health updated")
    elif action=="install-hub":
        if power!="running" or not workspace.env.get("HUB_DOCUMENT"):fail("Start workspace and install the hub infrastructure first")
        else:
            result,command=workspace.install_hub(iid,job.get("command_id"))
            job.update(command_id=command,step="installing-hub")
            if result is False:
                out["hub_setup_error"]="Hub update deferred or failed; existing Files retained. Stop agent and preview tasks, then retry."
                fail("Hub installation not completed")
            elif isinstance(result,str):
                out["hub_version"]=result;out.pop("hub_setup_error",None)
                done("Private Development Hub ready")
    elif action=="install-codex":
        if power!="running":fail("Workspace must remain running")
        else:
            result,command=workspace.install_codex(iid,job.get("command_id"))
            job.update(command_id=command,step="installing-codex")
            if result is False:
                out["codex_setup_error"]="Codex unavailable; retry from Workspace."
                fail("Codex setup failed; existing tools are unchanged")
            elif isinstance(result,str):
                out.setdefault("tool_versions",{})["codex"]=result
                out.pop("codex_setup_error",None)
                done("Codex ready; sign in privately over SSH or VS Code")
    elif action=="update-tool":
        if power!="running":
            fail("Workspace must remain running for a tool update")
        else:
            proposal=job["proposed"]
            status,command=workspace.tool_update(iid,proposal["digest"],job.get("command_id"))
            job.update(command_id=command,step="updating-tool")
            if status is True:
                out.setdefault("tool_versions",{})[proposal["tool"]]=proposal["tool_version"]
                if proposal["tool"]=="codex":out.pop("codex_setup_error",None)
                done("Tool updated and service restarted")
            elif status is False:
                fail("Tool update failed; previous service retained where possible")
    elif action in {"update-controller","rollback-controller"}:
        digest = job["proposed"]["digest"]
        current = out.get("controller_release","builtin")
        version=job["proposed"].get("version")
        if digest!="builtin" and not version:
            version=workspace.releases.load(digest)["version"]
        workspace.releases.activate(digest)
        out["controller_release"] = digest
        out["controller_release_identity"] = {"digest":digest,"version":version}
        if current!=digest:
            out["controller_history"] = ([current]+[x for x in out.get("controller_history",[]) if x not in {current,digest}])[:10]
        done("Controller release activated; reload to use it")
    else:
        fail("Unsupported action")
    return out
