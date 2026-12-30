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
const actions={install:"Install workspace",start:"Start workspace",stop:"Stop workspace",configure:"Update settings",backup:"Backup", "destroy-workspace":"Destroy compute","pair-tailscale":"Tailscale enrollment",restore:"Restore backup","update-controller":"Controller update","rollback-controller":"Controller rollback","update-backend":"Backend update","rollback-backend":"Backend rollback","update-tool":"Workspace tool update",diagnose:"Health check","delete-backup":"Delete backup","delete-retained-volume":"Delete retained disk"};
const terminal=new Set(["succeeded","failed","cancelled"]);
function renderJob(job,controls){
  const box=element("div","","job");box.append(element("h3",actions[job.action]||job.action),element("p",job.status+" · "+job.step));
  if(job.error)box.append(element("p",job.error));
  if(controls&&job.status==="awaiting-approval"){
    const details=job.plan.proposed?Object.entries(job.plan.proposed).filter(([k,v])=>v!==job.plan.current[k]).map(([k,v])=>k+": "+(job.plan.current[k]??"—")+" → "+v).join("\n"):"";
    if(details)box.append(element("div",details,"changes"));
    if(["delete-backup","delete-retained-volume"].includes(job.action))box.append(element("p","Permanent deletion. Verify the resource ID; this cannot be undone."));
    if(job.action==="restore")box.append(element("p","Restore to a new encrypted volume. The original disk is retained and billed."));
    if(job.action==="destroy-workspace")box.append(element("p","This destroys the instance and root disk after a backup. The separate workspace data volume is retained."));
    const row=element("div","","actions"), approve=element("button","Approve plan","primary"),cancel=element("button","Cancel");
    approve.onclick=()=>{const destructive=["destroy-workspace","restore","delete-backup","delete-retained-volume"].includes(job.action);if(destructive&&!confirm("Approve this operation? Review the resource and data-retention description first."))return;mutate("approve",{id:job.id,digest:job.plan_digest,confirm:destructive});};
    cancel.onclick=()=>mutate("cancel",{id:job.id});row.append(approve,cancel);box.append(row);
  } else if(controls&&(job.status==="queued"||(["update-backend","rollback-backend"].includes(job.action)&&["prepare","publish","health-check"].includes(job.step)))){
    const cancel=element("button","Cancel");cancel.onclick=()=>mutate("cancel",{id:job.id});box.append(cancel);
  }
  return box;
}
const fields=[
 ["instance_type","Instance type","select",["m7i-flex.large","t3a.medium","t3a.large","t3a.xlarge","t3a.2xlarge","t3.medium","t3.large","t3.xlarge","t3.2xlarge"]],
 ["root_gb","Root disk (GiB)","number",20,16384],["workspace_gb","Workspace disk (GiB; grow only)","number",20,16384],
 ["max_session_hours","Session limit (hours)","number",1,24],["monthly_runtime_hours","Monthly runtime (hours)","number",1,60],
 ["monthly_budget_usd","Monthly budget alert (USD)","number",1,100000],["ergo_monthly_budget_usd","Ergo alert (USD)","number",1,100000],
 ["enable_ergo","Enable Ergo (if authorized at install)","checkbox"],["backup_interval_hours","Scheduled backup interval (hours; 0 disables, min 24)","number",0,168],["backup_limit","Pause scheduled backups after this many recorded snapshots","number",1,30]
];
let renderedConfigRevision=null;
function renderConfig(){
  if(renderedConfigRevision===state.config_revision)return;
  renderedConfigRevision=state.config_revision;const form=$("config-form");form.replaceChildren();
  for(const [name,label,type,min,max] of fields){
    const wrapper=element("label",label);let input;
    if(type==="select"){input=document.createElement("select");for(const value of min){const op=element("option",value);op.value=value;input.append(op);}}
    else{input=document.createElement("input");input.type=type;if(type==="number"){input.min=min;input.max=max;input.required=true;input.step=1;}}
    input.name=name;if(type==="checkbox")input.checked=state.config[name];else input.value=state.config[name];
    wrapper.append(input);form.append(wrapper);
  }
  const save=element("button","Review changes","primary");save.type="submit";form.append(save);
  form.onsubmit=e=>{e.preventDefault();const next={...state.config};for(const [name,,type] of fields){
    const field=form.elements.namedItem(name);next[name]=type==="checkbox"?field.checked:type==="number"?Number(field.value):field.value;
  }submitJob("configure",next);};
}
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
    for(const [name,port] of [["OpenCode",8446],["VS Code",8445],["Files",8447]]){
      const a=element("a",name);a.href="https://"+state.tailnet_dns+":"+port;a.target="_blank";a.rel="noreferrer";links.append(a);
    }
    links.append(element("p","SSH: dev@"+state.tailnet_dns+" · port 22"));
  }
  $("stop-now").hidden=!(!!live&&["running","pending","stopping"].includes(power)||live?.action==="install");
  $("stop-now").disabled=!!state.stop_requested;
  $("setup-panel").hidden=!!state.tailnet_dns;
  $("setup-step").textContent=!state.instance_id?"1. Review settings, then install your workspace.":power!=="running"?"2. Start the workspace before private enrollment.":"2. Enroll Tailscale to unlock OpenCode, VS Code, files and SSH.";
  $("setup-next").disabled=!!live||["pending","stopping"].includes(power);
  $("setup-next").onclick=()=>{if(!state.instance_id)document.querySelector('[data-page="settings"]').click();else if(power==="stopped")submitJob("start");else document.querySelector('[data-page="workspace"]').click();};
  const versions=state.backend_versions||{},history=state.backend_history||{};
  $("backend-versions").textContent="API Lambda: "+(versions.api||"built-in")+" · Worker Lambda: "+(versions.runner||"built-in");
  $("rollback-api").disabled=!!live||!history.api?.length;
  $("rollback-runner").disabled=!!live||!history.runner?.length;
  $("tool-versions").textContent="OpenCode: "+(state.tool_versions?.opencode||"bundled")+" · VS Code: "+(state.tool_versions?.["code-server"]||"bundled");
  if(state.diagnostics)$("diagnostics").textContent=Object.entries(state.diagnostics).map(([key,value])=>key+": "+value).join(" · ");
  $("rollback-controller").disabled=!!live||!state.controller_history?.length;
  $("controller-version").textContent=state.controller_release==="builtin"||!state.controller_release?"Built-in controller":state.controller_release.slice(0,12);
  $("pair-form").hidden=!!state.tailnet_dns||power!=="running"||!!live;

  document.querySelectorAll("[data-action]").forEach(b=>{
    const a=b.dataset.action;b.disabled=!!live||busy||(a==="install"?!!state.instance_id:!state.instance_id)||(a==="start"&&power!=="stopped")||(a==="stop"&&!["running","pending"].includes(power))||(a==="backup"&&power!=="stopped")||(a==="diagnose"&&power!=="running");
  });
  renderConfig();
}
async function refreshUsage(){
  if(Date.now()-usageAt<300000)return;
  usageAt=Date.now();try{
    const u=await api("usage");const cost=u.costs?.total;
    $("actual-spend").textContent=cost?.actual!=null?"$"+Number(cost.actual).toFixed(2)+" reported · not a cap":"Spend unavailable · not a cap";
    const m=u.model||{};const inputs=m.InputTokenCount,outputs=m.OutputTokenCount,peak=m.EstimatedTPMQuotaUsage;
    $("ai-usage").textContent=(inputs==null&&outputs==null&&peak==null)?"No model-level telemetry available":
      "Input: "+(inputs==null?"—":Math.round(inputs).toLocaleString())+" · Output: "+(outputs==null?"—":Math.round(outputs).toLocaleString())+" · peak estimated TPM: "+(peak==null?"—":Math.round(peak).toLocaleString());
  }catch(e){$("ai-usage").textContent="Usage unavailable";}
}
async function refresh() {
  if(!token||updating)return;updating=true;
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
setInterval(refresh,10000);
document.addEventListener("visibilitychange",()=>{if(!document.hidden)refresh();});
