const $ = id => document.getElementById(id);
const config = await fetch("/config.json", {cache:"no-store"}).then(r=>r.json());
$("installation").textContent = config.installation;
const tokenKey = "cd2.session", oauthKey = "cd2.oauth";
const base64url = bytes => btoa(String.fromCharCode(...bytes)).replace(/\+/g,"-").replace(/\//g,"_").replace(/=+$/,"");
const random = () => base64url(crypto.getRandomValues(new Uint8Array(32)));
let token = sessionStorage.getItem(tokenKey), state = null, updating=false, busy=false, usageAt=0;
const redirect = location.origin + (location.pathname.startsWith("/recovery")?"/recovery":"/");
async function signIn() {
  const verifier=random(), state=random();
  sessionStorage.setItem(oauthKey,JSON.stringify({verifier,state}));
  const hash=base64url(new Uint8Array(await crypto.subtle.digest("SHA-256",new TextEncoder().encode(verifier))));
  const query=new URLSearchParams({client_id:config.clientId,response_type:"code",scope:"openid",redirect_uri:redirect,
    code_challenge:hash,code_challenge_method:"S256",state});
  location.assign(config.authOrigin+"/oauth2/authorize?"+query);
}
async function exchange() {
  const params=new URLSearchParams(location.search);
  if(!params.has("code")&&!params.has("error"))return;
  const saved=JSON.parse(sessionStorage.getItem(oauthKey)||"null");
  sessionStorage.removeItem(oauthKey);
  history.replaceState(null,"",redirect);
  if(!saved||saved.state!==params.get("state")||!params.has("code"))throw Error("Sign-in session expired. Try again.");
  const result=await fetch(config.authOrigin+"/oauth2/token",{method:"POST",headers:{"Content-Type":"application/x-www-form-urlencoded"},
    body:new URLSearchParams({grant_type:"authorization_code",client_id:config.clientId,code:params.get("code"),redirect_uri:redirect,code_verifier:saved.verifier})});
  if(!result.ok)throw Error("Sign-in failed. Try again.");
  const data=await result.json();token=data.access_token;
  if(!token)throw Error("Missing session token");
  // Browser session only. Refresh token is session-only; no long-lived AWS credentials are stored.
  sessionStorage.setItem(tokenKey,token);
  if(data.refresh_token)sessionStorage.setItem("cd2.refresh",data.refresh_token);
}
function logout() {
  token=null;sessionStorage.removeItem(tokenKey);sessionStorage.removeItem("cd2.refresh");
  location.assign(config.authOrigin+"/logout?"+new URLSearchParams({client_id:config.clientId,logout_uri:redirect}));
}
$("signin").onclick=signIn;$("signout").onclick=logout;
function notice(message){$("notice").hidden=!message;$("notice").textContent=message||"";}
function login(message){$("login").hidden=false;$("dashboard").hidden=true;$("navigation").hidden=true;$("signout").hidden=true;$("login-error").textContent=message||"";}
async function refreshToken(){
  const refresh=sessionStorage.getItem("cd2.refresh");if(!refresh)return false;
  const response=await fetch(config.authOrigin+"/oauth2/token",{method:"POST",headers:{"Content-Type":"application/x-www-form-urlencoded"},
    body:new URLSearchParams({grant_type:"refresh_token",client_id:config.clientId,refresh_token:refresh})});
  if(!response.ok)return false;const data=await response.json();if(!data.access_token)return false;
  token=data.access_token;sessionStorage.setItem(tokenKey,token);return true;
}
async function api(path,body,retried=false) {
  const response=await fetch((location.pathname.startsWith("/recovery")?"/api/recovery/":"/api/")+path,{method:body===undefined?"GET":"POST",cache:"no-store",
    headers:{Authorization:"Bearer "+token,"Content-Type":"application/json"},body:body===undefined?undefined:JSON.stringify(body)});
  if(response.status===401){if(!retried&&await refreshToken())return api(path,body,true);sessionStorage.removeItem(tokenKey);sessionStorage.removeItem("cd2.refresh");token=null;login("Your session expired. Sign in again.");throw Error("Session expired");}
  const result=await response.json();
  if(!response.ok)throw Error(result.error||"Request failed");
  return result;
}
function element(tag,text,klass){const n=document.createElement(tag);n.textContent=text;if(klass)n.className=klass;return n;}
const actions={install:"Install workspace",start:"Start workspace",stop:"Stop workspace",configure:"Update settings",backup:"Backup", "destroy-workspace":"Destroy compute","pair-tailscale":"Tailscale enrollment",restore:"Restore backup","update-controller":"Controller update","rollback-controller":"Controller rollback","update-backend":"Backend update","rollback-backend":"Backend rollback","update-tool":"Workspace tool update",diagnose:"Health check","install-codex":"Install or retry Codex","install-hub":"Install or update Development Hub","schedule-stop":"Schedule automatic stop","cancel-scheduled-stop":"Cancel scheduled stop","delete-backup":"Delete backup","delete-retained-volume":"Delete retained disk","configure-providers":"AI provider configuration","discover-models":"Discover provider models","update-infrastructure":"Infrastructure update","rollback-infrastructure":"Infrastructure rollback"};
const terminal=new Set(["succeeded","failed","cancelled"]);
function renderJob(job,controls){
  const box=element("div","","job");box.append(element("h3",actions[job.action]||job.action),element("p",job.status+" · "+job.step));
  if(job.error)box.append(element("p",job.error));
  if(controls&&job.status==="awaiting-approval"){
    const details=job.plan.proposed?Object.entries(job.plan.proposed).filter(([k,v])=>v!==job.plan.current[k]).map(([k,v])=>k+": "+(job.plan.current[k]??"—")+" → "+v).join("\n"):"";
    if(["configure-providers","update-infrastructure","rollback-infrastructure"].includes(job.action)){
      box.append(element("div","Current:\n"+JSON.stringify(job.plan.current,null,2)+"\n\nProposed:\n"+JSON.stringify(job.plan.proposed.config||job.plan.proposed.settings||job.plan.proposed,null,2),"changes"));
      if(job.action==="configure-providers")box.append(element("p","OpenCode may restart. The provider key is not included in the plan."));
      if(job.action.includes("infrastructure"))box.append(element("p","Shorter log retention may permanently expire older logs. The active workspace disk is not changed."));
    }else if(details)box.append(element("div",details,"changes"));
    if(["delete-backup","delete-retained-volume"].includes(job.action))box.append(element("p","Permanent deletion. Verify the resource ID; this cannot be undone."));
    if(job.action==="configure")box.append(element("p","Settings are saved while stopped. Optional services and Hub agent limits are reconciled on the next controller start; disabling Docker or the Hub can stop workload services, but does not delete files."));
    if(job.action==="install-hub")box.append(element("p","Installs the bundled, private workspace hub. Stop active agents and previews first. Files remains available if setup fails."));
    if(job.action==="install-codex")box.append(element("p","Install the pinned, checksum-verified Codex CLI in your persistent developer home. Existing verified versions and ongoing tools are retained."));
    if(job.action==="restore")box.append(element("p","Restore to a new encrypted volume. The original disk is retained and billed."));
    if(job.action==="destroy-workspace")box.append(element("p","This destroys the instance and root disk after a backup. The separate workspace data volume is retained."));
    const row=element("div","","actions"), approve=element("button","Approve plan","primary"),cancel=element("button","Cancel");
    approve.onclick=()=>{const destructive=["destroy-workspace","restore","delete-backup","delete-retained-volume","update-infrastructure","rollback-infrastructure"].includes(job.action);if(destructive&&!confirm("Approve this operation? Review the resource and data-retention description first."))return;mutate("approve",{id:job.id,digest:job.plan_digest,confirm:destructive});};
    cancel.onclick=()=>mutate("cancel",{id:job.id});row.append(approve,cancel);box.append(row);
  } else if(controls&&(job.status==="queued"||(["update-backend","rollback-backend"].includes(job.action)&&["prepare","publish","health-check"].includes(job.step)))){
    const cancel=element("button","Cancel");cancel.onclick=()=>mutate("cancel",{id:job.id});box.append(cancel);
  }
  return box;
}
const settingsDefaults={enable_vscode:true,enable_docker:true,enable_development_hub:true,auto_install_codex:true,enable_price_lookup:true,enable_sizing_advice:true,diagnostic_interval_minutes:5,gp3_monthly_mills_per_gib:0,agent_concurrency:1};
const groups=[
 ["Compute and storage",[
 ["instance_type","Instance type","select",["m7i-flex.large","t3a.medium","t3a.large","t3a.xlarge","t3a.2xlarge","t3.medium","t3.large","t3.xlarge","t3.2xlarge"]],
 ["root_gb","Root disk (GiB; fresh workspace)","number",20,16384],["workspace_gb","Workspace disk (GiB; grow only)","number",20,16384],
 ["max_session_hours","Session limit (hours; fresh workspace)","number",1,24],["monthly_runtime_hours","Monthly runtime (hours; fresh workspace)","number",1,60],
 ["agent_concurrency","Maximum concurrent Hub agents","number",1,8]]],
 ["Optional features",[
 ["enable_vscode","Run VS Code browser service","checkbox"],["enable_docker","Run rootless Docker","checkbox"],
 ["enable_development_hub","Run Development Hub (Files stays available)","checkbox"],
 ["auto_install_codex","Automatically install Codex on a fresh workspace","checkbox"],
 ["enable_ergo","Authorize Ergo in workspace (requires installation permission and fresh workspace)","checkbox"],
 ["diagnostic_interval_minutes","Automatic health and AI usage refresh (minutes; 0 = manual, min 5)","number",0,120],
 ["notify_agent_completion","Email for Codex turn completion","checkbox"],
 ["enable_price_lookup","Automatically look up AWS list prices","checkbox"],
 ["enable_sizing_advice","Collect and compare instance-sizing advice","checkbox"]]],
 ["Spending and backups",[
 ["monthly_budget_usd","Monthly budget alert (USD)","number",1,100000],["ergo_monthly_budget_usd","Bedrock alert (USD)","number",1,100000],
 ["idle_minutes","Idle stop (minutes; 0 disables, minimum 15; requires Hub, Docker and 5-minute diagnostics)","number",0,240],
 ["hourly_compute_cents","EC2 hourly price override in US cents (0 = AWS list price)","number",0,100000],
 ["gp3_monthly_mills_per_gib","Regional gp3 monthly USD per GiB × 1,000 (0 = unknown; e.g. 93 means $0.093)","number",0,10000],
 ["backup_interval_hours","Scheduled backup interval (hours; 0 disables, min 24)","number",0,168],["backup_limit","Pause scheduled backups after this many recorded snapshots","number",1,30]]]
];
const fields=groups.flatMap(([,items])=>items);
let renderedConfigRevision=null;
function renderConfig(){
  if(renderedConfigRevision===state.config_revision)return;
  renderedConfigRevision=state.config_revision;const form=$("config-form");form.replaceChildren();
  const economy=element("button","Use lightweight preset","quiet");economy.type="button";
  economy.onclick=()=>{
    const values={enable_vscode:false,enable_docker:false,enable_development_hub:false,auto_install_codex:false,
      enable_price_lookup:false,enable_sizing_advice:false,diagnostic_interval_minutes:0,idle_minutes:0,notify_agent_completion:false};
    for(const [name,value] of Object.entries(values)){const field=form.elements.namedItem(name);if(field.type==="checkbox")field.checked=value;else field.value=value;}
    notice("Lightweight preset selected. Files, OpenCode, SSH, power controls and hard runtime limits stay available. Review before saving.");
  };
  form.append(economy,element("p","The lightweight preset turns off optional background services and automatic diagnostics. It does not change your storage, budget, backup policy or hard runtime limits."));
  for(const [heading,items] of groups){
    form.append(element("h2",heading));
    for(const [name,label,type,min,max] of items){
      const wrapper=element("label",label);let input;
      if(type==="select"){input=document.createElement("select");for(const value of min){const op=element("option",value);op.value=value;input.append(op);}}
      else{input=document.createElement("input");input.type=type;if(type==="number"){input.min=min;input.max=max;input.required=true;input.step=1;}}
      const current=state.config[name]??settingsDefaults[name];
      input.name=name;if(type==="checkbox")input.checked=!!current;else input.value=current??(type==="number"?0:"");
      if(state.instance_id&&["root_gb","max_session_hours","monthly_runtime_hours","enable_ergo"].includes(name))input.disabled=true;
      wrapper.append(input);form.append(wrapper);
    }
  }
  const save=element("button","Review changes","primary");save.type="submit";save.id="save-config";form.append(save);
  form.onsubmit=e=>{e.preventDefault();const next={...state.config};for(const [name,,type] of fields){
    const field=form.elements.namedItem(name);if(field.disabled)continue;next[name]=type==="checkbox"?field.checked:type==="number"?Number(field.value):field.value;
  }submitJob("configure",next);};
}
function feature(name){return state.config[name]??settingsDefaults[name];}
function connectionOptions(includePreviews=false){
  const options=[["OpenCode",8446],["Files",8447]];
  if(feature("enable_vscode"))options.push(["VS Code",8445]);
  if(feature("enable_development_hub")&&state.hub_version){
    options.push(["Development Hub",8447,"/hub"]);
    if(includePreviews)for(let n=1;n<=4;n++)options.push(["Preview "+n,8447+n,""]);
  }
  return options;
}
function renderSettingsSummary(){
  const identity=$("config-identity");identity.replaceChildren(element("p","AWS region: "+state.config.region),element("p","Bedrock source region: "+state.config.bedrock_region),element("p","Installation: "+config.installation),element("p","Workspace state: "+(state.power||"absent")));
  const summary=$("settings-links");summary.replaceChildren();
  const urls=[["Controller",location.origin+"/"],["Recovery controller",location.origin+"/recovery"]];
  if(state.tailnet_dns&&/^[a-z0-9.-]+\.ts\.net$/.test(state.tailnet_dns)){
    for(const [name,port,path] of connectionOptions(true))urls.push([name,"https://"+state.tailnet_dns+":"+port+(path||"")]);
    urls.push(["SSH / ShellFish","dev@"+state.tailnet_dns+":22"]);
  }
  for(const [name,url] of urls){
    const row=element("div","","job");row.append(element("strong",name));
    if(url.startsWith("https://")||url.startsWith("http://")){const link=element("a",url);link.href=url;link.rel="noreferrer";link.target="_blank";const para=element("p","");para.append(link);row.append(para);}
    else row.append(element("p",url));
    const copy=element("button","Copy","quiet");copy.onclick=async()=>{try{await navigator.clipboard.writeText(url);notice("Address copied.");}catch{notice("Clipboard unavailable; select the address to copy.");}};row.append(copy);summary.append(row);
  }
  const desired=Object.fromEntries(["enable_vscode","enable_docker","enable_development_hub","agent_concurrency"].map(k=>[k,feature(k)]));
  const applied=state.applied_service_features||{enable_vscode:true,enable_docker:true,enable_development_hub:true,agent_concurrency:1};
  if(state.instance_id&&(state.feature_reconciliation_pending||Object.keys(desired).some(k=>desired[k]!==applied[k])))summary.append(element("p","Optional service settings saved but not yet reconciled. Last confirmed: "+JSON.stringify(applied)+". Start through this controller, and check Activity."));
  const hours=(state.runtime_seconds||0)/3600, rate=state.config.hourly_compute_cents/100||state.compute_price_usd||0;
  const storage=(state.config.workspace_gb||0)+(state.instance_id?(state.config.root_gb||0):0);
  const gp3=feature("gp3_monthly_mills_per_gib")/1000;
  const rows=[
    ["EC2 compute estimate (month to date)",rate?"$"+(hours*rate).toFixed(2):"Unknown – use hourly price override or price lookup"],
    ["Provisioned active disks",storage+" GiB · "+(gp3?"$"+(storage*gp3).toFixed(2)+"/month estimated":"set regional gp3 rate for monthly estimate")],
    ["Retained storage",(state.retained_volumes||[]).length+" extra volume(s), "+(state.snapshots||[]).length+" recorded snapshot(s) · additional charges possible"],
    ["Always-on management","State, cached releases, request processing and logs remain when EC2 stops. No dedicated release signing key."],
    ["External AI","Separate provider invoices; AWS Bedrock is included in the reported AWS total."]
  ];
  $("cost-breakdown").replaceChildren(...rows.map(([label,value])=>{const row=element("div","","job");row.append(element("strong",label),element("p",value));return row;}));
}
$("settings-ai").onclick=()=>document.querySelector('[data-page="ai"]').click();
$("settings-updates").onclick=()=>document.querySelector('[data-page="maintenance"]').click();
function render(){
  const live=state.jobs.find(j=>!terminal.has(j.status));
  const power=state.power||"absent";
  $("power").textContent=power==="absent"?"Not installed":power.charAt(0).toUpperCase()+power.slice(1);
  $("server-detail").textContent=state.instance_id?state.config.instance_type+" · "+state.config.region:"Install your private development workspace.";
  $("connection").textContent="Connected";
  $("runtime").textContent=((state.runtime_seconds||0)/3600).toFixed(1)+" h";
  $("runtime-limit").textContent="of "+state.config.monthly_runtime_hours+" hours";
  $("runtime-progress").value=Math.min(100,(state.runtime_seconds||0)/(state.config.monthly_runtime_hours*36));
  $("budget").textContent="$"+state.config.monthly_budget_usd;
  $("active-job").replaceChildren(live?renderJob(live,true):element("p","No operation running."));
  $("history").replaceChildren(...state.jobs.map(j=>renderJob(j,false)));
  $("snapshots").replaceChildren(...(state.snapshots||[]).map(s=>{
    const row=element("div","","job");row.append(element("p",s));
    const restore=element("button","Review restore");restore.disabled=!!live||!!state.instance_id;
    restore.onclick=()=>mutate("jobs",{id:crypto.randomUUID(),action:"restore",snapshot_id:s});
    const remove=element("button","Review deletion","danger");remove.disabled=!!live;remove.onclick=()=>mutate("jobs",{id:crypto.randomUUID(),action:"delete-backup",snapshot_id:s});
    row.append(restore,remove);return row;
  }));
  $("retained-volumes").replaceChildren(...(state.retained_volumes||[]).map(v=>{
    const row=element("div","","job");row.append(element("p",v));
    const remove=element("button","Review deletion","danger");remove.disabled=!!live;remove.onclick=()=>mutate("jobs",{id:crypto.randomUUID(),action:"delete-retained-volume",volume_id:v});row.append(remove);return row;
  }));
  const links=$("links");links.replaceChildren();
  if(state.tailnet_dns&&/^[a-z0-9.-]+\.ts\.net$/.test(state.tailnet_dns)){
    for(const [name,port,path] of connectionOptions()){
      const a=element("a",name);a.href="https://"+state.tailnet_dns+":"+port+(path||"");a.target="_blank";a.rel="noreferrer";links.append(a);
    }
    links.append(element("p","SSH: dev@"+state.tailnet_dns+" · port 22"));
  }
  $("stop-now").hidden=!(!!live&&["running","pending","stopping"].includes(power)||live?.action==="install");
  $("stop-now").disabled=!!state.stop_requested;
  $("setup-panel").hidden=!!state.tailnet_dns&&!!state.ai?.default;
  $("setup-step").textContent=!state.instance_id?"1. Review settings, then install your workspace.":power!=="running"?"2. Start the workspace before private enrollment.":state.tailnet_dns?"3. Connect an AI provider and choose your default model.":"2. Enroll Tailscale to unlock OpenCode, VS Code, files and SSH.";
  $("setup-next").disabled=!!live||["pending","stopping"].includes(power);
  $("setup-next").onclick=()=>{if(!state.instance_id)document.querySelector('[data-page="settings"]').click();else if(power==="stopped")submitJob("start");else document.querySelector(state.tailnet_dns?'[data-page="ai"]':'[data-page="workspace"]').click();};
  const versions=state.backend_versions||{},history=state.backend_history||{};
  $("backend-versions").textContent="API Lambda: "+(versions.api||"built-in")+" · Worker Lambda: "+(versions.runner||"built-in");
  $("rollback-api").disabled=!!live||!history.api?.length;
  $("rollback-runner").disabled=!!live||!history.runner?.length;
  $("tool-versions").textContent="OpenCode: "+(state.tool_versions?.opencode||"bundled")+" · VS Code: "+(state.tool_versions?.["code-server"]||"bundled")+" · Codex: "+(state.diagnostics?.codex_version||state.tool_versions?.codex||"not yet reported");
  const d=state.diagnostics||{};
  $("diagnostics").textContent=state.diagnostics?Object.entries(d).filter(([k])=>k.startsWith("dev-")||["tailscaled","bootstrap"].includes(k)).map(([key,value])=>key+": "+value).join(" · "):(feature("diagnostic_interval_minutes")?"Health checks refresh automatically while running.":"Automatic diagnostics paused. Use Run health check.");
  $("diagnostic-time").textContent=state.diagnostic_at?"Last reported: "+new Date(state.diagnostic_at).toLocaleString():"No health check yet";
  const metrics=$("machine-health");metrics.replaceChildren();
  for(const [key,label] of [["memory_used_percent","Memory"],["workspace_disk_used_percent","Workspace disk"],["root_disk_used_percent","System disk"]]){
    if(Number.isInteger(d[key])){const row=element("div","","metric-row"),progress=element("progress","");progress.max=100;progress.value=d[key];row.append(element("span",label+" · "+d[key]+"%"),progress);metrics.append(row);}
  }
  if(typeof d.load_1m==="number")metrics.append(element("p","1-minute load: "+d.load_1m+" · "+d.cpu_count+" CPUs · "+Math.round((d.memory_total_mib||0)/1024*10)/10+" GiB RAM"));
  $("codex-state").textContent=state.codex_setup_error||((d.codex_version||state.tool_versions?.codex)?"Installed · "+(d.codex_version||state.tool_versions.codex):"Codex setup has not been verified yet.");
  $("hub-state").textContent=!feature("enable_development_hub")?"Disabled in Settings; Files remains available.":state.hub_setup_error||(state.hub_version?"Installed · "+state.hub_version:"Install the Development Hub on your running workspace.");
  const act=d.hub_activity;
  $("idle-status").textContent=state.config.idle_minutes?(!act?.known?"Idle stop enabled; waiting for reliable activity data":act.idle?"Idle checks clear · waiting for configured interval":"Idle stop blocked by activity or unknown external sessions"):"Idle stop disabled";
  $("agent-activity").textContent=act?.known?act.agents+" active agents · "+act.previews+" assigned previews":"Hub activity not reported";
  const hourly=state.config.hourly_compute_cents||((state.compute_price_usd||0)*100);
  $("compute-estimate").textContent=hourly?"Estimated month-to-date EC2 compute: $"+((state.runtime_seconds||0)/3600*hourly/100).toFixed(2)+" · excludes storage, network, AI and taxes":"AWS list price unavailable. Set an hourly price override in Settings.";
  const samples=state.sizing_samples||[],memory={ "t3a.medium":4096,"t3.medium":4096,"t3a.large":8192,"t3.large":8192 };
  let advice=feature("enable_sizing_advice")?"Collecting load and RAM samples for sizing advice.":"Automatic sizing advice disabled.";
  if(feature("enable_sizing_advice")&&samples.length>=3){
    const peak=Math.max(...samples.map(x=>x.memory_mib)),load=Math.max(...samples.map(x=>x.load));
    const choices=Object.entries(state.compute_alternatives||{}).filter(([k,v])=>memory[k]&&peak<memory[k]*0.65&&hourly>0&&v<hourly/100&&load<0.5).sort((a,b)=>a[1]-b[1]);
    advice=choices.length?"Compare "+choices[0][0]+" ($"+choices[0][1].toFixed(4)+"/h), based on recent low load and memory use. Check burst CPU credits and peak workloads before switching.":peak>(d.memory_total_mib||Infinity)*0.8?"High recent memory usage; consider more RAM if sustained.":"No clear lower-cost instance recommendation from recent measurements.";
  }
  $("sizing-advice").textContent=advice;
  renderSession();

  $("rollback-infra").disabled=!!live||!state.infra_history?.length;
  $("infrastructure-version").textContent="Infrastructure settings: "+(state.infra?.log_retention_days||14)+" days logs · "+(state.infra?.api_rate||10)+" requests/sec API";
  renderAi(live,power);
  $("rollback-controller").disabled=!!live||!state.controller_history?.length;
  $("controller-version").textContent=state.controller_release==="builtin"||!state.controller_release?"Built-in controller":state.controller_release.slice(0,12);
  $("pair-form").hidden=!!state.tailnet_dns||power!=="running"||!!live;

  document.querySelectorAll("[data-action]").forEach(b=>{
    const a=b.dataset.action;b.disabled=!!live||busy||(a==="install"?!!state.instance_id:!state.instance_id)||(a==="start"&&power!=="stopped")||(a==="stop"&&!["running","pending"].includes(power))||(a==="backup"&&power!=="stopped")||(["diagnose","install-codex","install-hub"].includes(a)&&power!=="running")||(a==="install-hub"&&!feature("enable_development_hub"));
  });
  renderConfig();renderSettingsSummary();if($("save-config"))$("save-config").disabled=!!live||busy||!!state.instance_id&&power!=="stopped";
}
function renderSession(){
  const start=state?.session_start?Date.parse(state.session_start):NaN;
  const running=state?.power==="running"&&Number.isFinite(start);
  $("session-panel").hidden=!running;
  if(!running)return;
  const elapsed=Math.max(0,(Date.now()-start)/1000);
  const stopAt=state.stop_at?Date.parse(state.stop_at):Infinity;
  const remaining=Math.max(0,Math.min(state.config.max_session_hours*3600-elapsed,state.config.monthly_runtime_hours*3600-(state.runtime_seconds||0),(stopAt-Date.now())/1000));
  $("stop-schedule").textContent=Number.isFinite(stopAt)?"Scheduled stop: "+new Date(stopAt).toLocaleString():"Optional earlier automatic stop; never extends your runtime limits.";
  $("cancel-schedule").hidden=!Number.isFinite(stopAt);
  $("cancel-schedule").disabled=$("schedule-stop").disabled=busy||state.jobs.some(j=>!terminal.has(j.status));
  const minutes=Math.floor(remaining/60);
  $("session-cost").textContent=(state.config.hourly_compute_cents||state.compute_price_usd)?"Estimated session compute: $"+(elapsed/3600*(state.config.hourly_compute_cents/100||state.compute_price_usd)).toFixed(2):"";
  $("session-remaining").textContent=remaining<60?"Less than a minute":Math.floor(minutes/60)+"h "+minutes%60+"m";
}
setInterval(renderSession,15000);
$("schedule-stop").onclick=()=>{const minutes=Number($("stop-delay").value);if(confirm("Automatically power off in "+minutes+" minutes or sooner if a runtime limit is reached? Running tasks will stop."))mutate("jobs",{id:crypto.randomUUID(),action:"schedule-stop",minutes});};
$("cancel-schedule").onclick=()=>submitJob("cancel-scheduled-stop");
document.querySelectorAll("[data-copy]").forEach(b=>b.onclick=async()=>{
  try{await navigator.clipboard.writeText(b.dataset.copy);notice("Command copied.");}
  catch{notice("Clipboard unavailable. Select and copy the displayed command.");}
});
const providerNames={bedrock:"Amazon Bedrock",gemini:"Google Gemini",openai:"OpenAI",anthropic:"Anthropic",openrouter:"OpenRouter",mistral:"Mistral",deepseek:"DeepSeek"};
const aiConfig=()=>structuredClone(state.ai||{providers:{},default:null,concurrency:2,rpm:30,tpm:120000});
function sendAi(config,rotate=null,key=null){return mutate("providers",{id:crypto.randomUUID(),config,rotate,key});}
let aiRendered="";
function loadProviderForm(){
  const name=$("provider-name").value,ai=aiConfig(),item=ai.providers[name];
  $("provider-models").value=(item?.models||[]).join(", ");
  $("provider-context").value=item?.context||128000;$("provider-output").value=item?.output||8192;
  $("provider-key").value="";
  $("provider-key-label").hidden=name==="bedrock";
  $("provider-help").textContent=name==="bedrock"?"Uses the installation's Bedrock inference role. Choose Chat Completions-compatible model IDs.":"Enter a restricted API key issued by "+providerNames[name]+". Connect first, then discover models.";
  renderDiscovered();
}
function renderDiscovered(){
  const list=$("discovered-models"),value=list.value,name=$("provider-name").value,models=state.model_catalog?.[name]||[];
  list.replaceChildren(element("option",models.length?"Choose a discovered model":"No catalogue fetched yet"));
  list.firstChild.value="";
  for(const model of models){const option=element("option",model);option.value=model;list.append(option);}
  if(models.includes(value))list.value=value;
  $("add-discovered").disabled=!models.length;
}
function renderAi(live,power){
  const ai=aiConfig(),editable=!live&&power==="running";
  $("ai-state").textContent=editable?(Object.keys(ai.providers).length?"Manage provider credentials and models.":"Connect a provider to start using AI."):"Start the workspace and wait for active operations to finish.";
  $("save-provider").disabled=!editable;$("save-ai-limits").disabled=!editable;
  const list=$("provider-list");list.replaceChildren();
  for(const [name,item] of Object.entries(ai.providers)){
    const row=element("div","","job");row.append(element("h3",providerNames[name]||name),element("p",item.models.join(", ")||"No models selected"));
    const edit=element("button","Edit"),discover=element("button","Discover models"),remove=element("button","Disconnect","danger");
    for(const b of [edit,discover,remove])b.disabled=!editable;
    edit.onclick=()=>{$("provider-name").value=name;loadProviderForm();$("provider-form").scrollIntoView({block:"start"});};
    discover.onclick=()=>mutate("jobs",{id:crypto.randomUUID(),action:"discover-models",component:name});
    remove.onclick=()=>{if(!confirm("Disconnect "+providerNames[name]+"? This removes the managed credential."))return;const next=aiConfig();delete next.providers[name];if(next.default?.startsWith(name+"/"))next.default=null;sendAi(next);};
    const buttons=element("div","","actions");buttons.append(edit,discover,remove);row.append(buttons);list.append(row);
  }
  const fingerprint=JSON.stringify(ai);
  if(fingerprint!==aiRendered){
    aiRendered=fingerprint;const select=$("default-model");select.replaceChildren(element("option","No managed default"));select.firstChild.value="";
    for(const [name,item] of Object.entries(ai.providers))for(const model of item.models){const option=element("option",providerNames[name]+" / "+model);option.value=name+"/"+model;select.append(option);}
    select.value=ai.default||"";$("ai-concurrency").value=ai.concurrency;$("ai-rpm").value=ai.rpm;$("ai-tpm").value=ai.tpm;
    loadProviderForm();
  }
  renderDiscovered();
  const usage=state.ai_usage;
  const summary=usage?Object.entries(usage.providers||{}).map(([name,v])=>providerNames[name]+": "+v.requests+" requests · "+v.reported_input_tokens+" input / "+v.reported_output_tokens+" output tokens · "+v.throttled+" upstream throttles ("+v.reported_requests+" requests reported token usage)").join("\n")||"No usage recorded":"Usage refreshes while the workspace is running.";
  $("managed-usage").textContent=summary;
  $("ai-usage").textContent=summary;
}
$("provider-name").onchange=loadProviderForm;
$("add-discovered").onclick=()=>{const field=$("provider-models"),selected=$("discovered-models").value;if(selected)field.value=[...new Set([...field.value.split(",").map(s=>s.trim()).filter(Boolean),selected])].join(", ");};
$("provider-form").onsubmit=e=>{
 e.preventDefault();const next=aiConfig(),name=$("provider-name").value,input=$("provider-key"),key=input.value.trim()||null;
 input.value="";const models=[...new Set($("provider-models").value.split(",").map(s=>s.trim()).filter(Boolean))];
 if(name!=="bedrock"&&!next.providers[name]&&!key){notice("Enter a key to connect this provider.");return;}
 next.providers[name]={models,context:Number($("provider-context").value),output:Number($("provider-output").value)};
 if((!next.default||next.default.startsWith(name+"/")&&!models.includes(next.default.slice(name.length+1))))next.default=models.length?name+"/"+models[0]:null;
 sendAi(next,name!=="bedrock"&&key?name:null,name!=="bedrock"?key:null);
};
$("ai-limits").onsubmit=e=>{e.preventDefault();const next=aiConfig();next.default=$("default-model").value||null;next.concurrency=Number($("ai-concurrency").value);next.rpm=Number($("ai-rpm").value);next.tpm=Number($("ai-tpm").value);sendAi(next);};

async function checkCatalog(){
  if(!token)return;
  $("catalog-status").textContent="Checking immutable GitHub Releases…";
  $("release-catalog").replaceChildren();
  try{
    const result=await api("catalog"),list=$("release-catalog");list.replaceChildren();
    $("catalog-status").textContent=result.entries.length?"Signed releases":"No signed releases published yet.";
    for(const item of result.entries){
      const row=element("div","","job");row.append(element("h3",item.component+" · "+item.version),element("p",item.summary));
      const b=element("button","Review update","primary");b.onclick=()=>mutate("catalog-release",{id:crypto.randomUUID(),digest:item.digest});row.append(b);list.append(row);
    }
  }catch(e){$("catalog-status").textContent="Could not verify release catalogue: "+e.message;}
}
$("check-updates").onclick=checkCatalog;
async function saveReleaseSource(value){
  if(!token||busy)return;busy=true;
  try{const result=await api("release-source",{token:value});
    $("release-source-status").textContent=result.connected?"Repository access saved.":"Repository access removed.";
    $("release-catalog").replaceChildren();
    $("catalog-status").textContent="Check for updates when ready.";
  }catch(e){$("release-source-status").textContent=e.message;if(e.message.includes("Fresh sign-in")){const sign=element("button","Sign in again","primary");sign.onclick=logout;$("release-source-status").append(sign);}}
  finally{busy=false;}
}
$("release-source-form").onsubmit=e=>{e.preventDefault();const field=$("release-source-token");const value=field.value;field.value="";saveReleaseSource(value);};
$("clear-release-source").onclick=()=>saveReleaseSource(null);
$("rollback-infra").onclick=()=>submitJob("rollback-infrastructure");

async function refreshUsage(){
  if(Date.now()-usageAt<900000)return;
  usageAt=Date.now();try{
    const u=await api("usage");const cost=u.costs?.total;
    $("actual-spend").textContent=cost?.actual!=null?"$"+Number(cost.actual).toFixed(2)+" reported · not a cap":"Spend unavailable · not a cap";
    const bedrock=u.costs?.bedrock;
    $("settings-budget").textContent=(cost?.actual!=null?"AWS reported month-to-date: "+(cost.unit||"USD")+" "+Number(cost.actual).toFixed(2):"AWS spend unavailable")+(bedrock?.actual!=null?" · Bedrock subset: "+(bedrock.unit||"USD")+" "+Number(bedrock.actual).toFixed(2):"")+" · checked "+new Date(u.as_of||Date.now()).toLocaleString()+" (billing data may lag).";
  }catch(e){$("actual-spend").textContent="Spend unavailable · not a cap";$("settings-budget").textContent="AWS reported spend unavailable."; }
}
let lastRefresh=0;
async function refresh() {
  if(!token||updating)return;updating=true;lastRefresh=Date.now();
  try{state=await api("status");$("login").hidden=true;$("dashboard").hidden=false;$("navigation").hidden=false;$("signout").hidden=false;render();if(state.runner_error)notice(state.runner_error);void refreshUsage();}
  catch(e){if(token){$("connection").textContent="Offline";if(!state)login(e.message);else notice(e.message);}}
  finally{updating=false;}
}
async function mutate(path,data){if(busy)return;busy=true;try{await api(path,data);notice("Request accepted. Updates continue even if you close this app.");await refresh();}catch(e){notice(e.message);if(e.message.includes("Fresh sign-in")){const sign=element("button","Sign in again","primary");sign.onclick=logout;$("notice").append(sign);}}finally{busy=false;if(state)render();}}
function submitJob(action,proposed){const body={id:crypto.randomUUID(),action};if(proposed)body.config=proposed;return mutate("jobs",body);}
document.querySelectorAll("[data-action]").forEach(b=>b.onclick=()=>submitJob(b.dataset.action));
$("release-form").onsubmit=async e=>{e.preventDefault();const file=$("release-file").files[0];if(!file||file.size>250000){notice("Choose a signed release under 250 KB.");return;}try{const bundle=JSON.parse(await file.text());await mutate("release",{id:crypto.randomUUID(),bundle});}catch(e){notice("Invalid release file.");}};
for(const component of ["api","runner"]){$("rollback-"+component).onclick=()=>mutate("jobs",{id:crypto.randomUUID(),action:"rollback-backend",component});}
$("rollback-controller").onclick=()=>submitJob("rollback-controller");
$("stop-now").onclick=()=>mutate("stop-now",{});
$("pair-form").onsubmit=e=>{e.preventDefault();const input=$("pair-key");const key=input.value;input.value="";mutate("pair",{id:crypto.randomUUID(),key});};
document.querySelectorAll("[data-page]").forEach(b=>b.onclick=()=>{for(const page of document.querySelectorAll(".page"))page.hidden=page.id!==b.dataset.page;for(const tab of document.querySelectorAll("[data-page]"))tab.removeAttribute("aria-current");b.setAttribute("aria-current","page");});
try{await exchange();if(token)await refresh();else login();}catch(e){login(e.message);}
if(!location.pathname.startsWith("/recovery")&&"serviceWorker" in navigator)navigator.serviceWorker.register("/sw.js").catch(()=>{});
setInterval(()=>{
  if(document.hidden)return;
  const activeJob=state?.jobs?.some(j=>!terminal.has(j.status));
  const interval=activeJob||["running","pending","stopping"].includes(state?.power)?10000:60000;
  if(Date.now()-lastRefresh>=interval)refresh();
},10000);
document.addEventListener("visibilitychange",()=>{if(!document.hidden)refresh();});
