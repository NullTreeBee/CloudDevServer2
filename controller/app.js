const $ = id => document.getElementById(id);
const logo=document.querySelector?.(".logo"),favicon=document.querySelector?.('link[rel="icon"]');
if(logo&&favicon)logo.src=favicon.href;
let config;
const tokenKey = "cd2.session", oauthKey = "cd2.oauth", refreshKey = "cd2.refresh";
const base64url = bytes => btoa(String.fromCharCode(...bytes)).replace(/\+/g,"-").replace(/\//g,"_").replace(/=+$/,"");
const random = () => base64url(crypto.getRandomValues(new Uint8Array(32)));
let token = sessionStorage.getItem(tokenKey), state = null, refreshInFlight=null, busy=false, usageAt=0;
let redirecting=false, freshSession=false, initializing=false;
const redirect = location.origin + (location.pathname.startsWith("/recovery")?"/recovery":"/");
function authScreen(title,message="",retry=null,buttonLabel="Try again"){
  $("login").hidden=false;$("dashboard").hidden=true;$("navigation").hidden=true;$("signout").hidden=true;
  $("login-title").textContent=title;$("login-error").textContent=message;
  $("signin").textContent=buttonLabel;$("signin").hidden=!retry;$("signin").onclick=retry;
}
function clearSession(){
  if(typeof clearTailnetPlan==="function")clearTailnetPlan();
  token=null;state=null;
  for(const key of [tokenKey,refreshKey,oauthKey])sessionStorage.removeItem(key);
}
async function signIn() {
  if(redirecting)return;
  redirecting=true;
  authScreen("Opening sign-in…");
  try{
    const verifier=random(), state=random();
    sessionStorage.setItem(oauthKey,JSON.stringify({verifier,state}));
    const hash=base64url(new Uint8Array(await crypto.subtle.digest("SHA-256",new TextEncoder().encode(verifier))));
    const query=new URLSearchParams({client_id:config.clientId,response_type:"code",scope:"openid",redirect_uri:redirect,
      code_challenge:hash,code_challenge_method:"S256",state});
    // Cognito reuses its own valid browser session when possible, otherwise
    // displays the official login and MFA screens. Never prompt for credentials here.
    location.replace(config.authOrigin+"/oauth2/authorize?"+query);
  }catch(e){
    redirecting=false;sessionStorage.removeItem(oauthKey);
    authScreen("Couldn't open sign-in","Check your connection and try again.",signIn,"Retry sign-in");
  }
}
async function exchange() {
  const params=new URLSearchParams(location.search);
  if(!params.has("code")&&!params.has("error"))return;
  const raw=sessionStorage.getItem(oauthKey);
  // Remove callback credentials even for a malformed or cancelled response.
  history.replaceState(null,"",redirect);
  clearSession();
  const saved=JSON.parse(raw||"null");
  if(!saved||saved.state!==params.get("state")||!params.has("code")||params.has("error"))throw Error("Sign-in was interrupted or cancelled. Try again.");
  const result=await fetch(config.authOrigin+"/oauth2/token",{method:"POST",headers:{"Content-Type":"application/x-www-form-urlencoded"},
    body:new URLSearchParams({grant_type:"authorization_code",client_id:config.clientId,code:params.get("code"),redirect_uri:redirect,code_verifier:saved.verifier})});
  if(!result.ok)throw Error("Sign-in failed. Try again.");
  const data=await result.json();token=data.access_token;
  if(!token)throw Error("Missing session token");
  // Browser session only. Refresh token is session-only; no long-lived AWS credentials are stored.
  sessionStorage.setItem(tokenKey,token);
  if(data.refresh_token)sessionStorage.setItem(refreshKey,data.refresh_token);
  freshSession=true;
}
function logout() {
  if(redirecting)return;
  clearSession();redirecting=true;
  authScreen("Signing out…");
  location.replace(config.authOrigin+"/logout?"+new URLSearchParams({client_id:config.clientId,logout_uri:redirect}));
}
$("signout").onclick=logout;
function notice(message){$("notice").hidden=!message;$("notice").textContent=message||"";}
async function refreshToken(){
  const refresh=sessionStorage.getItem(refreshKey);if(!refresh)return false;
  const response=await fetch(config.authOrigin+"/oauth2/token",{method:"POST",headers:{"Content-Type":"application/x-www-form-urlencoded"},
    body:new URLSearchParams({grant_type:"refresh_token",client_id:config.clientId,refresh_token:refresh})});
  if(response.status===400||response.status===401)return false;
  if(!response.ok)throw Error("Sign-in service is unavailable. Try again.");
  const data=await response.json();if(!data.access_token)return false;
  // An in-flight refresh must not restore credentials after explicit sign-out.
  if(redirecting||sessionStorage.getItem(refreshKey)!==refresh)return false;
  token=data.access_token;sessionStorage.setItem(tokenKey,token);
  if(data.refresh_token)sessionStorage.setItem(refreshKey,data.refresh_token);
  return true;
}
async function api(path,body,retried=false) {
  const requestToken=token;
  const response=await fetch((location.pathname.startsWith("/recovery")?"/api/recovery/":"/api/")+path,{method:body===undefined?"GET":"POST",cache:"no-store",
    headers:{Authorization:"Bearer "+requestToken,"Content-Type":"application/json"},body:body===undefined?undefined:JSON.stringify(body)});
  if(response.status===401){
    if(!token||redirecting)throw Error("Session expired");
    if(!retried&&!freshSession&&(token!==requestToken||await refreshToken()))return api(path,body,true);
    if(!token||redirecting)throw Error("Session expired");
    clearSession();
    // An immediately rejected NEW token is an auth/configuration error.
    // Do not cause a Cognito -> controller -> Cognito redirect loop.
    if(freshSession)authScreen("Couldn't establish a session","Sign-in succeeded but the controller rejected the session.",signIn,"Retry sign-in");
    else await signIn();
    throw Error("Session expired");
  }
  const result=await response.json();
  if(!response.ok)throw Error(result.error||"Request failed");
  return result;
}
function element(tag,text,klass){const n=document.createElement(tag);n.textContent=text;if(klass)n.className=klass;return n;}
const actions={install:"Install workspace",start:"Start workspace",stop:"Stop workspace",configure:"Update settings","configure-recommended":"Recommended setup","configure-budget":"Change budget alerts","configure-features":"Change optional features",backup:"Backup", "destroy-workspace":"Destroy compute","reinstall-workspace":"Reinstall server","factory-reset":"Factory reset","pair-tailscale":"Tailscale enrollment",restore:"Restore backup","update-controller":"Controller update","rollback-controller":"Controller rollback","update-backend":"Backend update","rollback-backend":"Backend rollback","update-tool":"Workspace tool update",diagnose:"Health check","install-codex":"Install or retry Codex","install-hub":"Install or update Development Hub","schedule-stop":"Schedule automatic stop","cancel-scheduled-stop":"Cancel scheduled stop","delete-backup":"Delete backup","delete-retained-volume":"Delete retained disk","configure-providers":"AI provider configuration","discover-models":"Discover provider models","update-infrastructure":"Infrastructure update","configure-infrastructure":"Infrastructure settings","rollback-infrastructure":"Infrastructure rollback"};
const terminal=new Set(["succeeded","failed","cancelled"]);
function hasPendingOperation(){return !!state?.update_queue?.length||!!state?.jobs?.some(j=>!terminal.has(j.status));}
const setupJobNames={
  install:["Install workspace","Install workspace"],
  configure:["Workspace settings","Save settings"],
  "configure-recommended":["Recommended setup","Save recommended settings"],
  "configure-budget":["Budget alerts","Save budget alerts"],
  "configure-features":["Developer tools","Save tool settings"],
  start:["Start workspace","Start workspace"],
  "pair-tailscale":["Private access","Connect Tailscale"],
  "configure-providers":["AI provider","Save provider"]
};
function setupJobStatus(job){
  if(job.status==="awaiting-approval")return "Ready to review";
  if(job.status==="queued")return "Waiting to start";
  if(job.status==="running")return ({
    begin:"Preparing your workspace",
    launching:"Creating your server",
    "attaching-storage":"Connecting your workspace disk",
    "resizing-storage":"Increasing disk storage",
    "initializing-tools":"Setting up developer tools",
    "installing-codex":"Installing Codex",
    "installing-hub":"Installing Development Hub",
    "restoring-ai-settings":"Restoring AI preferences",
    "applying-ai-settings":"Configuring AI providers",
    "preparing-feature-aware-hub":"Preparing Development Hub",
    "installing-optional-codex":"Installing Codex",
    "applying-feature-settings":"Applying tool preferences",
    "changing-instance-type":"Changing machine size",
    starting:"Starting your server",
    "enrolling-private-network":"Connecting your private network"
  })[job.step]||"Working…";
  return job.status==="succeeded"?"Complete":job.status==="failed"?"Needs attention":"Cancelled";
}
function renderJob(job,controls,context=""){
  if(updateActions.has(job.action))return renderUpdateJob(job,controls,false);
  const box=element("div","","job"),component=job.proposed?.component,setup=context==="setup";
  box.append(element("h3",setup&&setupJobNames[job.action]?setupJobNames[job.action][0]:(actions[job.action]||job.action)+(component&&releaseLabels[component]?" · "+releaseLabels[component]:"")),element("p",setup||["queued","awaiting-approval"].includes(job.status)?setupJobStatus(job):job.status+" · "+job.step));
  if(["reinstall-workspace","factory-reset"].includes(job.action)&&job.status==="running")box.append(element("p",job.reset_phase==="destroy"?"Backing up and removing the old server":job.reset_phase==="prepare"?"Preparing fresh storage":job.reset_phase==="clear-credentials"?"Clearing old AI credentials":"Installing and checking the replacement server"));
  if(job.error)box.append(element("p",job.error));
  if(controls&&job.status==="awaiting-approval"){
    const details=job.plan.proposed?Object.entries(job.plan.proposed).filter(([k,v])=>v!==job.plan.current[k]).map(([k,v])=>k+": "+(job.plan.current[k]??"—")+" → "+v).join("\n"):"";
    if(["configure-providers","update-infrastructure","rollback-infrastructure","configure-infrastructure"].includes(job.action)){
      box.append(element("div","Current:\n"+JSON.stringify(job.plan.current,null,2)+"\n\nProposed:\n"+JSON.stringify(job.plan.proposed.config||job.plan.proposed.settings||job.plan.proposed,null,2),"changes"));
      if(job.action==="configure-providers")box.append(element("p","OpenCode may restart. The provider key is not included in the plan."));
      if(job.action.includes("infrastructure"))box.append(element("p","Shorter log retention may permanently expire older logs. The active workspace disk is not changed."));
    }else if(["reinstall-workspace","factory-reset"].includes(job.action)){
      const next=job.plan.proposed.config;
      box.append(element("p","Server: "+job.plan.instance_id+" · Data disk: "+job.plan.volume_id));
      box.append(element("p",job.action==="factory-reset"?"A fresh "+next.workspace_gb+" GiB encrypted disk, "+next.instance_type+" and recommended settings replace the current workspace. AI connections and local token counters reset. The old disk and backup remain recoverable and billed.":"Rebuild the server using "+next.instance_type+" and keep your workspace files, settings and AI connections."));
      box.append(element("p","Save your work first. The server stops, takes a backup, replaces the system disk and starts again. Files saved outside the workspace disk are lost. Tailscale may need reconnecting. Runtime and budget limits still apply."));
    }else if(job.action==="configure-recommended"){
      const current=job.plan.current,next=job.plan.proposed,list=element("div","","configuration-review");
      const labels=[...fields.map(([,key,label])=>[key,label]),["budget_scope","Budget scope"],["monthly_budget_usd","Total monthly alert (USD)"],["ergo_monthly_budget_usd","Bedrock monthly alert (USD)"]];
      const appendChange=(label,before,after)=>{
        if(before===after)return;
        const display=value=>typeof value==="boolean"?(value?"On":"Off"):value??"Not set";
        const row=element("div","","setup-summary-row");row.append(element("span",label),element("strong",display(before)+" → "+display(after)));list.append(row);
      };
      for(const [key,label] of labels)appendChange(label,current.config[key],next.config[key]);
      for(const [key,label] of features)appendChange(label,current.features[key],next.features[key]);
      appendChange("Maximum simultaneous browser agents",current.features.max_parallel_agents,next.features.max_parallel_agents);
      appendChange("Simultaneous managed AI requests",current.ai_concurrency,next.ai_concurrency);
      if(list.children.length)box.append(list);else box.append(element("p","Your setup already matches the recommended profile."));
      box.append(element("p","Saves preferences without starting EC2 or resizing your disk. Budget alerts are not spending caps. No provider credentials are changed. Review the saved setup before installing."));
    }else if(job.action==="configure"){
      const changed=fields.filter(([,key])=>job.plan.proposed?.[key]!==undefined&&job.plan.proposed[key]!==job.plan.current[key]);
      if(changed.length){
        const list=element("div","","configuration-review");
        for(const [,key,label,type] of changed){
          const value=x=>{
            if(type==="checkbox")return x?"On":"Off";
            if(x===0&&["hourly_compute_cents","gp3_monthly_mills_per_gib"].includes(key))return "AWS list price";
            if(x===0&&["idle_minutes","backup_interval_hours","diagnostic_interval_minutes"].includes(key))return key==="idle_minutes"?"Off":"Manual";
            return x??"Not set";
          };
          const row=element("div","","setup-summary-row");
          row.append(element("span",label),element("strong",value(job.plan.current[key])+" → "+value(job.plan.proposed[key])));list.append(row);
        }
        box.append(list);
      }else box.append(element("p","No workspace settings changed."));
      if(state.instance_id)box.append(element("p","The server remains stopped. Your workspace disk and files are retained; increases in disk size cannot be undone."));
      else box.append(element("p","Saves preferences without starting compute. Increasing the already provisioned workspace disk takes effect now and can increase storage charges."));
    }else if(details)box.append(element("div",details,"changes"));
    if(["delete-backup","delete-retained-volume"].includes(job.action))box.append(element("p","Permanent deletion. Verify the resource ID; this cannot be undone."));
    if(job.action==="install"){
      const scope=job.plan.current.budget_scope||"workspace";
      box.append(element("p","Creates and starts "+job.plan.current.instance_type+" with "+job.plan.current.root_gb+" GiB system storage and the persistent workspace disk. Compute charges begin when EC2 starts."));
      const rate=effectiveInstanceRate(job.plan.current);
      if(rate)box.append(element("p","Estimated compute: "+rateLabel(rate)+" · "+moneyEstimate(rate,job.plan.current.monthly_runtime_hours)+" at the monthly runtime allowance ("+priceSource(rate)+"). Storage, network, AI and taxes are additional."));
      box.append(element("p",scope==="off"?"Budget monitoring is disabled.":"Also authorizes "+(scope==="account"?"billing-account-wide":"workspace-tagged")+" alerts at $"+job.plan.current.monthly_budget_usd+"/month and $"+job.plan.current.ergo_monthly_budget_usd+"/month for Bedrock. Alerts are not spending caps. AWS Budgets may enable Cost Explorer on the billing account."));
    }
    if(job.action==="configure-budget")box.append(element("p",job.plan.proposed.budget_scope==="account"?"This explicitly includes all workloads in the AWS billing account, including linked accounts when this is the payer. Alerts only; no automatic AWS Budget Actions.":job.plan.proposed.budget_scope==="off"?"Removes only this installation’s two budget alerts. Runtime and AI request limits remain active.":"Filters costs to this installation’s billing tags. Unattributed charges may be missed; alerts are not caps. AWS Budgets may enable Cost Explorer on the billing account."));
    if(job.action==="configure-features")box.append(element("p","This retains your data. Save open work and stop active Docker containers first: changing service settings may close editor connections. Stop active Hub agents, previews and Git operations before applying. A stopped workspace applies the policy on next start."));
    if(job.action==="install-hub")box.append(element("p","Installs the bundled, private workspace hub. Stop active agents and previews first. Files remains available if setup fails."));
    if(job.action==="install-codex")box.append(element("p","Install the pinned, checksum-verified Codex CLI in your persistent developer home. Existing verified versions and ongoing tools are retained."));
    if(job.action==="restore")box.append(element("p","Restore to a new encrypted volume. The original disk is retained and billed."));
    if(job.action==="destroy-workspace")box.append(element("p","This destroys the instance and root disk after a backup. The separate workspace data volume is retained."));
    const row=element("div","","actions"), approve=element("button",setup&&setupJobNames[job.action]?setupJobNames[job.action][1]:"Approve plan","primary"),cancel=element("button","Cancel");
    approve.disabled=busy;cancel.disabled=busy;approve.onclick=()=>{const destructive=["reinstall-workspace","factory-reset","destroy-workspace","restore","delete-backup","delete-retained-volume","update-infrastructure","rollback-infrastructure","configure-infrastructure"].includes(job.action);if(destructive&&!confirm("Approve this operation? Review the resource and data-retention description first."))return;mutate("approve",{id:job.id,digest:job.plan_digest,confirm:destructive});};
    cancel.onclick=()=>mutate("cancel",{id:job.id});row.append(approve,cancel);box.append(row);
  } else if(controls&&(job.status==="queued"||(["update-backend","rollback-backend"].includes(job.action)&&["prepare","publish","health-check"].includes(job.step)))){
    const cancel=element("button","Cancel");cancel.disabled=busy;cancel.onclick=()=>mutate("cancel",{id:job.id});box.append(cancel);
  }
  return box;
}
const features = [
 ["opencode","OpenCode","Start or stop the private OpenCode web service."],
 ["vscode","VS Code","Start or stop the browser editor service."],
 ["files","File browser","Enable browsing, uploading and downloading through the private web app."],
 ["hub","Development Hub","Enable the mobile development dashboard and its activity heartbeat. Idle stop needs this heartbeat."],
 ["projects","Projects and Git","Enable repository browsing, Git operations and worktrees in the Hub."],
 ["codex","Codex","Allow managed CLI setup and browser agent sessions (browser sessions also require Projects). Installed CLI files are retained."],
 ["previews","Private previews","Enable the four private application preview listeners and routes. Requires Projects."],
 ["github_login","GitHub sign-in","Enable GitHub authentication from the Hub. Existing credentials and SSH Git access are retained."],
 ["managed_ai","Managed AI gateway","Enable configured model providers and the local gateway. Requires OpenCode; direct CLI/provider logins are independent."],
 ["cost_insights","Cost insights","Fetch AWS list prices; disabling stops automatic price lookups."],
 ["sizing_advice","Sizing advice","Collect and compare sizing advice when cost insights are on."],
 ["docker","Rootless Docker","Disable Docker when not needed. Stop containers before disabling."],
 ["usage_display","AI usage display","Show reported AI usage. Provider safety limits and accounting remain active."]
];
const featureDefaults=Object.fromEntries([...features.map(([name])=>[name,true]),["max_parallel_agents",8]]);
const featureValues=()=>({...featureDefaults,...state?.features});
function featureEffective(value=featureValues()){
  return {...value,projects:value.hub&&value.projects,previews:value.hub&&value.projects&&value.previews,github_login:value.hub&&value.projects&&value.github_login,managed_ai:value.opencode&&value.managed_ai,sizing_advice:value.cost_insights&&value.sizing_advice};
}
// London reference estimates from AWS Price List (29 Dec 2026), as indexed
// by https://lube.work/compute-prices/instance/ . Never use these in another region.
const instanceSpecs={
  "t3a.medium":[2,4,"Low-cost, light development",0.0425],
  "t3.medium":[2,4,"Light development",0.0472],
  "t3a.large":[2,8,"Value choice for editors and agents",0.0850],
  "t3.large":[2,8,"Editors and agents",0.0944],
  "m7i-flex.large":[2,8,"Newer general-purpose CPU",0.1107],
  "t3a.xlarge":[4,16,"Larger builds and multitasking",0.1699],
  "t3.xlarge":[4,16,"Larger builds and multitasking",0.1888],
  "t3a.2xlarge":[8,32,"Heavy parallel workloads",0.3398],
  "t3.2xlarge":[8,32,"Heavy parallel workloads",0.3776]
};
function instanceRate(size,cfg=state.config){
  const valid=x=>typeof x==="number"&&Number.isFinite(x)&&x>0;
  const region=cfg.region, catalogue=state.compute_catalog;
  if(catalogue?.region===region&&valid(catalogue.prices?.[size])){
    return {price:catalogue.prices[size],source:"AWS list price",date:catalogue.checked_at};
  }
  // Older runner versions report only a subset of alternatives.
  if(state.compute_price_identity===region+"/"+state.config.instance_type){
    const value=size===state.config.instance_type?state.compute_price_usd:state.compute_alternatives?.[size];
    if(valid(value))return {price:value,source:"AWS list price",date:state.compute_price_checked_at};
  }
  if(region==="eu-west-2"&&instanceSpecs[size])return {price:instanceSpecs[size][3],source:"London reference estimate",date:"2026-12-29"};
  return null;
}
const rateLabel=rate=>rate?"$"+rate.price.toFixed(4)+"/h":"Price unavailable";
const moneyEstimate=(rate,hours)=>"$"+(rate.price*hours).toFixed(2);
function effectiveInstanceRate(cfg){
  if(Number(cfg.hourly_compute_cents)>0)return {price:Number(cfg.hourly_compute_cents)/100,source:"Manual override"};
  return instanceRate(cfg.instance_type,cfg);
}
function priceSource(rate){
  if(!rate)return "Regional AWS price not yet available";
  const date=rate.date?new Date(rate.date):null;
  return rate.source+(date&&Number.isFinite(date.getTime())?" · "+date.toISOString().slice(0,10):"");
}
function selectedInstanceConfig(form){
  const cfg={...state.config};
  for(const name of ["instance_type","hourly_compute_cents","max_session_hours","monthly_runtime_hours"]){
    const field=form.elements.namedItem(name);
    if(field&&!field.disabled)cfg[name]=name==="instance_type"?field.value:Number(field.value);
  }
  return cfg;
}
const machinePresets=[
  ["t3a.medium","Light","Small projects, occasional editing"],
  ["t3a.large","Balanced","Editors and AI tools · recommended"],
  ["m7i-flex.large","General purpose","Newer CPU · higher hourly rate"],
  ["t3a.xlarge","Heavy workloads","Bigger builds and more containers"]
];
let instanceOptionsKey=null,instancePreviewKey=null,presetCards=[];
function createMachinePresets(form){
  const grid=element("div","","machine-presets");
  presetCards=machinePresets.map(([size,title,description])=>{
    const button=element("button","","machine-preset");button.type="button";button.id="preset-"+size;
    const [cpu,ram]=instanceSpecs[size],price=element("span","","machine-preset-price");
    button.append(element("strong",title),element("span",cpu+" vCPU · "+ram+" GiB","machine-preset-spec"),element("small",description),price);
    button.onclick=()=>{const select=form.elements.namedItem("instance_type");if(select.disabled)return;select.value=size;renderInstancePricing(form);};
    grid.append(button);return {size,button,price};
  });
  return grid;
}
function renderMachinePresets(cfg,rates){
  for(const {size,button,price} of presetCards){
    const selected=cfg.instance_type===size;button.className="machine-preset"+(selected?" selected":"");
    button.setAttribute("aria-pressed",String(selected));price.textContent=rateLabel(rates[size]);
  }
}
function renderInstancePricing(form){
  const select=form.elements.namedItem("instance_type");
  const preview=$("instance-price-preview"),compare=$("instance-price-comparison");
  const cfg=selectedInstanceConfig(form),rates=Object.fromEntries(Object.keys(instanceSpecs).map(size=>[size,instanceRate(size,cfg)]));
  renderMachinePresets(cfg,rates);
  const optionsKey=JSON.stringify([cfg.region,rates]);
  if(optionsKey!==instanceOptionsKey){
    instanceOptionsKey=optionsKey;
    const selection=select.value;
    select.replaceChildren(...Object.entries(instanceSpecs).map(([size,[cpu,ram]])=>{
      const option=element("option",size+" · "+ram+" GiB · "+rateLabel(rates[size]));
      option.value=size;return option;
    }));
    select.value=selection;
    compare.replaceChildren(...Object.entries(instanceSpecs).map(([size,[cpu,ram]])=>{
      const row=element("div","","instance-price-row"),name=element("div","","instance-price-name"),price=element("div","","instance-price-number");
      name.append(element("strong",size),element("small",cpu+" vCPU · "+ram+" GiB"+(size==="m7i-flex.large"?" · Default":"")));
      price.append(element("strong",rateLabel(rates[size])),element("small",rates[size]?.source==="London reference estimate"?"Reference estimate":rates[size]?"AWS list price":"Awaiting price"));
      row.append(name,price);return row;
    }));
  }
  const key=JSON.stringify([cfg,rates[cfg.instance_type]]);
  if(key===instancePreviewKey)return;
  instancePreviewKey=key;
  const spec=instanceSpecs[cfg.instance_type],rate=effectiveInstanceRate(cfg);
  if(!spec){preview.replaceChildren();return;}
  const [cpu,ram,description]=spec,head=element("div","","instance-price-heading");
  head.append(element("strong",rateLabel(rate)),element("span",cpu+" vCPU · "+ram+" GiB RAM"));
  const estimates=element("div","","instance-price-estimates");
  for(const [label,hours] of [[cfg.max_session_hours+"h session",cfg.max_session_hours],[cfg.monthly_runtime_hours+"h/month",cfg.monthly_runtime_hours]]){
    const cell=element("div","");cell.append(element("small",label),element("strong",rate&&Number.isFinite(hours)&&hours>0?moneyEstimate(rate,hours):"Not available"));estimates.append(cell);
  }
  preview.replaceChildren(element("h4",cfg.instance_type+" · selected instance","selected-machine"),head,element("p",description,"instance-description"),estimates,element("p",priceSource(rate),"instance-price-source"));
  const baseline=rates["m7i-flex.large"];
  if(rate&&baseline&&rate.source===baseline.source&&cfg.instance_type!=="m7i-flex.large"){
    const diff=(rate.price/baseline.price-1)*100;
    if(Math.abs(diff)>=1)preview.append(element("p",Math.round(Math.abs(diff))+"% "+(diff<0?"less":"more")+" compute cost than the default.","instance-price-source"));
  }
  if(cfg.instance_type.startsWith("t3"))preview.append(element("p","Burstable CPU: sustained builds may slow down when CPU credits run out.","instance-price-source"));
  if(rate?.source==="Manual override")preview.append(element("p","Your override applies to the selected instance. Clear it to use the regional AWS rate.","instance-price-source"));
  preview.append(element("p","Compute only; disks, IP addresses, data transfer, AI and taxes are additional.","instance-price-source"));
}
const fields=[
 ["Machine","instance_type","Instance type","select",Object.keys(instanceSpecs)],
 ["Storage","workspace_gb","Workspace disk (GiB)","number",20,16384],
 ["Storage","root_gb","System disk (GiB)","number",20,16384],
 ["Automatic shutdown","max_session_hours","Maximum length of one session (hours)","number",1,24],
 ["Automatic shutdown","monthly_runtime_hours","Total runtime per month (hours)","number",1,60],
 ["Automatic shutdown","idle_minutes","Stop after inactivity (minutes)","number",0,240],
 ["Backups","backup_interval_hours","Automatic backup interval (hours)","number",0,168],
 ["Backups","backup_limit","Maximum recorded snapshots before pausing","number",1,30],
 ["Runtime advanced","diagnostic_interval_minutes","Health check interval (minutes)","number",0,120],
 ["Runtime advanced","notify_agent_completion","Email when a Codex task finishes","checkbox"],
 ["Advanced","hourly_compute_cents","Manual EC2 price (US cents/hour)","number",0,100000],
 ["Advanced","gp3_monthly_mills_per_gib","Manual gp3 price (USD/GiB-month × 1000)","number",0,10000],
 ["Advanced","region","AWS region","text"],
 ["Advanced","bedrock_region","Bedrock region","text"],
 ["Advanced","enable_ergo","Legacy bootstrap Ergo option","checkbox"],
 ["Advanced","agent_concurrency","Legacy bootstrap concurrency","number",1,8]
];
const fieldHelp={
  workspace_gb:"Your repositories, home directory and project files. This disk survives compute rebuilds. The installation already allocates at least 40 GiB; it can grow but cannot shrink.",
  root_gb:"Ubuntu, system packages and tool installation. 24 GiB is the original default; allow extra space for large tools or system images.",
  max_session_hours:"The server automatically stops after this many hours in a single session. Save work before the limit.",
  monthly_runtime_hours:"A total compute-time allowance across sessions (1–60 hours). Starts are blocked once the monthly allowance is used. It is not a monetary spending cap.",
  idle_minutes:"0 = off. Set 15–240 to stop after reliable inactivity checks. Requires Development Hub and Docker; unknown activity prevents an idle stop.",
  backup_interval_hours:"0 = manual backups only. Enter 24–168 to schedule snapshots while stopped. Each stored snapshot can incur charges.",
  backup_limit:"Automatic backups pause at this number of recorded snapshots. Old snapshots are never automatically deleted.",
  diagnostic_interval_minutes:"0 = on demand, otherwise 5–120. Idle or notification policies may still require health checks.",
  notify_agent_completion:"Requires confirming the AWS email notification subscription.",
  hourly_compute_cents:"Leave 0 to use regional AWS list prices. Only change this if you know your effective price.",
  gp3_monthly_mills_per_gib:"Leave 0 to use the regional storage list price. For example, 93 means $0.093 per GiB-month.",
  region:"Set during the AWS installation; not editable here.",
  bedrock_region:"Set during the AWS installation; not editable here.",
  enable_ergo:"Use AI provider settings instead. This legacy bootstrap value is read-only.",
  agent_concurrency:"Use the agent limit under Features instead. This legacy value is read-only."
};
const workspaceCategories={
  "configuration-settings":{title:"Machine & storage",groups:["Machine","Storage","Advanced"],help:"Choose your machine and disk sizes."},
  "runtime-settings":{title:"Runtime & backups",groups:["Automatic shutdown","Backups","Runtime advanced"],help:"Set automatic shutdown, backup and monitoring preferences."}
};
let workspaceCategory="configuration-settings";
function workspaceGroupId(group){
  return group==="Advanced"?"workspace-advanced":group==="Runtime advanced"?"workspace-runtime-advanced":"workspace-group-"+group.toLowerCase().replace(/ /g,"-");
}
function workspaceCategoryForField(name){
  const group=fields.find(f=>f[1]===name)?.[0];
  return Object.keys(workspaceCategories).find(key=>workspaceCategories[key].groups.includes(group))||"configuration-settings";
}
function showWorkspaceCategory(id){
  if(!workspaceCategories[id])return;
  workspaceCategory=id;
  const category=workspaceCategories[id];
  const form=$("config-form");
  for(const node of form.children){
    for(const [key,info] of Object.entries(workspaceCategories)){
      if(info.groups.some(group=>node.id===workspaceGroupId(group)))node.hidden=key!==id;
    }
    if(node.id==="workspace-settings-title")node.textContent=category.title;
    if(node.id==="workspace-settings-help")node.textContent=category.help+(state.instance_id?" Stop the workspace before applying changes.":" Defaults are ready to use.");
  }
}
const immutable=new Set(["root_gb","max_session_hours","monthly_runtime_hours","enable_ergo","agent_concurrency"]);
let renderedConfigRevision=null,renderedFeaturesRevision=null,workspaceFormError=null,workspaceFormStatus=null,workspaceReviewButton=null;
function renderStorageEstimate(form){
  const root=Number(form.elements.namedItem("root_gb").value),workspace=Number(form.elements.namedItem("workspace_gb").value),
    override=Number(form.elements.namedItem("gp3_monthly_mills_per_gib").value);
  const rate=override>0?override/1000:state.storage_price_usd;
  const valid=Number.isFinite(root)&&root>0&&Number.isFinite(workspace)&&workspace>0;
  $("workspace-storage-estimate").textContent=valid?root+workspace+" GiB total after installation"+(Number.isFinite(rate)&&rate>0?" · about $"+((root+workspace)*rate).toFixed(2)+"/month in disk storage"+(override>0?" (manual price)":" (AWS list price)"):" · regional storage price pending")+". Retained disks and snapshots are extra.":"Enter valid disk sizes for the storage estimate.";
}
function workspaceLockReason(){
  if(busy||state.stop_requested||hasPendingOperation())return "Wait for the current operation to finish.";
  if(state.instance_id&&state.power!=="stopped")return "Stop the workspace before applying these changes.";
  return "";
}
function workspaceDraft(form){
  const proposed={...state.config};
  const fail=(name,message)=>({name,error:message});
  for(const [,name,label,type,min,max] of fields){
    const field=form.elements.namedItem(name);if(field.disabled)continue;
    if(type==="number"){
      const value=Number(field.value),lower=name==="workspace_gb"?Math.max(40,min,state.config.workspace_gb):min;
      if(String(field.value).trim()===""||!Number.isInteger(value)||value<lower||value>max)return fail(name,label+" must be a whole number from "+lower+" to "+max+".");
      proposed[name]=value;
    }else proposed[name]=type==="checkbox"?field.checked:field.value;
  }
  if(!instanceSpecs[proposed.instance_type])return fail("instance_type","Choose a supported instance type.");
  if(proposed.max_session_hours>proposed.monthly_runtime_hours)return fail("max_session_hours","One session cannot be longer than your monthly runtime allowance.");
  for(const [name,min,label] of [["idle_minutes",15,"Inactivity stop"],["backup_interval_hours",24,"Automatic backup interval"],["diagnostic_interval_minutes",5,"Health check interval"]]){
    if(proposed[name]>0&&proposed[name]<min)return fail(name,label+" must be 0 (off) or at least "+min+".");
  }
  return {proposed};
}
function renderConfig(){
  // Unrelated budget or feature updates must not discard unsaved workspace edits.
  const revision=JSON.stringify([!!state.instance_id,...fields.map(([,name])=>state.config[name])]);
  if(renderedConfigRevision!==revision){
    renderedConfigRevision=revision;const form=$("config-form");form.replaceChildren();form.noValidate=true;instanceOptionsKey=null;instancePreviewKey=null;
    const heading=element("h2",""),help=element("p","");
    heading.id="workspace-settings-title";help.id="workspace-settings-help";form.append(heading,help);
    workspaceFormStatus=element("p","","workspace-lock-note");workspaceFormStatus.setAttribute("role","status");form.append(workspaceFormStatus);
    let last=null,section=null;
    for(const [group,name,label,type,min,max] of fields){
      if(group!==last){
        last=group;
        if(group==="Advanced"||group==="Runtime advanced"){
          section=element("details","","workspace-advanced");
          section.append(element("summary","Advanced settings"),element("p",group==="Advanced"?"Optional price overrides and installation details.":"Optional health checks and task notifications."));
        }else{
          section=element("section","","workspace-config-group");
          section.append(element("h3",group==="Machine"?"Choose your machine":group));
          if(group==="Machine")section.append(element("p","Pick a size for your workload, or choose an exact instance type below."),createMachinePresets(form));
          if(group==="Storage")section.append(element("p","Disks remain billable when the server is stopped. The separate workspace disk keeps your files."));
          if(group==="Automatic shutdown")section.append(element("p","These settings protect runtime, not AWS account spending. The two hard time limits are fixed once the server is installed."));
          if(group==="Backups")section.append(element("p","Manual backups remain available in Maintenance even when automatic backups are off."));
        }
        section.id=workspaceGroupId(group);form.append(section);
      }
      const wrapper=element("label",label);let input;
      if(type==="select"){input=document.createElement("select");for(const value of min){const op=element("option",value);op.value=value;input.append(op);}}
      else{input=document.createElement("input");input.type=type;if(type==="number"){input.min=name==="workspace_gb"?Math.max(40,min,state.config.workspace_gb):min;input.max=max;input.required=true;input.step=1;}}
      input.name=name;input.disabled=name==="region"||name==="bedrock_region"||name==="agent_concurrency"||name==="enable_ergo"||!!state.instance_id&&immutable.has(name);
      if(type==="checkbox")input.checked=!!state.config[name];else input.value=state.config[name]??(name==="diagnostic_interval_minutes"?5:type==="number"?0:"");
      wrapper.append(input);
      if(fieldHelp[name])wrapper.append(element("small",fieldHelp[name],"field-help"));
      if(state.instance_id&&immutable.has(name)&&!["enable_ergo","agent_concurrency"].includes(name))wrapper.append(element("small","Fixed after installation. Requires a fresh workspace to change.","field-locked"));
      if(name==="instance_type"){
        const preview=element("div","","instance-price-preview");preview.id="instance-price-preview";
        const compare=element("details","","instance-compare"),list=element("div","","instance-price-list");
        compare.id="workspace-instance-options";list.id="instance-price-comparison";
        compare.append(element("summary","All instance types & price comparison"),wrapper,list,
          element("p","Linux on-demand compute, US dollars in "+state.config.region+". Reference estimates are dated; unavailable prices are not guessed.","instance-price-source"));
        section.append(preview,compare);
      }else section.append(wrapper);
      if(name==="root_gb"){const estimate=element("p","","storage-estimate");estimate.id="workspace-storage-estimate";section.append(estimate);}
    }
    for(const name of ["instance_type","hourly_compute_cents","max_session_hours","monthly_runtime_hours"]){
      const field=form.elements.namedItem(name);field.onchange=field.oninput=()=>renderInstancePricing(form);
    }
    for(const name of ["root_gb","workspace_gb","gp3_monthly_mills_per_gib"]){
      const field=form.elements.namedItem(name);field.onchange=field.oninput=()=>renderStorageEstimate(form);
    }
    workspaceFormError=element("p","","workspace-form-error");workspaceFormError.hidden=true;workspaceFormError.setAttribute("role","alert");form.append(workspaceFormError);
    form.append(element("p","Review includes any unsaved edits in both Machine & storage and Runtime & backups.","workspace-shared-draft"));
    workspaceReviewButton=element("button","Review configuration changes","primary workspace-save");workspaceReviewButton.type="submit";form.append(workspaceReviewButton);
    form.onsubmit=e=>{
      e.preventDefault();
      const locked=workspaceLockReason(),draft=workspaceDraft(form),message=locked||draft.error;
      if(message){
        workspaceFormError.textContent=message;workspaceFormError.hidden=false;
        if(!locked&&draft.name){
          selectSettingsSection(workspaceCategoryForField(draft.name));
          const group=fields.find(f=>f[1]===draft.name)?.[0];
          if(group==="Advanced"||group==="Runtime advanced")$(workspaceGroupId(group)).open=true;
          if(draft.name==="instance_type")$("workspace-instance-options").open=true;
          form.elements.namedItem(draft.name)?.focus?.();
        }
        return;
      }
      workspaceFormError.hidden=true;submitJob("configure",draft.proposed);
    };
  }
  showWorkspaceCategory(workspaceCategory);
  renderInstancePricing($("config-form"));renderStorageEstimate($("config-form"));
  const live=hasPendingOperation(),locked=workspaceLockReason();
  workspaceReviewButton.disabled=!!locked;
  workspaceFormStatus.hidden=!locked;workspaceFormStatus.textContent=locked;
  const form=$("feature-form"),f=featureValues(),same=state.features_applied&&Object.keys(f).every(k=>f[k]===state.features_applied[k]);
  $("feature-status").textContent=!state.instance_id?"Saved preferences apply when you install.":same?"Saved and verified on the workspace.":state.power==="stopped"?"Saved preferences will be applied on the next start.":"Settings not yet verified on the workspace. Review and apply changes (or retry).";
  if(renderedFeaturesRevision!==state.config_revision){
    renderedFeaturesRevision=state.config_revision;form.replaceChildren();
    for(const [name,label,description] of features){
      const wrapper=element("label","","feature-row"),copy=element("span",label,"feature-label"),desc=element("small",description),input=document.createElement("input");
      copy.append(desc);input.type="checkbox";input.name=name;input.checked=f[name];wrapper.append(copy,input);form.append(wrapper);
    }
    const label=element("label","Maximum simultaneous browser agents (1–8)"),limit=document.createElement("input");limit.type="number";limit.min=1;limit.max=8;limit.required=true;limit.name="max_parallel_agents";limit.value=f.max_parallel_agents;label.append(limit);form.append(label);
    const save=element("button","Review feature changes","primary");save.type="submit";form.append(save);
    form.onsubmit=e=>{e.preventDefault();const next=Object.fromEntries(features.map(([name])=>[name,form.elements.namedItem(name).checked]));next.max_parallel_agents=Number(form.elements.namedItem("max_parallel_agents").value);submitJob("configure-features",next);};
    const applyPreset=lean=>{for(const [name] of features)form.elements.namedItem(name).checked=!lean||!["vscode","projects","codex","previews","github_login","docker","sizing_advice"].includes(name);limit.value=lean?1:8;};
    $("lean-features").onclick=()=>applyPreset(true);$("all-features").onclick=()=>applyPreset(false);
  }
  form.querySelector("button").disabled=live||busy||!!state.instance_id&&!["running","stopped"].includes(state.power);
}
function connectionRows(){
  const f=featureEffective(),dns=/^[a-z0-9.-]+\.ts\.net$/.test(state.tailnet_dns||"")?state.tailnet_dns:null;
  const rows=[["Controller",location.origin+"/",true],["Recovery controller",location.origin+"/recovery",true],["Authentication",config.authOrigin,true],["Tailscale admin console","https://login.tailscale.com/admin/machines",true],
    ["SSH / SFTP",dns?"ssh://dev@"+dns+":22":null,true],["Tailscale DNS name",dns,true],["OpenAI device sign-in","https://auth.openai.com/codex/device",true],["GitHub device sign-in","https://github.com/login/device",true]];
  for(const [label,port,path,key] of [["OpenCode",8446,"/","opencode"],["VS Code",8445,"/","vscode"],["Files",8447,"/","files"],["Development Hub",8447,"/hub","hub"],...[0,1,2,3].map(i=>["Preview "+(i+1),8448+i,"/","previews"])])rows.push([label,dns?"https://"+dns+":"+port+path:null,f[key],key]);
  return rows;
}
// Both the existing private connections page and the Studio overview use
// the same validated, feature-aware connection directory.
function workspaceLinkRows(){
  return connectionRows().filter(([,url,enabled,key])=>key&&key!=="previews"&&enabled&&url&&(key!=="hub"||state.hub_version));
}
let infraRendered=null,lastUsage=null,budgetRendered=null,budgetSyncRendered=null;
function savedBudget(){
  return {budget_scope:state.config.budget_scope||"workspace",monthly_budget_usd:state.config.monthly_budget_usd,ergo_monthly_budget_usd:state.config.ergo_monthly_budget_usd};
}
function verifiedBudgetUsage(){
  const saved=savedBudget(),reported=lastUsage?.settings;
  return reported&&Object.keys(saved).every(k=>saved[k]===reported[k])&&lastUsage.scope===saved.budget_scope?lastUsage:null;
}
function budgetStatus(){
  const saved=savedBudget(),reported=verifiedBudgetUsage();
  if(lastUsage&&!lastUsage.scope)return "Management stack update required for scoped budgets.";
  if(reported?.status==="upgrade-required")return "Management stack update required for scoped budgets.";
  if(reported?.status==="review-required")return "Review budget changes to enable scoped alerts.";
  if(reported?.status==="error")return "Billing sync or reporting unavailable. Check activated billing tags and access, then review settings to retry.";
  if(reported?.status==="pending")return saved.budget_scope==="off"?"Removing managed alerts.":"Synchronizing managed alerts.";
  const sync=state.budget_sync;
  if(!sync?.settings||!Object.keys(saved).every(k=>saved[k]===sync.settings[k]))return "Budget preferences pending synchronization.";
  if(sync.status==="review-required")return "Review budget changes to enable scoped alerts.";
  if(sync.status==="error")return "One or more budget alerts could not be verified. Check billing tags/access and retry.";
  if(sync.status==="pending")return saved.budget_scope==="off"?"Removing managed alerts.":"Synchronizing managed alerts.";
  if(sync.status==="ready")return saved.budget_scope==="off"?"Managed alerts removed.":"Alert configuration verified; billing data may lag.";
  return "Budget preferences pending synchronization.";
}
function renderBudget(){
  const saved=savedBudget(),signature=JSON.stringify(saved),form=$("budget-form"),syncSignature=JSON.stringify(state.budget_sync||null);
  if(budgetSyncRendered!==syncSignature){budgetSyncRendered=syncSignature;lastUsage=null;usageAt=0;}
  if(budgetRendered!==signature){
    budgetRendered=signature;
    if(lastUsage&&!verifiedBudgetUsage()){lastUsage=null;usageAt=0;}
    for(const [name,value] of Object.entries(saved))form.elements.namedItem(name).value=value;
  }
  const help=()=>{const value=form.elements.namedItem("budget_scope").value;
    $("budget-scope-help").textContent=value==="workspace"?"Track only charges attributed to this installation's billing tags.":value==="account"?"Includes all workloads in this billing account (including linked accounts for a payer). Explicit opt-in; alerts only.":"Remove this installation’s budget alerts. Runtime safety and AI request allowances stay active.";
    for(const name of ["monthly_budget_usd","ergo_monthly_budget_usd"])form.elements.namedItem(name).disabled=value==="off";
    $("budget-tag-help").hidden=value!=="workspace";
  };
  form.elements.namedItem("budget_scope").onchange=help;help();
  form.onsubmit=e=>{e.preventDefault();const scope=form.elements.namedItem("budget_scope").value;
    const proposed=scope==="off"?{...savedBudget(),budget_scope:scope}:{budget_scope:scope,monthly_budget_usd:Number(form.elements.namedItem("monthly_budget_usd").value),ergo_monthly_budget_usd:Number(form.elements.namedItem("ergo_monthly_budget_usd").value)};
    if(proposed.ergo_monthly_budget_usd>proposed.monthly_budget_usd){notice("Bedrock alert must fit inside the total alert.");return;}
    submitJob("configure-budget",proposed);
  };
  form.querySelector("button").disabled=busy||!!state.stop_requested||hasPendingOperation();
  $("budget-sync-status").textContent=budgetStatus();
  $("budget-label").textContent=saved.budget_scope==="account"?"Billing account alert":saved.budget_scope==="off"?"Budget monitoring":"Workspace budget alert";
  $("budget").textContent=saved.budget_scope==="off"?"Off":"$"+saved.monthly_budget_usd;
  const actual=verifiedBudgetUsage()?.costs?.total?.actual;
  $("actual-spend").textContent=saved.budget_scope==="off"?budgetStatus():actual!=null?"$"+Number(actual).toFixed(2)+(saved.budget_scope==="workspace"?" attributed · incomplete possible":" account reported")+" · not a cap":budgetStatus();
}
// Release digests identify controller packages; Lambda version numbers are
// deployment identities, not software versions. Prefer observed runtime builds,
// and recover releases installed by older workers from completed job history.
let catalogEntries=null,catalogLoading=false,pendingUpdateJob=null,pendingQueueJobs=[],catalogError=false,catalogAutoChecked=false,catalogRenderKey=null;
const releaseLabels={controller:"Controller",api:"Management API",runner:"Lifecycle worker",opencode:"OpenCode","code-server":"VS Code",codex:"Codex",infrastructure:"Infrastructure settings"};
const queueActions=new Set(["update-controller","update-backend","update-tool"]);
const updateActions=new Set(["update-controller","rollback-controller","update-backend","rollback-backend","update-tool","update-infrastructure","rollback-infrastructure","configure-infrastructure"]);
function installedRelease(component){
  const jobs=state?.jobs||[];
  if(component==="controller"){
    const digest=state?.controller_release||"builtin";
    const known=(catalogEntries||[]).find(x=>x.component===component&&x.digest===digest)
      ||jobs.find(j=>j.status==="succeeded"&&j.action==="update-controller"&&j.proposed?.digest===digest)?.proposed;
    const record=state?.controller_release_identity;
    return {digest,version:known?.version||(record?.digest===digest?record.version:null)||(digest==="builtin"?config?.builtinVersion:null)};
  }
  if(component==="api"||component==="runner"){
    let observed=state?.release_runtime?.[component];
    const recorded=state?.backend_versions?.[component];
    // A rollback to an older runner may no longer report its own build.
    const completed=jobs.find(j=>j.status==="succeeded"&&["update-backend","rollback-backend"].includes(j.action)&&j.proposed?.component===component&&j.target_version===recorded);
    if(component==="runner"&&observed&&recorded&&observed.lambda_version!==recorded&&completed&&Date.parse(completed.completed)>Date.parse(observed.observed_at))observed=null;
    const lambdaVersion=observed?.lambda_version||recorded;
    const known=lambdaVersion&&jobs.find(j=>j.status==="succeeded"&&j.action==="update-backend"&&j.proposed?.component===component&&j.target_version===lambdaVersion)?.proposed;
    return {digest:known?.digest,version:observed?.version||known?.version,lambdaVersion};
  }
  if(["opencode","code-server","codex"].includes(component)){
    const actual=(component==="codex"?state?.diagnostics?.codex_version:null)||state?.tool_versions?.[component];
    const known=jobs.find(j=>j.status==="succeeded"&&j.action==="update-tool"&&j.proposed?.tool===component&&j.proposed?.tool_version===actual)?.proposed;
    return {digest:known?.digest,version:known?.version};
  }
  return {};
}
function installedLabel(component){
  const value=installedRelease(component);
  if(value.version)return value.version;
  if(value.digest&&value.digest!=="builtin")return "Release "+value.digest.slice(0,12);
  if(value.lambdaVersion)return "Lambda version "+value.lambdaVersion+" (software version not reported)";
  return "Built-in (software version not reported)";
}
function alreadyInstalled(item){
  const actual=installedRelease(item.component);
  if(actual.digest&&actual.digest!=="builtin")return actual.digest===item.digest;
  // A runtime version is embedded by the immutable release build, not inferred
  // from the latest published version or a Lambda's numeric version.
  return !!actual.version&&actual.version===item.version;
}
function renderInstalledReleases(){
  $("controller-version").textContent="Controller: "+installedLabel("controller");
  $("backend-versions").textContent="Management API: "+installedLabel("api")+" · Lifecycle worker: "+installedLabel("runner");
}
function updateComponent(job){
  const p=job?.proposed||job?.plan?.proposed||{};
  if(!job)return null;
  if(job.action.includes("controller"))return "controller";
  if(job.action.includes("backend"))return p.component;
  if(job.action==="update-tool")return p.tool;
  if(job.action.includes("infrastructure"))return "infrastructure";
  return null;
}
function compactVersion(component){
  if(component==="infrastructure")return null;
  if(["controller","api","runner"].includes(component))return installedRelease(component).version||null;
  return (component==="codex"?state?.diagnostics?.codex_version:null)||state?.tool_versions?.[component]||null;
}
function updateStatus(job){
  const rollback=job.action.startsWith("rollback");
  const settings=job.action==="configure-infrastructure";
  if(job.status==="awaiting-approval")return rollback?"Confirm rollback":settings?"Review settings":"Ready to install";
  if(job.status==="queued")return "Waiting to start";
  if(job.status==="running")return rollback?"Restoring previous version…":settings?"Applying changes…":"Installing…";
  if(job.status==="succeeded")return rollback?"Rollback complete":settings?"Settings updated":"Installed";
  if(job.status==="failed")return rollback?"Rollback failed":settings?"Settings update failed":"Update failed";
  if(job.status==="cancelled")return "Cancelled";
  return "Waiting for status";
}
function renderUpdateJob(job,controls,inline=true){
  const component=updateComponent(job),proposal=job.proposed||job.plan?.proposed||{};
  const rollback=job.action.startsWith("rollback"),infra=component==="infrastructure";
  const box=element("div","",inline?"update-review":"job update-review");
  if(!inline)box.append(element("h3",(releaseLabels[component]||"Software")+" · "+(rollback?"Rollback":"Update")));
  const heading=element("h4",updateStatus(job),job.status==="running"||job.status==="queued"?"update-progress":"");
  box.append(heading);
  if(job.status==="awaiting-approval"){
    if(infra){
      const current=job.plan?.current||{},next=proposal.settings||{};
      for(const [key,label,unit] of [["log_retention_days","Log retention"," days"],["api_rate","API rate","/sec"],["api_burst","API burst",""]]){
        if(next[key]!==undefined&&current[key]!==next[key])box.append(element("p",label+": "+(current[key]??"Not reported")+" → "+next[key]+unit));
      }
      box.append(element("p","Shorter log retention may permanently expire older logs. Your workspace volume is retained."));
    }else if(rollback){
      box.append(element("p","Restore the previous verified "+(releaseLabels[component]||"component")+" version. Your workspace data is retained."));
    }else{
      const target=proposal.tool_version||proposal.version,current=compactVersion(component);
      if(target)box.append(element("p",current&&current!==target?current+" → "+target:"Install version "+target,"update-version-change"));
      box.append(element("p",component==="controller"?"The controller will need a reload when installation finishes.":component==="api"||component==="runner"?"The new version is checked before activation. Your workspace data is retained.":"The workspace tool may restart. Save active work before continuing."));
    }
  }else if(job.status==="running"||job.status==="queued"){
    const target=proposal.tool_version||proposal.version;
    if(target&&!rollback)box.append(element("p","Version "+target));
    if(job.status==="queued")box.append(element("p","Starts automatically."));
    if(!inline)box.append(element("p","You can close the app and check back later."));
  }else if(job.status==="succeeded"&&proposal.version&&!rollback&&!infra){
    box.append(element("p","Version "+(proposal.tool_version||proposal.version)));
  }
  if(job.error)box.append(element("p",job.error,"update-error"));
  if(controls&&job.status==="awaiting-approval"){
    const row=element("div","","actions"),approve=element("button",rollback?"Confirm rollback":infra?"Apply changes":"Install update","primary"),cancel=element("button","Cancel","quiet");
    approve.disabled=busy;cancel.disabled=busy;
    approve.onclick=()=>{
      // Preserve the original server-required confirmation for infrastructure.
      if(infra&&!confirm("Approve these infrastructure settings? Shorter log retention may permanently expire older logs."))return;
      mutate("approve",{id:job.id,digest:job.plan_digest,confirm:infra});
    };
    cancel.onclick=()=>mutate("cancel",{id:job.id});
    row.append(approve,cancel);box.append(row);
  }else if(controls&&(job.status==="queued"||(["update-backend","rollback-backend"].includes(job.action)&&["prepare","publish","health-check"].includes(job.step)&&job.status==="running"))){
    const row=element("div","","actions"),cancel=element("button",job.step==="waiting-for-turn"?"Cancel update":"Cancel","quiet");
    cancel.disabled=busy;cancel.onclick=()=>mutate("cancel",{id:job.id});row.append(cancel);box.append(row);
  }
  // Raw digests and machine-oriented status are useful for troubleshooting,
  // but not necessary for deciding whether to install a release.
  const details=element("details",""),summary=element("summary","Technical details");
  const technical={status:job.status,step:job.step,proposal};
  if(job.plan_digest)technical.plan_digest=job.plan_digest;
  if(job.previous_version)technical.previous_lambda_version=job.previous_version;
  if(job.target_version)technical.target_lambda_version=job.target_version;
  details.append(summary,element("div",JSON.stringify(technical,null,2),"changes"));box.append(details);
  return box;
}
function controllerNeedsReload(job){
  if(job?.status!=="succeeded"||updateComponent(job)!=="controller"||location.pathname?.startsWith("/recovery"))return false;
  const script=document.querySelector?.('script[type="module"]');
  const loaded=script?.src?new URL(script.src,location.origin).searchParams.get("release")||"builtin":"builtin";
  return loaded!==(state.controller_release||"builtin");
}
function maintenanceFeedback(message,reauth=false,scroll=false,error=false){
  const box=$("update-feedback");box.hidden=!message;box.textContent=message||"";box.className="update-feedback"+(reauth||error?" error":"");
  if(reauth){const sign=element("button","Sign in again","primary");sign.onclick=logout;box.append(sign);}
  if(scroll&&message)box.scrollIntoView?.({block:"center"});
}
function softwareQueueEligible(item){
  if(["controller","api","runner"].includes(item.component))return true;
  const feature={opencode:"opencode","code-server":"vscode",codex:"codex"}[item.component];
  return !!feature&&!!state.instance_id&&state.power==="running"&&featureEffective()[feature]&&
    (!state.feature_policy_ready||!!state.features_applied&&featureEffective(state.features_applied)[feature]);
}
function latestByComponent(items){
  const version=v=>String(v).split(".").map(Number);
  const newer=(a,b)=>{const x=version(a.version),y=version(b.version);for(let i=0;i<3;i++)if(x[i]!==y[i])return x[i]>y[i];return false;};
  const map=new Map();
  for(const item of items)if(!map.has(item.component)||newer(item,map.get(item.component)))map.set(item.component,item);
  return [...map.values()];
}
function submitUpdateQueue(items){
  if(!items.length||busy)return;
  const lines=items.map(item=>(releaseLabels[item.component]||item.component)+" "+item.version);
  if(!confirm((items.length===1?"Install this software update?":"Install these software updates?")+"\n\n"+lines.join("\n")+"\n\nUpdates start automatically and install one at a time, even if you close the app. Save open work before updating workspace tools."))return;
  mutate("catalog-release",{id:crypto.randomUUID(),digests:items.map(x=>x.digest),confirm:true});
}
function renderReleaseCatalog(){
  if(!state)return;
  renderInstalledReleases();
  const persisted=[...state.jobs,...(state.update_queue||[])];
  if(pendingUpdateJob&&persisted.some(j=>j.id===pendingUpdateJob.id))pendingUpdateJob=null;
  pendingQueueJobs=pendingQueueJobs.filter(j=>!persisted.some(x=>x.id===j.id));
  const waiting=[...(state.update_queue||[]),...pendingQueueJobs];
  const allJobs=[...(pendingUpdateJob?[pendingUpdateJob]:[]),...state.jobs,...waiting];
  const active=allJobs.filter(j=>!terminal.has(j.status));
  const live=active.find(j=>j.step!=="waiting-for-turn");
  const activeOperation=!!state.stop_requested||active.length>0;
  const locked=busy||catalogLoading||activeOperation;
  const queueSupported=state.update_queue_supported===true;
  const queueAllowed=queueSupported&&!state.stop_requested&&(!live||queueActions.has(live.action));
  const occupied=new Set(active.map(updateComponent).filter(Boolean));
  const available=(catalogEntries||[]).filter(x=>!alreadyInstalled(x));
  const remaining=available.filter(x=>!occupied.has(x.component));
  const queueChoices=latestByComponent(remaining.filter(softwareQueueEligible));
  const components=[...new Set(["controller","api","runner",...(catalogEntries||[]).map(x=>x.component),...waiting.map(updateComponent).filter(Boolean),...active.filter(j=>updateActions.has(j.action)).map(updateComponent).filter(Boolean)])];
  const check=$("check-updates");check.disabled=catalogLoading||busy;check.textContent=catalogLoading?"Checking…":"Check for updates";
  const all=$("update-all");all.hidden=!queueSupported;all.disabled=busy||catalogLoading||!queueAllowed||!queueChoices.length;
  all.textContent="Update all";all.onclick=()=>submitUpdateQueue(queueChoices);
  const help=$("update-queue-help");help.hidden=!queueSupported&&!available.length;
  help.textContent=queueSupported?"Updates install automatically, one at a time, even if you close the app. You can come back here to check progress. Infrastructure settings require separate approval.":"Install the Management API and Lifecycle worker updates to enable automatic installation of multiple updates.";
  const status=$("catalog-status");
  if(catalogLoading)status.textContent="Checking for updates…";
  else if(catalogError)status.textContent="Unable to check for updates.";
  else if(catalogEntries===null)status.textContent="Check for available updates.";
  else if(!available.length)status.textContent=catalogEntries.length?"All listed releases are installed.":"No releases published yet.";
  else status.textContent=remaining.length+" update"+(remaining.length===1?"":"s")+" available";
  if(waiting.length)status.textContent+=" · "+waiting.length+" waiting to start";
  if(activeOperation&&!active.some(j=>updateActions.has(j.action))&&remaining.length)status.textContent+=" · Another operation is active.";
  const latestFor=name=>active.find(j=>updateComponent(j)===name)||allJobs.find(j=>updateActions.has(j.action)&&updateComponent(j)===name);
  const currentJobs=components.map(latestFor);
  const reload=controllerNeedsReload(latestFor("controller"));
  const key=JSON.stringify([components.map(c=>[c,compactVersion(c),installedRelease(c)]),available,currentJobs,busy,catalogLoading,activeOperation,reload,!!state.stop_requested,catalogEntries!==null,queueSupported,queueAllowed,queueChoices,waiting]);
  if(key===catalogRenderKey)return;
  catalogRenderKey=key;
  const list=$("release-catalog");list.replaceChildren();
  for(const name of components){
    const row=element("div","","update-row");row.id="update-"+name;
    const head=element("div","","update-row-head"),info=element("div","","update-row-info");
    const version=compactVersion(name),choices=available.filter(x=>x.component===name),job=latestFor(name);
    info.append(element("h3",releaseLabels[name]||name),
      element("p",name==="infrastructure"?"Management settings":version?"Installed "+version:"Installed version not reported"));
    head.append(info);row.append(head);
    if(job&&!terminal.has(job.status)){
      row.append(renderUpdateJob(job,true));list.append(row);continue;
    }
    if(name==="controller"&&reload){
      const completed=element("div","","update-review"),b=element("button","Reload controller","primary");
      completed.append(element("h4","Installed"),element("p","Reload to open the installed version."));
      b.onclick=()=>location.reload();completed.append(b);row.append(completed);list.append(row);continue;
    }
    if(job&&job.status==="failed")row.append(renderUpdateJob(job,false));
    if(choices.length){
      for(const item of choices){
        const choice=element("div","","update-choice");choice.append(element("span","Available "+item.version));
        if(queueSupported&&softwareQueueEligible(item)){
          const b=element("button",job?.status==="failed"?"Retry update":"Install update","primary");
          b.disabled=busy||catalogLoading||!queueAllowed;b.onclick=()=>submitUpdateQueue([item]);choice.append(b);
        }else if(queueSupported&&name!=="infrastructure"){
          choice.append(element("span","Start workspace and enable tool","update-state"));
        }else if(!activeOperation){
          const b=element("button",job?.status==="failed"?"Retry update":"Review update","primary");
          b.disabled=locked;b.onclick=()=>mutate("catalog-release",{id:crypto.randomUUID(),digest:item.digest});choice.append(b);
        }else choice.append(element("span","Waiting for current operation","update-state"));
        row.append(choice);
      }
    }else if((catalogEntries||[]).some(x=>x.component===name&&alreadyInstalled(x))){
      head.append(element("span","Installed","update-state current"));
    }
    list.append(row);
  }
}
function renderSettingsDirectory(){
  const rows=connectionRows();
  $("settings-urls").replaceChildren(...rows.map(([name,url,enabled,key])=>{
    const row=element("div","","job");row.append(element("h3",name),element("p",url||"Pair workspace to obtain address","url-value"));
    if(key){const actual=state.features_applied?featureEffective(state.features_applied)[key]:null;
      row.append(element("p",actual!==null&&actual!==enabled?"Pending application · "+(enabled?"enable":"disable"):!enabled?"Disabled in saved settings":state.power!=="running"?"Enabled · workspace offline":actual===null?"Enabled · not yet verified":"Enabled · private connection"));}

    if(url){const copy=element("button","Copy","quiet");copy.onclick=async()=>{try{await navigator.clipboard.writeText(url);notice("Address copied.");}catch{notice("Select and copy the displayed address.");}};row.append(copy);
      if(enabled&&url.startsWith("https://")&&(!key||state.power==="running")){const a=element("a","Open");a.href=url;a.target="_blank";a.rel="noreferrer";a.className="settings-open";row.append(a);}}
    return row;
  }));
  const kv=(label,text)=>{const item=element("div","","job");item.append(element("h3",label),element("p",String(text)));return item;};
  const infrastructure=state.infra||{},form=$("infra-form"),signature=JSON.stringify(infrastructure);
  if(infraRendered!==signature){
    infraRendered=signature;
    for(const [name,value] of Object.entries({log_retention_days:14,api_rate:10,api_burst:20,...infrastructure})){
      const field=form.elements.namedItem(name);if(field)field.value=value;
    }
  }
  form.querySelector("button").disabled=busy||hasPendingOperation();
  form.onsubmit=e=>{e.preventDefault();const data=Object.fromEntries([...new FormData(form)].map(([k,v])=>[k,Number(v)]));if(data.api_burst<data.api_rate){notice("API burst must be at least the API rate.");return;}submitJob("configure-infrastructure",data);};
  $("settings-infra").replaceChildren(kv("Installation ID",config.installation),kv("AWS region",state.config.region),kv("Instance",state.instance_id||"Not installed"),kv("Workspace volume",state.volume_id||"Not reported"),kv("Log retention",(infrastructure.log_retention_days??14)+" days"),kv("API throttle",(infrastructure.api_rate??10)+" requests/sec · burst "+(infrastructure.api_burst??20)),kv("Versions","Controller "+installedLabel("controller")+" · API "+installedLabel("api")+" · Runner "+installedLabel("runner")+" · Hub "+(state.hub_version||"not installed")));
  const hourly=state.config.hourly_compute_cents/100||state.compute_price_usd,gb=state.config.workspace_gb+(state.instance_id?state.config.root_gb:0),rate=state.config.gp3_monthly_mills_per_gib/1000||state.storage_price_usd;
  const retained=state.retained_storage_gb,reported=verifiedBudgetUsage(),scope=savedBudget().budget_scope,actual=reported?.costs?.total?.actual,bedrock=reported?.costs?.bedrock?.actual;
  const retainedKnown=Number.isInteger(retained)&&JSON.stringify(state.retained_storage_ids||[])===JSON.stringify([...(state.retained_volumes||[])].sort());
  $("cost-breakdown").replaceChildren(kv("Software updates","Immutable GitHub releases; no separate signing key"),kv("Persistent EBS storage",gb+" GiB provisioned"+(rate?" · estimated $"+(rate*gb).toFixed(2)+"/month":" · regional price not available")+" (continues while stopped)"),kv("Compute",hourly?"$"+hourly.toFixed(4)+"/hour · $"+(hourly*state.config.monthly_runtime_hours).toFixed(2)+" at the configured monthly limit":"Set an hourly override or enable cost insights"),kv("Public IPv4","$0.005/hour while assigned · about $"+(0.005*state.config.monthly_runtime_hours).toFixed(2)+" at the runtime limit"),kv("Other retained resources",(state.snapshots||[]).length+" snapshots · "+(state.retained_volumes||[]).length+" retained data volumes"+(retainedKnown?" · "+retained+" GiB"+(rate?" · estimated $"+(rate*retained).toFixed(2)+"/month for retained disks":""):"")+" (snapshots charged separately)"),kv(scope==="account"?"Billing account reported spend":"Workspace attributed spend",actual!=null?"$"+Number(actual).toFixed(2)+" this month · "+(scope==="workspace"?"may omit untagged charges":"billing data may lag"):budgetStatus()),kv(scope==="account"?"Billing account Bedrock spend":"Workspace Bedrock attributed spend",bedrock!=null?"$"+Number(bedrock).toFixed(2)+" this month · billing data may lag or be incomplete":budgetStatus()),kv("Management plane","On-demand Lambda, API Gateway, DynamoDB, S3 and logs. Actual bill depends on requests, history and account allowances."));
}
// Derive setup progress from the saved workspace state, not browser storage.
// This also resumes safely after a refresh, a failed install or a compute rebuild.
function setupStage(live,power){
  if(live?.action==="install")return "installing";
  if(!state.instance_id)return "review";
  if(state.jobs.find(j=>j.action==="install")?.status==="failed"&&!state.tailnet_dns)return "failed";
  if(state.tailnet_dns&&(state.ai?.default||!featureEffective().managed_ai))return "complete";
  if(power!=="running")return "start";
  return state.tailnet_dns?"ai":"pair";
}
function setupLiveJob(live,stage){
  if(!live||stage==="complete")return null;
  if(live.action==="install")return live;
  if(!state.instance_id&&["configure","configure-features","configure-budget","configure-recommended"].includes(live.action))return live;
  if(state.instance_id&&["start","pair-tailscale","configure-providers"].includes(live.action))return live;
  return null;
}
function openTailscaleGuide(){
  showPage("workspace");
  if(state?.tailscale_setup_supported){$("tailscale-automatic").open=true;$("tailscale-automatic").scrollIntoView({block:"start"});}
  else {$("tailscale-guide").open=true; $("tailscale-guide").scrollIntoView({block:"start"});}
}
let lastTailnetPaired=null;
let tailnetBusy=false, tailnetPlan=null;
function renderTailscaleGuide(live,power){
  const paired=!!state.instance_id&&!!state.tailnet_dns, canPair=!!state.instance_id&&!paired&&power==="running"&&!live;
  if(paired!==lastTailnetPaired){
    $("tailscale-guide").open=!paired&&!state.tailscale_setup_supported;
    $("tailscale-automatic").open=!paired;
    lastTailnetPaired=paired;
  }
  const automatic=!!state.tailscale_setup_supported, federation=!!state.tailscale_federation;
  $("tailscale-automatic").hidden=!automatic;
  $("tailnet-setup-state").textContent=federation?"Automatic future enrollment is enabled.":state.tailscale_network_prepared?"Tailnet prepared. Connect or retry when the workspace is running.":"Prepare your private network in one guided setup.";
  $("tailnet-federation").disabled=!state.tailscale_federation_available||federation;
  $("tailnet-federation-help").textContent=federation?"Future servers can generate a short-lived key without another API access token.":state.tailscale_federation_available?"Optional: enable outbound identity federation once in AWS IAM → Account settings. Only the exact lifecycle role and enrollment-key scope will be trusted.":"Optional future enrollment requires a one-time management-stack update. Basic automatic setup works without it.";
  $("tailnet-review").disabled=!!live||busy||tailnetBusy||!!state.stop_requested;
  $("tailnet-apply").disabled=$("tailnet-review").disabled;
  $("tailnet-disable").hidden=!federation;
  $("tailnet-disable").disabled=$("tailnet-review").disabled;
  $("pair-retry").hidden=!automatic||!state.instance_id||power!=="running";
  $("pair-retry").disabled=!!live||busy||tailnetBusy||!!state.stop_requested;
  $("pair-federated").hidden=!automatic||!federation||!state.instance_id||power!=="running"||paired;
  $("pair-federated").disabled=$("pair-retry").disabled;
  $("pair-form").hidden=!canPair;
  $("pair-availability").hidden=paired||canPair;
  $("pair-availability").textContent=live?"Wait for the current operation to finish before enrolling.":power==="running"?"Finish workspace setup before enrolling.":"Prepare steps 1–4 now. Install or start the workspace before generating a key and enrolling.";
  $("tailscale-back-to-setup").hidden=!!state.instance_id;
}
function renderSetup(live,power){
  const stage=setupStage(live,power),locked=!!live||busy||!!state.stop_requested||["pending","stopping"].includes(power),setupLive=setupLiveJob(live,stage);
  $("setup-panel").hidden=stage==="complete";
  $("server-control").hidden=!state.instance_id||stage==="installing";
  const messages={
    review:"Review your settings and install your private workspace.",
    installing:live?.status==="awaiting-approval"?"Review and approve your installation plan.":"Workspace installation is in progress.",
    failed:"Installation needs attention before you can finish setup.",
    start:"Start the workspace to continue setup.",
    pair:"Connect Tailscale to enable private access to your workspace.",
    ai:"Connect an AI provider and choose a default model.",
    complete:"Your workspace is ready."
  };
  $("setup-step").textContent=setupLive&&setupLive.action!=="install"?(setupJobNames[setupLive.action][0]+" · "+setupJobStatus(setupLive)):messages[stage];
  $("setup-next").textContent=stage==="installing"?"View installation":setupLive?(setupLive.status==="awaiting-approval"?"Review changes":"View progress"):"Continue setup";
  $("setup-next").onclick=()=>showPage("setup");
  // Show only the actual setup task, in place of the review/follow-up.
  // Unrelated software updates and maintenance belong in Activity/Maintain.
  $("setup-review").hidden=stage!=="review"||!!setupLive;
  $("setup-followup").hidden=["review","installing"].includes(stage)||!!setupLive;
  $("setup-operation").hidden=!setupLive;
  $("setup-job").replaceChildren(...(setupLive?[renderJob(setupLive,true,"setup")]:[]));
  $("setup-blocked").hidden=!live||!!setupLive||stage==="complete";
  const error=state.jobs.find(j=>stage==="failed"?j.action==="install":["install","configure","configure-features","configure-budget","configure-recommended"].includes(j.action));
  $("setup-error").hidden=!!setupLive||!(error?.status==="failed"&&["review","failed"].includes(stage));
  $("setup-error-text").textContent=error?.error||"Check Activity for the operation result.";
  const cfg=state.config,flags=featureEffective(),rate=effectiveInstanceRate(cfg);
  const spec=instanceSpecs[cfg.instance_type];
  const machineSummary=[
    ["Instance",cfg.instance_type+(spec?" · "+spec[0]+" vCPU · "+spec[1]+" GiB RAM":"")],
    ["Region",cfg.region],
    ["Workspace disk",cfg.workspace_gb+" GiB · stores your files"],
    ["System disk",cfg.root_gb+" GiB · operating system"]
  ];
  const runtimeSummary=[
    ["Automatic shutdown",cfg.max_session_hours+"h per session · "+cfg.monthly_runtime_hours+"h/month"],
    ["Inactivity stop",cfg.idle_minutes?(flags.hub&&flags.docker?cfg.idle_minutes+" minutes, when checks confirm inactivity":"Paused · requires Hub and Docker"):"Off"],
    ["Automatic backups",cfg.backup_interval_hours?"Every "+cfg.backup_interval_hours+"h while stopped":"Off · manual backups available"]
  ];
  const storageRate=cfg.gp3_monthly_mills_per_gib/1000||state.storage_price_usd;
  const costSummary=[
    ["Compute rate",rate?rateLabel(rate)+" · "+priceSource(rate):"Regional quote pending"],
    ["Compute at monthly allowance",rate?moneyEstimate(rate,cfg.monthly_runtime_hours)+"/month (compute only)":"Price unavailable"],
    ["Disk storage after installation",storageRate?"About $"+((cfg.root_gb+cfg.workspace_gb)*storageRate).toFixed(2)+"/month":"Regional quote pending"],
    ["Total budget alert",savedBudget().budget_scope==="off"?"Disabled":"$"+cfg.monthly_budget_usd+"/month · "+(savedBudget().budget_scope==="account"?"account-wide":"workspace only")],
    ...(savedBudget().budget_scope==="off"?[]:[["Bedrock budget alert","$"+cfg.ergo_monthly_budget_usd+"/month · within total alert"]])
  ];
  for(const [id,summary] of [["setup-config-summary",machineSummary],["setup-runtime-summary",runtimeSummary],["setup-cost-summary",costSummary]]){
    $(id).replaceChildren(...summary.map(([label,value])=>{
      const row=element("div","","setup-summary-row");row.append(element("span",label),element("strong",value));return row;
    }));
  }
  $("setup-features-summary").textContent=features.filter(([key])=>flags[key]).map(([,label])=>label).join(", ")||"No optional features enabled";
  $("setup-install").disabled=locked;
  const recommended=state.recommended_setup;
  const differs=!!recommended&&(Object.entries(recommended.config).some(([key,value])=>cfg[key]!==value)||Object.entries(recommended.features).some(([key,value])=>featureValues()[key]!==value)||recommended.ai_concurrency!==state.ai?.concurrency);
  $("setup-recommendation").hidden=!differs||stage!=="review"||!!setupLive;
  $("setup-recommended").disabled=locked;
  $("setup-recommended").onclick=()=>submitJob("configure-recommended");
  $("setup-tailscale-help").onclick=openTailscaleGuide;
  $("tailscale-back-to-setup").onclick=()=>showPage("setup");
  for(const b of document.querySelectorAll("#setup-review [data-settings]"))b.disabled=locked;
  for(const b of document.querySelectorAll("[data-setup-return]"))b.hidden=!!state.instance_id;
  const next=$("setup-followup-next");
  $("setup-followup-title").textContent=({failed:"Installation needs attention",start:"Start your workspace",pair:"Private access",ai:"AI provider",complete:"Setup complete"})[stage]||"";
  $("setup-followup-text").textContent=messages[stage];
  next.textContent=({failed:"View maintenance and recovery",start:"Start workspace",pair:"Configure Tailscale",ai:"Configure AI provider",complete:"Open workspace"})[stage]||"";
  next.disabled=locked&&["start","pair","ai"].includes(stage);
  next.onclick=()=>{
    if(stage==="start")submitJob("start");
    else if(stage==="ai")openSettings("provider-settings");
    else if(stage==="failed")showPage("maintenance");
    else if(stage==="pair")openTailscaleGuide();
    else showPage("workspace");
  };
  const emergency=!!live&&(["running","pending","stopping"].includes(power)||live.action==="install"&&live.status!=="awaiting-approval");
  for(const id of ["stop-now","setup-stop-now"]){$(id).hidden=!emergency||(id==="setup-stop-now"&&!setupLive);$(id).disabled=busy||!!state.stop_requested;}
}
let overviewToolSignature;
function renderOverviewStudio(power,live){
  const hero=$("workshop-hero"),list=$("overview-tool-list");
  if(!hero||!list)return; // Older cached shell.
  const updating=live?.status==="running"&&updateActions.has(live.action);
  const paired=!!state.instance_id&&/^[a-z0-9.-]+\.ts\.net$/.test(state.tailnet_dns||"");
  hero.setAttribute("data-state",updating?"updating":["running","stopped","pending","stopping","absent","offline"].includes(power)?power:"unknown");
  $("workshop-message").textContent=updating?"Updating your workshop":
    ({running:paired?"Your workshop is open.":"Your server is running.",stopped:"Ready when you are.",pending:"Opening your workshop…",stopping:"Closing your workshop…",absent:"Make it your workspace.",offline:"Connection interrupted"})[power]||"Your workshop";
  $("overview-tools").hidden=!paired;
  $("overview-tools-hint").textContent=power==="running"?"":power==="offline"?"Server status is unavailable.":"Start the server to open your private tools.";
  const rows=paired&&power==="running"?[...workspaceLinkRows(),["SSH details",null,true,"ssh"]]:[];
  const signature=JSON.stringify(rows);
  if(signature===overviewToolSignature)return; // Preserve focus across polls.
  overviewToolSignature=signature;
  list.replaceChildren();
  const glyphs={opencode:">_",vscode:"</>",files:"▱",hub:"▣",ssh:">_"};
  for(const [name,url,,key] of rows){
    const row=element(url?"a":"button","","workshop-tool");
    if(url){row.href=url;row.target="_blank";row.rel="noreferrer";}
    else{row.type="button";row.onclick=()=>showPage("workspace");}
    const glyph=element("span",glyphs[key],"tool-glyph"),arrow=element("span",url?"↗":"›","tool-arrow");
    for(const node of [glyph,arrow])node.setAttribute("aria-hidden","true");
    row.append(glyph,element("strong",name),arrow);list.append(row);
  }
}
function render(){
  const live=state.jobs.find(j=>!terminal.has(j.status))||state.update_queue?.[0];
  const power=state.power||"absent";
  $("power").textContent=power==="absent"?"Not installed":power.charAt(0).toUpperCase()+power.slice(1);
  $("server-detail").textContent=state.instance_id?state.config.instance_type+" · "+state.config.region:"Install your private development workspace.";
  $("connection").textContent="Connected";
  renderOverviewStudio(power,live);
  $("runtime").textContent=((state.runtime_seconds||0)/3600).toFixed(1)+" h";
  $("runtime-limit").textContent="of "+state.config.monthly_runtime_hours+" hours";
  $("runtime-progress").value=Math.min(100,(state.runtime_seconds||0)/(state.config.monthly_runtime_hours*36));
  renderBudget();
  $("active-job").replaceChildren(live?renderJob(live,true):element("p","No operation running."));
  $("history").replaceChildren(...[...(state.update_queue||[]),...state.jobs].map(j=>renderJob(j,false)));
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
    for(const [name,url] of workspaceLinkRows()){
      const a=element("a",name);a.href=url;a.target="_blank";a.rel="noreferrer";links.append(a);
    }
    links.append(element("p","SSH: dev@"+state.tailnet_dns+" · port 22"));
  }
  renderSetup(live,power);
  const versions=state.backend_versions||{},history=state.backend_history||{};

  $("rollback-api").disabled=!!live||!history.api?.length;
  $("rollback-runner").disabled=!!live||!history.runner?.length;
  $("tool-versions").textContent="OpenCode: "+(state.tool_versions?.opencode||"bundled")+" · VS Code: "+(state.tool_versions?.["code-server"]||"bundled")+" · Codex: "+(state.diagnostics?.codex_version||state.tool_versions?.codex||"not yet reported");
  const d=state.diagnostics||{};
  $("diagnostics").textContent=state.diagnostics?Object.entries(d).filter(([k])=>k.startsWith("dev-")||["tailscaled","bootstrap","clouddev-ai","clouddev-ai-token.timer"].includes(k)).map(([key,value])=>key+": "+value).join(" · "):"Health checks refresh automatically while running.";
  $("diagnostic-time").textContent=state.diagnostic_at?"Last reported: "+new Date(state.diagnostic_at).toLocaleString():"No health check yet";
  const metrics=$("machine-health");metrics.replaceChildren();
  for(const [key,label] of [["memory_used_percent","Memory"],["workspace_disk_used_percent","Workspace disk"],["root_disk_used_percent","System disk"]]){
    if(Number.isInteger(d[key])){const row=element("div","","metric-row"),progress=element("progress","");progress.max=100;progress.value=d[key];row.append(element("span",label+" · "+d[key]+"%"),progress);metrics.append(row);}
  }
  if(typeof d.load_1m==="number")metrics.append(element("p","1-minute load: "+d.load_1m+" · "+d.cpu_count+" CPUs · "+Math.round((d.memory_total_mib||0)/1024*10)/10+" GiB RAM"));
  $("codex-state").textContent=state.codex_setup_error||((d.codex_version||state.tool_versions?.codex)?"Installed · "+(d.codex_version||state.tool_versions.codex):"Codex setup has not been verified yet.");
  $("hub-state").textContent=state.hub_setup_error||(state.hub_version?"Installed · "+state.hub_version:"Install the Development Hub on your running workspace.");
  const act=d.hub_activity;
  $("idle-status").textContent=state.config.idle_minutes?((!featureEffective().hub||!featureEffective().docker)?"Idle stop paused because Development Hub or Docker is disabled":!act?.known?"Idle stop enabled; waiting for reliable activity data":act.idle?"Idle checks clear · waiting for configured interval":"Idle stop blocked by activity or unknown external sessions"):"Idle stop disabled";
  $("agent-activity").textContent=act?.known?act.agents+" active agents · "+act.previews+" assigned previews":"Hub activity not reported";
  const hourly=state.config.hourly_compute_cents||((state.compute_price_usd||0)*100);
  $("compute-estimate").textContent=hourly?"Estimated month-to-date EC2 compute: $"+((state.runtime_seconds||0)/3600*hourly/100).toFixed(2)+" · excludes storage, network, AI and taxes":"AWS list price unavailable. Set an hourly price override in Settings.";
  const samples=state.sizing_samples||[],memory={ "t3a.medium":4096,"t3.medium":4096,"t3a.large":8192,"t3.large":8192 };
  let advice=featureEffective().sizing_advice?"Collecting load and RAM samples for sizing advice.":"Automatic sizing advice disabled.";
  if(featureEffective().sizing_advice&&samples.length>=3){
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
  renderReleaseCatalog();
  renderTailscaleGuide(live,power);

  const resetRunner=state.release_runtime?.runner||{},resetReady=resetRunner.reset_protocol===1&&(!state.backend_versions?.runner||state.backend_versions.runner===resetRunner.lambda_version);
  $("reset-requirements").hidden=resetReady;
  $("reset-full-link").href="https://"+state.config.region+".console.aws.amazon.com/cloudshell/home?region="+state.config.region;
  document.querySelectorAll("[data-action]").forEach(b=>{
    const a=b.dataset.action;b.disabled=!!live||busy||!!state.stop_requested||(a==="install"?!!state.instance_id||["pending","stopping"].includes(power):!state.instance_id)||(a==="start"&&power!=="stopped")||(a==="stop"&&!["running","pending"].includes(power))||(["reinstall-workspace","factory-reset"].includes(a)&&(!resetReady||!["running","stopped"].includes(power)||!!state.update_queue?.length))||(a==="backup"&&power!=="stopped")||(["diagnose","install-codex","install-hub"].includes(a)&&power!=="running");
  });
  const flags=featureEffective();
  for(const node of document.querySelectorAll("[data-feature]"))node.hidden=!flags[node.dataset.feature];
  const aiTab=document.querySelector('[data-page="ai"]');aiTab.hidden=!flags.usage_display;
  if(aiTab.hidden&&aiTab.getAttribute("aria-current")==="page")document.querySelector('[data-page="overview"]').click();
  renderConfig();
  renderSettingsDirectory();
  maybeCheckCatalog();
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
  $("cancel-schedule").disabled=$("schedule-stop").disabled=busy||hasPendingOperation();
  const minutes=Math.floor(remaining/60);
  $("session-cost").textContent=featureEffective().cost_insights&&(state.config.hourly_compute_cents||state.compute_price_usd)?"Estimated session compute: $"+(elapsed/3600*(state.config.hourly_compute_cents/100||state.compute_price_usd)).toFixed(2):"";
  $("session-remaining").textContent=remaining<60?"Less than a minute":Math.floor(minutes/60)+"h "+minutes%60+"m";
}
setInterval(renderSession,15000);
$("schedule-stop").onclick=()=>{const minutes=Number($("stop-delay").value);if(confirm("Automatically power off in "+minutes+" minutes or sooner if a runtime limit is reached? Running tasks will stop."))mutate("jobs",{id:crypto.randomUUID(),action:"schedule-stop",minutes});};
$("cancel-schedule").onclick=()=>submitJob("cancel-scheduled-stop");
document.querySelectorAll("[data-copy]").forEach(b=>b.onclick=async()=>{
  try{
    await navigator.clipboard.writeText(b.dataset.copy);
    b.textContent="Copied";setTimeout(()=>{b.textContent="Copy";},1600);
  }catch{notice("Clipboard unavailable. Select and copy the displayed value.");}
});
const providerNames={bedrock:"Amazon Bedrock",gemini:"Google Gemini",openai:"OpenAI",anthropic:"Anthropic",openrouter:"OpenRouter",mistral:"Mistral",deepseek:"DeepSeek"};
const aiConfig=()=>structuredClone(state.ai||{providers:{},default:null,concurrency:2,rpm:30,tpm:120000});
function sendAi(config,rotate=null,key=null){return mutate("providers",{id:crypto.randomUUID(),config,rotate,key});}
let aiRendered="";
function loadProviderForm(){
  const name=$("provider-name").value,ai=aiConfig(),item=ai.providers[name];
  $("provider-models").value=(item?.models||[]).join(", ");
  $("provider-context").value=item?.context||128000;$("provider-output").value=item?.output||8192;
  $("provider-daily").value=item?item.daily_reserved_tokens??0:1000000;
  $("provider-monthly").value=item?item.monthly_reserved_tokens??0:5000000;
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
  const ai=aiConfig(),editable=!live&&power==="running"&&featureEffective().managed_ai;
  $("ai-state").textContent=editable?(Object.keys(ai.providers).length?"Manage provider credentials and models.":"Connect a provider to start using AI."):!featureEffective().managed_ai?"Managed AI is disabled. Enable it in Features to edit saved providers.":"Start the workspace and wait for active operations to finish.";
  $("save-provider").disabled=!editable;$("save-ai-limits").disabled=!editable;
  const list=$("provider-list");list.replaceChildren();
  for(const [name,item] of Object.entries(ai.providers)){
    const row=element("div","","job");row.append(element("h3",providerNames[name]||name),element("p",item.models.join(", ")||"No models selected"),element("p","Reserved-token allowance: "+(item.daily_reserved_tokens?item.daily_reserved_tokens.toLocaleString():"unlimited")+" / day · "+(item.monthly_reserved_tokens?item.monthly_reserved_tokens.toLocaleString():"unlimited")+" / month"));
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
  const summary=usage?Object.entries(usage.providers||{}).map(([name,v])=>providerNames[name]+": "+v.requests+" requests · "+v.reported_input_tokens+" input / "+v.reported_output_tokens+" output tokens · "+v.throttled+" upstream throttles ("+v.reported_requests+" requests reported token usage) · "+v.reserved_tokens.toLocaleString()+" reserved this month"+(usage.day===new Date().toISOString().slice(0,10)&&Number.isInteger(v.daily_reserved_tokens)?" · "+v.daily_reserved_tokens.toLocaleString()+" reserved today":"")).join("\n")||"No usage recorded":"Usage refreshes while the workspace is running.";
  $("managed-usage").textContent=summary;
  $("ai-usage").textContent=summary;
}
$("provider-name").onchange=loadProviderForm;
$("suggest-ai-allowance").onclick=()=>{$("provider-daily").value=1000000;$("provider-monthly").value=5000000;$("provider-output").value=Math.min(Number($("provider-output").value)||4096,4096);};
$("add-discovered").onclick=()=>{const field=$("provider-models"),selected=$("discovered-models").value;if(selected)field.value=[...new Set([...field.value.split(",").map(s=>s.trim()).filter(Boolean),selected])].join(", ");};
$("provider-form").onsubmit=e=>{
 e.preventDefault();const next=aiConfig(),name=$("provider-name").value,input=$("provider-key"),key=input.value.trim()||null;
 input.value="";const models=[...new Set($("provider-models").value.split(",").map(s=>s.trim()).filter(Boolean))];
 if(name!=="bedrock"&&!next.providers[name]&&!key){notice("Enter a key to connect this provider.");return;}
 next.providers[name]={models,context:Number($("provider-context").value),output:Number($("provider-output").value),daily_reserved_tokens:Number($("provider-daily").value),monthly_reserved_tokens:Number($("provider-monthly").value)};
 if((!next.default||next.default.startsWith(name+"/")&&!models.includes(next.default.slice(name.length+1))))next.default=models.length?name+"/"+models[0]:null;
 sendAi(next,name!=="bedrock"&&key?name:null,name!=="bedrock"?key:null);
};
$("ai-limits").onsubmit=e=>{e.preventDefault();const next=aiConfig();next.default=$("default-model").value||null;next.concurrency=Number($("ai-concurrency").value);next.rpm=Number($("ai-rpm").value);next.tpm=Number($("ai-tpm").value);sendAi(next);};
function maybeCheckCatalog(){
  // If Maintenance was opened during another request, automatically retry
  // the initial catalogue check when rendering after that request completes.
  if(state&&token&&$("maintenance").hidden===false&&!catalogAutoChecked&&!catalogLoading&&!busy)void checkCatalog();
}
async function checkCatalog(){
  if(!token||catalogLoading||busy)return;
  catalogLoading=true;catalogEntries=null;catalogError=false;catalogAutoChecked=true;
  maintenanceFeedback("");renderReleaseCatalog();
  try{
    const result=await api("catalog");
    catalogEntries=result.entries;
  }catch(e){
    catalogError=true;
    maintenanceFeedback(e.message,false,true,true);
  }finally{
    catalogLoading=false;renderReleaseCatalog();
  }
}
$("check-updates").onclick=checkCatalog;
async function saveReleaseSource(value){
  if(!token||busy)return;busy=true;
  try{const result=await api("release-source",{token:value});
    $("release-source-status").textContent=result.connected?"Repository access saved.":"Repository access removed.";
    catalogEntries=null;catalogError=false;catalogAutoChecked=false;renderReleaseCatalog();
  }catch(e){$("release-source-status").textContent=e.message;if(e.message.includes("Fresh sign-in")){const sign=element("button","Sign in again","primary");sign.onclick=logout;$("release-source-status").append(sign);}}
  finally{busy=false;if(state){renderReleaseCatalog();maybeCheckCatalog();}}
}
$("release-source-form").onsubmit=e=>{e.preventDefault();const field=$("release-source-token");const value=field.value;field.value="";saveReleaseSource(value);};
$("clear-release-source").onclick=()=>saveReleaseSource(null);
$("rollback-infra").onclick=()=>submitJob("rollback-infrastructure");

async function refreshUsage(){
  if(document.hidden||Date.now()-usageAt<(state?.power==="running"?300000:900000))return;
  usageAt=Date.now();try{
    const u=await api("usage");lastUsage=u;
    if(state){renderBudget();renderSettingsDirectory();}
  }catch(e){$("actual-spend").textContent="Budget reporting unavailable · not a cap";}
}
async function refresh(afterCurrent=false) {
  if(!token)return false;
  if(refreshInFlight){const result=await refreshInFlight;return afterCurrent?refresh():result;}
  refreshInFlight=(async()=>{
    try{const next=await api("status");if(!token||redirecting)return false;state=next;freshSession=false;$("login").hidden=true;$("dashboard").hidden=false;$("navigation").hidden=false;$("signout").hidden=false;render();if(state.runner_error)notice(state.runner_error);void refreshUsage();return true;}
    catch(e){if(token){$("connection").textContent="Offline";if(!state)authScreen("Unable to connect","Check your connection and try again.",refresh);else{renderOverviewStudio("offline",null);notice(e.message);}}return false;}
  })().finally(()=>{refreshInFlight=null;});
  return refreshInFlight;
}
function operationName(job){
  const action=job?.action;
  const component=updateActions.has(action)?releaseLabels[updateComponent(job)]:null;
  if(component)return component+(action.startsWith("rollback")?" rollback":action==="configure-infrastructure"?" change":" update");
  return ({
    install:"Workspace installation",start:"Workspace startup",stop:"Workspace shutdown",
    configure:"Workspace settings change","configure-recommended":"Recommended setup",
    "configure-budget":"Budget alert change","configure-features":"Developer tool settings change",
    backup:"Workspace backup","destroy-workspace":"Workspace compute removal","reinstall-workspace":"Server reinstallation","factory-reset":"Workspace factory reset",restore:"Backup restoration",
    "pair-tailscale":"Tailscale connection","configure-providers":"AI provider configuration",
    "discover-models":"Model discovery",diagnose:"Workspace health check","install-codex":"Codex setup",
    "install-hub":"Development Hub setup","schedule-stop":"Automatic stop scheduling",
    "cancel-scheduled-stop":"Automatic stop cancellation","delete-backup":"Backup deletion",
    "delete-retained-volume":"Retained disk deletion"
  })[action]||actions[action]||"Operation";
}
function operationFeedback(path,data,result,previous){
  if(path==="stop-now")return "Workspace shutdown requested. You can close the app and check back to confirm the server has stopped.";
  if(Array.isArray(result.jobs)){
    if(!result.jobs.length)return "No new updates were scheduled.";
    const names=result.jobs.map(job=>releaseLabels[updateComponent(job)]||operationName(job)).join(", ");
    return result.jobs.length===1?names+" update scheduled. Installation starts automatically. You can close the app and check back later.":"Updates scheduled: "+names+". Updates install automatically, one at a time. You can close the app and check back later.";
  }
  const job=result.job||previous||{action:data.action};
  const name=operationName(job);
  const status=result.job?.status||(path==="approve"?"queued":path==="cancel"?"cancelled":null);
  if(status==="awaiting-approval")return name+" is ready to review. Review and approve it to continue.";
  if(status==="queued"&&["reinstall-workspace","factory-reset"].includes(job.action))return name+" will back up your workspace and rebuild it automatically. Check Activity for progress; you can close the app.";
  if(status==="queued")return name+" will begin automatically. You can close the app and check back later.";
  if(status==="running")return name+" is in progress. You can close the app and check back later.";
  if(status==="cancelled")return name+" was cancelled.";
  if(status==="succeeded")return name+" completed.";
  if(status==="failed")return name+" failed. Check the operation details.";
  return name+" requested. Check the operation status for progress.";
}
async function mutate(path,data){
  const previous=[...(state?.jobs||[]),...(state?.update_queue||[]),...pendingQueueJobs,pendingUpdateJob].find(j=>j&&j.id===data.id);
  const maintenance=path==="catalog-release"||updateActions.has(data.action)||updateActions.has(previous?.action);
  if(busy){if(maintenance)maintenanceFeedback("Another request is being submitted. Please wait.",false,true);return;}
  busy=true;
  if(maintenance){notice("");maintenanceFeedback(path==="catalog-release"?"Preparing update…":"Submitting request…");renderReleaseCatalog();}
  try{
    const result=await api(path,data);
    if(!maintenance)notice(operationFeedback(path,data,result,previous));
    // Use the returned reviewed plan immediately. A periodic status request
    // may already be in flight and may contain pre-mutation state.
    if(maintenance&&result.job){pendingUpdateJob=result.job;renderReleaseCatalog();}
    if(maintenance&&result.jobs){pendingQueueJobs=[...new Map([...pendingQueueJobs,...result.jobs].map(j=>[j.id,j])).values()].filter(j=>!terminal.has(j.status));renderReleaseCatalog();}
    const refreshed=await refresh(true);
    if(maintenance){
      const job=[...(state?.jobs||[]),...(state?.update_queue||[])].find(j=>j.id===data.id)||pendingUpdateJob||result.job;
      const feedback=operationFeedback(path,data,result,previous);
      maintenanceFeedback(!refreshed?feedback+" Current status is temporarily unavailable; refresh to check progress.":Array.isArray(result.jobs)||path==="cancel"?feedback:"");
      if($("maintenance").hidden!==false)showPage("maintenance");
      renderReleaseCatalog();if(job)$("update-"+updateComponent(job))?.scrollIntoView?.({block:"nearest"});
    }else if(["jobs","providers"].includes(path)&&state?.jobs?.some(j=>j.id===data.id&&j.status==="awaiting-approval")){
      showPage(data.action==="install"||(!state.instance_id&&["configure","configure-features","configure-budget","configure-recommended"].includes(data.action))?"setup":"overview");
    }
  }catch(e){
    if(maintenance){if($("maintenance").hidden!==false)showPage("maintenance");maintenanceFeedback(e.message,e.message.includes("Fresh sign-in"),true,true);}
    else {notice(e.message);if(e.message.includes("Fresh sign-in")){const sign=element("button","Sign in again","primary");sign.onclick=logout;$("notice").append(sign);$("notice").scrollIntoView?.({block:"center"});}}
  }finally{busy=false;if(state)render();}
}
function submitJob(action,proposed){const body={id:crypto.randomUUID(),action};if(proposed)body.config=proposed;return mutate("jobs",body);}
document.querySelectorAll("[data-action]").forEach(b=>b.onclick=()=>submitJob(b.dataset.action));
for(const component of ["api","runner"]){$("rollback-"+component).onclick=()=>mutate("jobs",{id:crypto.randomUUID(),action:"rollback-backend",component});}
$("rollback-controller").onclick=()=>submitJob("rollback-controller");
for(const id of ["stop-now","setup-stop-now"])$(id).onclick=()=>mutate("stop-now",{});
function tailnetInput(mode){return {mode,token:$("tailnet-token").value.trim(),source:$("tailnet-source").value.trim(),federation:$("tailnet-federation").checked,retag:$("tailnet-retag").checked};}
function clearTailnetPlan(clearSecret=true){
  tailnetPlan=null;$("tailnet-plan").hidden=true;
  if(clearSecret)$("tailnet-token").value="";
}
function tailnetMessage(message){$("tailnet-feedback").textContent=message;}
async function tailnetRequest(body){
  tailnetBusy=true;if(state)renderTailscaleGuide((state.jobs||[]).find(job=>!terminal.has(job.status)),state.power);
  try{return await api("pair",body);}
  catch(e){
    tailnetMessage(e.message+(body.mode==="apply"?" Some approved changes may already be applied; review again.":""));
    if(e.message.includes("Fresh sign-in")){clearTailnetPlan();const sign=element("button","Sign in again","primary");sign.onclick=logout;$("tailnet-feedback").append(sign);}
    return null;
  }finally{tailnetBusy=false;if(state)render();}
}
$("tailnet-form").onsubmit=async e=>{
  e.preventDefault();if(tailnetBusy||busy)return;clearTailnetPlan(false);tailnetMessage("Checking your current tailnet…");
  const input=tailnetInput("preview"),result=await tailnetRequest(input);
  if(!result)return;
  tailnetPlan={id:result.id,source:input.source,federation:input.federation,retag:input.retag};
  $("tailnet-changes").replaceChildren(...result.changes.map(change=>element("li",change)));
  $("tailnet-device").textContent=result.device?"Existing device: "+result.device.hostname+" · "+result.device.addresses.join(", ")+" · "+(result.device.owner||"tagged device")+" · "+result.device.id:"";
  $("tailnet-role").textContent=result.role?"Trusted AWS role: "+result.role:"";
  $("tailnet-plan").hidden=false;tailnetMessage("");$("tailnet-plan").scrollIntoView({block:"start"});
};
$("tailnet-apply").onclick=async()=>{
  if(!tailnetPlan||tailnetBusy||busy)return;
  const input=tailnetInput("apply");
  if(["source","federation","retag"].some(key=>input[key]!==tailnetPlan[key])){clearTailnetPlan(false);tailnetMessage("Options changed; review again.");return;}
  const body={...input,id:tailnetPlan.id,confirm:true};
  clearTailnetPlan();tailnetMessage("Applying reviewed network changes…");
  const result=await tailnetRequest(body);
  if(result){tailnetMessage(result.job?"Network prepared. The app will attempt to connect your workspace to Tailscale automatically. You can revoke your temporary API token in Tailscale now.":"Network prepared. Revoke your temporary API token. Install or start the workspace to continue.");await refresh(true);}
};
$("tailnet-cancel").onclick=()=>{clearTailnetPlan();tailnetMessage("Review cancelled. No changes applied.");};
$("tailnet-disable").onclick=async()=>{
  if(!confirm("Disable future automatic enrollment here? You must also revoke this CloudDev2 trust credential in Tailscale → Trust credentials. Existing private connections are not removed."))return;
  const result=await tailnetRequest({mode:"disable-federation",confirm:true});if(result){tailnetMessage("Disabled locally. Revoke the matching CloudDev2 trust credential in Tailscale.");await refresh(true);}
};
$("pair-retry").onclick=()=>mutate("pair",{id:crypto.randomUUID(),mode:"retry"});
$("pair-federated").onclick=()=>mutate("pair",{id:crypto.randomUUID(),mode:"federated"});
$("pair-form").onsubmit=e=>{e.preventDefault();const input=$("pair-key");const key=input.value;input.value="";mutate("pair",{id:crypto.randomUUID(),key});};
const settingsSections=["configuration-settings","feature-settings","cost-settings","provider-settings","connection-settings","infra-settings"];
let selectedSettingsSection="configuration-settings";
function selectSettingsSection(id){
  const section=id==="budget-settings"?"cost-settings":id;
  selectedSettingsSection=settingsSections.includes(section)||workspaceCategories[section]?section:"configuration-settings";
  const panel=workspaceCategories[selectedSettingsSection]?"configuration-settings":selectedSettingsSection;
  for(const name of settingsSections)$(name).hidden=name!==panel;
  showWorkspaceCategory(selectedSettingsSection);
  for(const button of document.querySelectorAll("[data-settings-tab]"))button.setAttribute("aria-pressed",String(button.dataset.settings===selectedSettingsSection));
}
function showPage(id){
  for(const page of document.querySelectorAll(".page"))page.hidden=page.id!==id;
  for(const tab of document.querySelectorAll("[data-page]"))tab.removeAttribute("aria-current");
  document.querySelector('[data-page="'+(id==="setup"?"overview":id)+'"]').setAttribute("aria-current","page");
  if(id==="settings")selectSettingsSection(selectedSettingsSection);
  window.scrollTo(0,0);
  if(id==="maintenance")maybeCheckCatalog();
}
function openSettings(id){selectSettingsSection(id);showPage("settings");}
for(const b of document.querySelectorAll("[data-page]"))b.onclick=()=>showPage(b.dataset.page);
for(const b of document.querySelectorAll("[data-settings]"))b.onclick=()=>openSettings(b.dataset.settings);
for(const b of document.querySelectorAll("[data-goto]"))b.onclick=()=>showPage(b.dataset.goto);
for(const b of document.querySelectorAll("[data-setup-return]"))b.onclick=()=>showPage("setup");
async function initialize(){
  if(initializing||redirecting)return;
  initializing=true;
  authScreen("Connecting…");
  try{
    const response=await fetch("/config.json",{cache:"no-store"});
    if(!response.ok)throw Error("Configuration unavailable");
    config=await response.json();
    if(!config?.authOrigin||!config?.clientId||!config?.installation)throw Error("Configuration unavailable");
  }catch(e){
    authScreen("Unable to connect","Check your connection and try again.",initialize);
    initializing=false;return;
  }
  try{
    await exchange();
    if(!token&&sessionStorage.getItem(refreshKey))await refreshToken();
    if(token)await refresh();
    else await signIn();
  }catch(e){
    // Failed/cancelled callbacks or unavailable refresh service require an
    // explicit retry rather than repeating automatic navigation.
    authScreen("Unable to sign in","Check your connection and try again.",token||sessionStorage.getItem(refreshKey)?initialize:signIn);
  }finally{initializing=false;}
}
await initialize();
if(!location.pathname.startsWith("/recovery")&&"serviceWorker" in navigator)navigator.serviceWorker.register("/sw.js").catch(()=>{});
let pollAt=Date.now();
setInterval(()=>{
  if(document.hidden||!token)return;
  const active=hasPendingOperation();
  const interval=active?5000:state?.power==="running"?30000:60000;
  if(Date.now()-pollAt>=interval){pollAt=Date.now();void refresh();}
},5000);
document.addEventListener("visibilitychange",()=>{if(!document.hidden)refresh();});
