// Simulated DOM (not browser or AWS acceptance).
const vm=require("node:vm"),fs=require("node:fs"),assert=require("node:assert/strict");
const source=fs.readFileSync(require("node:path").join(__dirname,"../controller/app.js"),"utf8");
class Node {
  constructor(tag,text=""){this.tagName=tag;this.textContent=text;this.children=[];this.value="";this.checked=false;this.disabled=false;}
  append(...nodes){this.children.push(...nodes);}
  setAttribute(name,value){this[name]=value;}
  removeAttribute(name){delete this[name];}
  focus(){this.focused=true;}
  scrollIntoView(){this.scrolled=true;}
  replaceChildren(...nodes){this.children=[...nodes];}
  querySelector(tag){return walk(this).find(n=>n.tagName===tag);}
  get elements(){return {namedItem:n=>walk(this).find(x=>x.name===n)};}
}
function walk(n){return [n,...n.children.flatMap(walk)];}
const elements=new Map();
const tabIds=["configuration-settings","runtime-settings","feature-settings","cost-settings","provider-settings","connection-settings","infra-settings"];
const settingsTabs=tabIds.map(id=>{const n=new Node("button");n.dataset={settings:id};return n;});
const $=id=>{if((id.startsWith("instance-price-")||id.startsWith("workspace-")||id.startsWith("preset-"))&&elements.has("config-form")){const embedded=walk(elements.get("config-form")).find(n=>n.id===id);if(embedded)return embedded;}if(!elements.has(id))elements.set(id,new Node("div"));return elements.get(id);};
const submitted=[],pages=[],requests=[];
const state={config_revision:0,power:"stopped",instance_id:"i-test",jobs:[],config:{
 region:"eu-west-2",bedrock_region:"eu-west-2",instance_type:"m7i-flex.large",root_gb:24,workspace_gb:40,
 max_session_hours:2,monthly_runtime_hours:60,monthly_budget_usd:25,ergo_monthly_budget_usd:8,
 enable_ergo:false,agent_concurrency:1,backup_interval_hours:0,backup_limit:7
},hub_version:"test",runtime_seconds:3600,tailnet_dns:"example.tail123.ts.net"};
const ctx=vm.createContext({state,config:{installation:"test",authOrigin:"https://auth.example"},$,element:(tag,text,klass)=>{const node=new Node(tag,text);node.className=klass;return node;},
 document:{createElement:tag=>new Node(tag),querySelectorAll:selector=>selector==="[data-setup-return]"?[$("back-to-setup")]:selector==="[data-settings-tab]"?settingsTabs:[]},notice:()=>{},busy:false,
 showPage:id=>pages.push(id),openSettings:id=>pages.push(id),mutate:(path,data)=>requests.push({path,data}),
 usageAt:0,location:{origin:"https://controller.example"},submitJob:(action,config)=>submitted.push({action,config})});
const start=source.indexOf("const features =");
const end=source.indexOf("function render(){",start);
assert.ok(start>=0&&end>start);
vm.runInContext(source.slice(source.indexOf("const actions="),source.indexOf("const features =")),ctx);
vm.runInContext(source.slice(start,end),ctx);
const navStart=source.indexOf("const settingsSections=");
const navEnd=source.indexOf("function showPage(id){",navStart);
vm.runInContext(source.slice(navStart,navEnd),ctx);
const form=$("config-form"),feature=$("feature-form"),find=n=>form.elements.namedItem(n),flag=n=>feature.elements.namedItem(n);
$("infra-form").append(new Node("button"));
vm.runInContext("renderConfig();renderSettingsDirectory()",ctx);
assert.equal(flag("vscode").checked,true);
assert.equal(flag("docker").checked,true);
assert.equal(Number(find("diagnostic_interval_minutes").value),5);
assert.equal(find("root_gb").disabled,true);
assert.equal(find("max_session_hours").disabled,true);
assert.equal(find("monthly_runtime_hours").disabled,true);
assert.equal(Number(find("workspace_gb").min),40);
assert.ok(!$("workspace-advanced").open,"advanced settings start collapsed");
assert.ok(!$("workspace-instance-options").open,"all-instance comparison starts collapsed");
const initialSize=find("instance_type").value;
const presets=walk(form).filter(n=>n.id?.startsWith("preset-"));
assert.equal(presets.length,4);
assert.equal($("preset-m7i-flex.large")["aria-pressed"],"true");
const beforePreset={storage:find("workspace_gb").value,session:find("max_session_hours").value,month:find("monthly_runtime_hours").value};
$("preset-t3a.large").onclick();
assert.equal(find("instance_type").value,"t3a.large");
assert.equal($("preset-t3a.large")["aria-pressed"],"true");
assert.equal($("preset-m7i-flex.large")["aria-pressed"],"false");
assert.deepEqual({storage:find("workspace_gb").value,session:find("max_session_hours").value,month:find("monthly_runtime_hours").value},beforePreset);
assert.equal(submitted.length,0,"machine choice does not request an operation");
state.storage_price_usd=0.0928;
rerenderPricesForStorage();
function rerenderPricesForStorage(){vm.runInContext("renderConfig()",ctx);}
assert.match($("workspace-storage-estimate").textContent,/64 GiB total.*\$5\.94\/month/);
find("workspace_gb").value=60;find("workspace_gb").oninput();
assert.match($("workspace-storage-estimate").textContent,/84 GiB total.*\$7\.80\/month/);
find("workspace_gb").value=40;find("workspace_gb").oninput();
delete state.storage_price_usd;

$("preset-m7i-flex.large").onclick();
assert.equal(find("instance_type").value,initialSize);

// Compare every supported instance before installation, with prices tied to the region.
const priceText=()=>walk($("instance-price-preview")).map(n=>n.textContent).join(" ");
const rerenderPrices=()=>vm.runInContext("renderConfig()",ctx);
assert.equal(find("instance_type").children.length,9);
assert.equal($("instance-price-comparison").children.length,9);
assert.match(priceText(),/\$0\.1107\/h/);
assert.match(priceText(),/2 vCPU · 8 GiB RAM/);
assert.match(priceText(),/\$6\.64/);
assert.match(priceText(),/London reference estimate/);
find("instance_type").value="t3a.medium";find("instance_type").onchange();
assert.match(priceText(),/\$0\.0425\/h/);
assert.match(priceText(),/\$2\.55/);
assert.match(priceText(),/62% less/);
assert.match(priceText(),/Burstable CPU/);
state.compute_catalog={region:"eu-west-2",checked_at:"2027-01-01T10:00:00Z",prices:{"t3a.medium":0.05,"m7i-flex.large":0.12}};
rerenderPrices();
assert.equal(find("instance_type").value,"t3a.medium","price polling preserves selection");
assert.match(priceText(),/\$0\.0500\/h/);
assert.match(priceText(),/AWS list price · 2027-01-01/);
find("hourly_compute_cents").value=7;find("hourly_compute_cents").oninput();
assert.match(priceText(),/\$0\.0700\/h/);
assert.match(priceText(),/Manual override/);
find("hourly_compute_cents").value=0;find("hourly_compute_cents").oninput();
state.config.region="eu-north-1";rerenderPrices();
assert.match(priceText(),/Price unavailable/);
assert.doesNotMatch(priceText(),/London reference estimate/);
state.config.region="eu-west-2";delete state.compute_catalog;
find("instance_type").value="m7i-flex.large";rerenderPrices();
console.log("Regional instance comparison, live pricing, manual override and pending prices passed");

assert.ok(walk($("settings-urls")).some(n=>n.textContent==="https://example.tail123.ts.net:8447/hub"));
assert.ok(walk($("settings-urls")).some(n=>n.textContent==="https://example.tail123.ts.net:8451/"));
assert.ok(walk($("cost-breakdown")).some(n=>n.textContent.includes("64 GiB")));
$("lean-features").onclick();
assert.equal(flag("vscode").checked,false);
assert.equal(flag("docker").checked,false);
assert.equal(flag("opencode").checked,true);
assert.equal(Number(flag("max_parallel_agents").value),1);
feature.onsubmit({preventDefault(){}});
assert.equal(submitted[0].action,"configure-features");
assert.equal(submitted[0].config.docker,false);
find("instance_type").value="t3a.medium";
find("workspace_gb").value=20;
form.onsubmit({preventDefault(){}});
assert.equal(submitted.length,1,"reject disk shrink before requesting approval");
assert.equal(find("workspace_gb").focused,true);
find("workspace_gb").value=40;
find("diagnostic_interval_minutes").value=2;
form.onsubmit({preventDefault(){}});
assert.equal(submitted.length,1,"reject inconsistent diagnostics");
assert.equal($("workspace-runtime-advanced").open,true,"reveal invalid advanced field");
assert.equal($("workspace-group-automatic-shutdown").hidden,false,"validation switches to the relevant category");
assert.equal($("workspace-group-machine").hidden,true);
assert.equal($("workspace-settings-title").textContent,"Runtime & backups");
assert.equal(settingsTabs[1]["aria-pressed"],"true");
find("diagnostic_interval_minutes").value="0";
form.onsubmit({preventDefault(){}});
assert.equal(submitted[1].action,"configure");
assert.equal(submitted[1].config.instance_type,"t3a.medium");
assert.equal(submitted[1].config.max_session_hours,2);
assert.equal(submitted[1].config.workspace_gb,40);
assert.equal(submitted[1].config.monthly_budget_usd,25);
assert.equal(submitted[1].config.diagnostic_interval_minutes,0);
// Unrelated budget and feature revisions must not destroy a draft.
find("workspace_gb").value=60;
state.config_revision++;
state.config.monthly_budget_usd=30;
rerenderPrices();
assert.equal(Number(find("workspace_gb").value),60);
state.config.monthly_budget_usd=25;
find("workspace_gb").value=40;
// A running machine or emergency stop cannot submit workspace changes.
state.power="running";rerenderPrices();
const reviewButton=()=>walk(form).find(n=>n.type==="submit");
assert.equal(reviewButton().disabled,true);
form.onsubmit({preventDefault(){}});
assert.equal(submitted.length,2);
state.power="stopped";state.stop_requested={};rerenderPrices();
assert.equal(reviewButton().disabled,true);
delete state.stop_requested;rerenderPrices();assert.equal(reviewButton().disabled,false);
// Verify the human-readable plan retains the original digest.
const configPlan={id:"configure-review",action:"configure",status:"awaiting-approval",step:"accepted",plan_digest:"machine-digest",plan:{current:{...state.config},proposed:{...state.config,instance_type:"t3a.large"}}};
ctx.configPlan=configPlan;
const plan=vm.runInContext("renderJob(configPlan,true)",ctx);
assert.ok(walk(plan).some(n=>n.textContent==="Instance type"));
assert.ok(walk(plan).some(n=>n.textContent==="m7i-flex.large → t3a.large"));
walk(plan).find(n=>n.textContent==="Approve plan").onclick();
assert.equal(requests.at(-1).data.digest,"machine-digest");
console.log("Guided workspace settings, immutable limits, validation and approval passed");
// Independent settings categories and setup budget link.
vm.runInContext('selectSettingsSection("cost-settings")',ctx);
assert.equal($("cost-settings").hidden,false);assert.equal($("configuration-settings").hidden,true);
vm.runInContext('selectSettingsSection("configuration-settings")',ctx);
assert.equal($("configuration-settings").hidden,false);assert.equal($("cost-settings").hidden,true);
assert.equal($("workspace-settings-title").textContent,"Machine & storage");
assert.equal($("workspace-group-machine").hidden,false);
assert.equal($("workspace-group-storage").hidden,false);
assert.equal($("workspace-group-automatic-shutdown").hidden,true);
assert.equal($("workspace-group-backups").hidden,true);
assert.equal($("workspace-advanced").hidden,false);
assert.equal($("workspace-runtime-advanced").hidden,true);
assert.equal(settingsTabs[0]["aria-pressed"],"true");
find("workspace_gb").value=60;
vm.runInContext('selectSettingsSection("runtime-settings")',ctx);
assert.equal($("configuration-settings").hidden,false);
assert.equal($("workspace-settings-title").textContent,"Runtime & backups");
assert.equal($("workspace-group-machine").hidden,true);
assert.equal($("workspace-group-storage").hidden,true);
assert.equal($("workspace-group-automatic-shutdown").hidden,false);
assert.equal($("workspace-group-backups").hidden,false);
assert.equal($("workspace-advanced").hidden,true);
assert.equal($("workspace-runtime-advanced").hidden,false);
assert.equal(settingsTabs[1]["aria-pressed"],"true");
rerenderPrices();
assert.equal($("workspace-group-backups").hidden,false,"polling preserves category");
assert.equal(Number(find("workspace_gb").value),60,"category switches preserve drafts");
vm.runInContext('selectSettingsSection("feature-settings")',ctx);
assert.equal($("feature-settings").hidden,false);
assert.equal($("configuration-settings").hidden,true);
vm.runInContext('selectSettingsSection("configuration-settings")',ctx);
assert.equal(Number(find("workspace_gb").value),60);
find("workspace_gb").value=40;
console.log("Focused settings navigation contract passed");

// The first-time install action lives exclusively in the setup page.
const html=fs.readFileSync(require("node:path").join(__dirname,"../controller/index.html"),"utf8");
assert.equal((html.match(/data-action="install"/g)||[]).length,1);
assert.ok(html.includes("<title>Dev Workshop</title>"));
assert.ok(html.includes("<div>Dev Workshop</div>"));
assert.ok(!html.includes('id="installation"'));
assert.ok(!html.includes("<h2>Setup operation</h2>"));
const setupMarkup=html.slice(html.indexOf('id="setup-review"'),html.indexOf('id="setup-followup"'));
const setupCategories=[...setupMarkup.matchAll(/<h3>([^<]+)<\/h3><button[^>]+data-settings="([^"]+)"/g)].map(([,label,id])=>[label,id]);
const settingsCategories=[...html.matchAll(/data-settings-tab data-settings="([^"]+)"[^>]*>([^<]+)<\/button>/g)].map(([,id,label])=>[label,id]);
assert.deepEqual(setupCategories,settingsCategories.slice(0,4),"setup and settings use identical categories, labels and destinations");
assert.ok(walk($("settings-infra")).some(n=>n.textContent==="Installation ID"));
const manifest=JSON.parse(fs.readFileSync(require("node:path").join(__dirname,"../controller/manifest.webmanifest"),"utf8"));
assert.equal(manifest.name,"Dev Workshop");
assert.equal(manifest.short_name,"Dev Workshop");
assert.equal(manifest.start_url,"/");
assert.ok(html.includes('name="apple-mobile-web-app-title" content="Dev Workshop"'));
assert.ok(html.includes("Cloud Dev Server: legacy reinstall health-check marker."));
assert.ok(html.slice(html.indexOf('id="setup"'),html.indexOf('id="workspace"')).includes('id="setup-install"'));
assert.ok(!html.slice(html.indexOf('id="server-control"'),html.indexOf('id="session-panel"')).includes('data-action="install"'));
function setup(){vm.runInContext('renderSetup(state.jobs.find(j=>!terminal.has(j.status)),state.power)',ctx);}
state.instance_id=null;state.power="absent";state.tailnet_dns=null;state.jobs=[];
state.config.instance_type="t3a.medium";state.features=submitted[0].config;
rerenderPrices();
assert.equal(find("max_session_hours").disabled,false);
assert.equal(find("root_gb").disabled,false);
assert.equal(Number(find("workspace_gb").min),40,"persistent EBS exists before compute");
find("max_session_hours").value=5;find("monthly_runtime_hours").value=3;
form.onsubmit({preventDefault(){}});
assert.equal(submitted.length,2,"reject session longer than monthly allowance");
find("max_session_hours").value=2;find("monthly_runtime_hours").value=60;
setup();
assert.equal($("server-control").hidden,true);
assert.equal($("setup-panel").hidden,false);
assert.equal($("setup-review").hidden,false);
assert.equal($("setup-operation").hidden,true);
assert.equal($("setup-blocked").hidden,true);
assert.equal($("setup-install").disabled,false);
assert.equal($("back-to-setup").hidden,false);
assert.ok(walk($("setup-config-summary")).some(n=>n.textContent.includes("t3a.medium")));
assert.ok(!$("setup-features-summary").textContent.includes("VS Code"));
assert.ok(walk($("setup-runtime-summary")).some(n=>n.textContent.includes("2h per session")));
assert.ok(!walk($("setup-cost-summary")).some(n=>n.textContent.includes("2h per session")));
assert.ok(walk($("setup-cost-summary")).some(n=>n.textContent==="Total budget alert"));
assert.ok(!walk($("setup-runtime-summary")).some(n=>n.textContent==="Total budget alert"));
$("setup-next").onclick();assert.equal(pages.at(-1),"setup");
state.recommended_setup={config:{...state.config,instance_type:"t3a.large",idle_minutes:30},features:{...state.features,max_parallel_agents:1,previews:false},ai_concurrency:1};
setup();
assert.equal($("setup-recommendation").hidden,false);
$("setup-recommended").onclick();
assert.equal(submitted.at(-1).action,"configure-recommended");
state.jobs=[{id:"profile-job",action:"configure-recommended",status:"awaiting-approval",step:"accepted",plan_digest:"profile-digest",plan:{current:{config:state.config,features:state.features,ai_concurrency:2},proposed:state.recommended_setup}}];
setup();
assert.equal($("setup-recommendation").hidden,true);
assert.ok(walk($("setup-job")).some(n=>n.textContent.includes("t3a.medium → t3a.large")));
const saveProfile=walk($("setup-job")).find(n=>n.tagName==="button"&&n.textContent==="Save recommended settings");
assert.ok(saveProfile);saveProfile.onclick();
assert.equal(requests.at(-1).data.digest,"profile-digest");
state.jobs=[];delete state.recommended_setup;setup();
assert.equal($("setup-recommendation").hidden,true);

const job={id:"job-1",action:"install",status:"awaiting-approval",step:"accepted",plan_digest:"digest",plan:{current:state.config,proposed:null}};
state.jobs=[job];setup();
assert.equal($("setup-review").hidden,true);
assert.equal($("setup-operation").hidden,false);
assert.equal($("setup-next").textContent,"View installation");
assert.equal($("setup-stop-now").hidden,true);
assert.equal($("setup-blocked").hidden,true);
assert.ok(walk($("setup-job")).some(n=>n.textContent==="Ready to review"));
let approve=walk($("setup-job")).find(n=>n.tagName==="button"&&n.textContent==="Install workspace");
assert.ok(approve);approve.onclick();
assert.equal(requests.at(-1).path,"approve");assert.equal(requests.at(-1).data.digest,"digest");
job.status="running";job.step="initializing-tools";state.instance_id="i-test";state.power="running";setup();
assert.equal($("setup-stop-now").hidden,false);
assert.equal($("server-control").hidden,true);
assert.equal($("setup-panel").hidden,false);
assert.ok(walk($("setup-job")).some(n=>n.textContent.includes("Setting up developer tools")));
job.status="failed";job.error="Bootstrap failed";setup();
assert.equal($("setup-error").hidden,false);
assert.equal($("setup-followup-next").textContent,"View maintenance and recovery");
assert.equal($("server-control").hidden,false);
job.status="succeeded";setup();
assert.equal($("setup-followup-next").textContent,"Configure Tailscale");
state.power="stopped";setup();$("setup-followup-next").onclick();
assert.equal(submitted.at(-1).action,"start");
state.power="running";state.tailnet_dns="example.tail123.ts.net";setup();
assert.equal($("setup-followup-next").textContent,"Configure AI provider");
state.ai={default:"bedrock/model"};setup();
assert.equal($("setup-panel").hidden,true);
assert.equal($("server-control").hidden,false);
// Rebuild must restore setup even if old pairing/default model data survives.
state.instance_id=null;state.power="absent";setup();
assert.equal($("setup-panel").hidden,false);assert.equal($("server-control").hidden,true);
assert.equal($("setup-review").hidden,false);
state.jobs=[{...job,status:"running",action:"configure",error:null}];setup();
assert.equal($("setup-install").disabled,true);
assert.equal($("setup-review").hidden,true);
assert.equal($("setup-operation").hidden,false);
assert.equal($("setup-blocked").hidden,true);
assert.ok(walk($("setup-job")).some(n=>n.textContent==="Workspace settings"));
state.jobs=[{...job,status:"awaiting-approval",action:"configure",error:null,plan:{current:state.config,proposed:{...state.config,instance_type:"t3a.large"}}}];setup();
assert.ok(walk($("setup-job")).some(n=>n.tagName==="button"&&n.textContent==="Save settings"));
state.jobs=[{id:"unrelated",action:"update-backend",status:"running",step:"publish",proposed:{component:"api",version:"2.0.9"}}];setup();
assert.equal($("setup-operation").hidden,true);
assert.equal($("setup-job").children.length,0);
assert.equal($("setup-review").hidden,false);
assert.equal($("setup-blocked").hidden,false);
assert.equal($("setup-install").disabled,true);
state.jobs=[];setup();
assert.equal($("setup-blocked").hidden,true);
assert.equal($("setup-install").disabled,false);
state.jobs=[{...job,status:"failed",action:"configure",error:"Configuration was not saved"}];setup();
assert.equal($("setup-error").hidden,false);
assert.equal($("setup-error-text").textContent,"Configuration was not saved");
state.jobs=[];state.stop_requested={};setup();assert.equal($("setup-install").disabled,true);
console.log("Workspace setup DOM contract passed (simulated DOM, no browser)");
// Pairing instructions remain readable before EC2 creation and during operations.
const guideMarkup=html.slice(html.indexOf('id="tailscale-guide"'),html.indexOf('id="pair-form"'));
for(const value of ["clouddev2-server","tag:clouddev2-server","tcp:22","tcp:8445-8451","dev"]){
  assert.ok(guideMarkup.includes('data-copy="'+value+'"'),"copyable value: "+value);
}
for(const value of ["Create tag","General access rules","Tailscale SSH","HTTPS Certificates","Generate auth key","1 day","Ephemeral","Pre-approved","tskey-auth-"]){
  assert.ok(guideMarkup.includes(value),"setup instruction: "+value);
}
assert.ok(guideMarkup.includes("does <strong>not</strong> include <code>tag:</code>"));
assert.ok(guideMarkup.includes('https://login.tailscale.com/admin/settings/keys'));
assert.ok(html.includes('Tailscale auth key (not the tag)'));
assert.ok(!guideMarkup.includes("data-copy=\"tskey-auth-"),"never copy a fake/example secret");
state.jobs=[];delete state.stop_requested;state.instance_id=null;state.tailnet_dns=null;state.power="absent";setup();
$("setup-tailscale-help").onclick();
assert.equal(pages.at(-1),"workspace");
assert.equal($("tailscale-guide").open,true);assert.equal($("tailscale-guide").scrolled,true);
const guideRender=()=>vm.runInContext('renderTailscaleGuide(state.jobs[0],state.power)',ctx);
guideRender();assert.equal($("pair-form").hidden,true);assert.equal($("pair-availability").hidden,false);
assert.equal($("tailscale-back-to-setup").hidden,false);
$("tailscale-back-to-setup").onclick();assert.equal(pages.at(-1),"setup");
$("tailscale-guide").open=false;guideRender();assert.equal($("tailscale-guide").open,false,"polling respects the user's collapsed guide");
state.instance_id="i-test";state.power="running";setup();guideRender();
assert.equal($("pair-form").hidden,false);assert.equal($("pair-availability").hidden,true);
$("setup-followup-next").onclick();assert.equal(pages.at(-1),"workspace");assert.equal($("tailscale-guide").open,true);
state.jobs=[{action:"pair-tailscale",status:"running"}];guideRender();assert.equal($("pair-form").hidden,true);
state.jobs=[];state.tailnet_dns="example.tail123.ts.net";guideRender();
assert.equal($("tailscale-guide").open,false);assert.equal($("pair-form").hidden,true);assert.equal($("pair-availability").hidden,true);
console.log("Tailscale setup guide, exact copy values and enrollment availability passed");


// Budget controls are independent of server power.
const budgetForm=$("budget-form");
for(const name of ["budget_scope","monthly_budget_usd","ergo_monthly_budget_usd"]){const n=new Node("input");n.name=name;budgetForm.append(n);}
budgetForm.append(new Node("button"));
state.instance_id="i-test";state.power="running";state.jobs=[];delete state.stop_requested;
delete state.config.budget_scope;
vm.runInContext("renderBudget()",ctx);
assert.equal(budgetForm.elements.namedItem("budget_scope").value,"workspace");
assert.equal(budgetForm.querySelector("button").disabled,false);
assert.equal($("budget-label").textContent,"Workspace budget alert");
vm.runInContext('lastUsage={costs:{total:{actual:"999"}}};renderBudget()',ctx);
assert.ok($("actual-spend").textContent.includes("stack update"));
assert.ok(!$("actual-spend").textContent.includes("999"));
budgetForm.elements.namedItem("budget_scope").value="account";
budgetForm.elements.namedItem("budget_scope").onchange();
assert.ok($("budget-scope-help").textContent.includes("Explicit opt-in"));
budgetForm.onsubmit({preventDefault(){}});
assert.equal(submitted.at(-1).action,"configure-budget");
assert.equal(submitted.at(-1).config.budget_scope,"account");
budgetForm.elements.namedItem("budget_scope").value="off";
budgetForm.elements.namedItem("budget_scope").onchange();
assert.equal(budgetForm.elements.namedItem("monthly_budget_usd").disabled,true);
budgetForm.onsubmit({preventDefault(){}});
assert.equal(submitted.at(-1).config.budget_scope,"off");
state.config.budget_scope="off";state.budget_sync={settings:{budget_scope:"off",monthly_budget_usd:25,ergo_monthly_budget_usd:8},status:"ready"};
vm.runInContext("renderBudget()",ctx);
assert.equal($("budget").textContent,"Off");
assert.equal($("actual-spend").textContent,"Managed alerts removed.");
console.log("Budget settings DOM contract passed (simulated DOM, no browser)");

require("./auth-contract.cjs");

// One row per component; an installed component remains visible, but
// an already-installed release never has a second update button.
const controllerDigest="a".repeat(64),apiDigest="b".repeat(64),runnerDigest="c".repeat(64);
state.controller_release=controllerDigest;state.jobs=[];delete state.stop_requested;
ctx.catalogFixture=[
 {component:"controller",version:"2.0.4",digest:controllerDigest,summary:"Controller"},
 {component:"api",version:"2.0.4",digest:apiDigest,summary:"API"},
 {component:"runner",version:"2.0.4",digest:runnerDigest,summary:"Runner"}
];
const updateRows=()=>$("release-catalog").children;
const updateRow=name=>updateRows().find(x=>x.id==="update-"+name);
const buttons=node=>walk(node).filter(n=>n.tagName==="button");
const label=(node,text)=>walk(node).some(n=>n.textContent===text);
const refreshUpdates=()=>vm.runInContext("renderReleaseCatalog()",ctx);
vm.runInContext("catalogEntries=catalogFixture;renderReleaseCatalog()",ctx);
assert.equal($("controller-version").textContent,"Controller: 2.0.4");
assert.equal(updateRows().length,3);
assert.ok(label(updateRow("controller"),"Installed"));
assert.equal(buttons(updateRow("controller")).length,0);
assert.ok(label(updateRow("api"),"Available 2.0.4"));
assert.ok(label(updateRow("runner"),"Available 2.0.4"));
assert.equal(buttons(updateRow("api"))[0].textContent,"Review update");

state.backend_versions={api:"2"};
state.jobs=[{action:"update-backend",status:"succeeded",step:"Backend version activated",target_version:"2",proposed:{component:"api",version:"2.0.4",digest:apiDigest}}];
refreshUpdates();
assert.equal(buttons(updateRow("api")).length,0);
assert.ok(label(updateRow("api"),"Installed"));
// A CloudFormation update may move a live alias without updating the old
// job history; the actually executing version must win.
state.release_runtime={api:{lambda_version:"3",version:"2.0.3"},runner:{lambda_version:"5",version:"2.0.4"}};
refreshUpdates();
assert.ok(label(updateRow("api"),"Available 2.0.4"));
assert.equal(buttons(updateRow("runner")).length,0);
state.release_runtime.api.version="2.0.4";
refreshUpdates();
assert.equal(buttons($("release-catalog")).length,0);
assert.equal($("catalog-status").textContent,"All listed releases are installed.");
// Old runner rollback doesn't report runtime build; last successful alias
// change must supersede the stale observation.
state.backend_versions.runner="4";
state.release_runtime.runner.observed_at="2027-01-01T10:00:00Z";
state.jobs.unshift({action:"rollback-backend",status:"succeeded",step:"Backend version activated",target_version:"4",completed:"2027-01-01T10:01:00Z",proposed:{component:"runner",version:"4"}});
refreshUpdates();
assert.ok(label(updateRow("runner"),"Available 2.0.4"));

// Selected component expands in place; no duplicate release card or raw
// hashes in the normal reading order. Approval still carries the exact digest.
state.release_runtime.runner={lambda_version:"4",version:"2.0.3"};
const proposed={component:"runner",version:"2.0.4",digest:runnerDigest};
const review={id:"review-runner",action:"update-backend",status:"awaiting-approval",step:"accepted",proposed,plan:{proposed,current:{}},plan_digest:"approved-plan"};
// Reproduce the real submission sequence: the server returns the reviewed
// plan while the request is still busy; the same plan remains active after
// the request finishes. The user must not have to re-check the catalogue.
ctx.busy=true;
state.jobs.unshift(review);
refreshUpdates();
assert.ok(buttons(updateRow("runner")).every(b=>b.disabled),"approval and cancel are locked while submitting");
ctx.busy=false;
refreshUpdates();
assert.ok(buttons(updateRow("runner")).every(b=>!b.disabled),"approval and cancel unlock when submission finishes, without refreshing the catalogue");
assert.equal(updateRows().length,3);
assert.ok(label(updateRow("runner"),"Ready to install"));
assert.ok(label(updateRow("runner"),"2.0.3 → 2.0.4"));
assert.deepEqual(buttons(updateRow("runner")).map(b=>b.textContent),["Install update","Cancel"]);
assert.equal(buttons($("release-catalog")).filter(b=>b.textContent==="Review update").length,0);
const technical=walk(updateRow("runner")).find(n=>n.tagName==="details");
assert.ok(technical);
assert.ok(walk(technical).some(n=>n.textContent.includes(runnerDigest)));
const visibleNodes=node=>node.tagName==="details"?[node,...node.children.filter(n=>n.tagName==="summary")]:[node,...node.children.flatMap(visibleNodes)];
assert.ok(!visibleNodes(updateRow("runner")).some(n=>n.textContent.includes(runnerDigest)||n.textContent.includes("awaiting-approval")));
buttons(updateRow("runner"))[0].onclick();
assert.equal(requests.at(-1).path,"approve");
assert.equal(requests.at(-1).data.digest,"approved-plan");
buttons(updateRow("runner"))[1].onclick();
assert.equal(requests.at(-1).path,"cancel");
const sameRow=updateRow("runner");refreshUpdates();assert.equal(updateRow("runner"),sameRow,"unchanged polling preserves expanded details");
review.status="running";review.step="health-check";refreshUpdates();
assert.ok(label(updateRow("runner"),"Installing…"));
assert.ok(!visibleNodes(updateRow("runner")).some(n=>n.textContent.includes("health-check")),"technical stages are not primary status labels");
assert.ok(walk(updateRow("runner")).some(n=>n.textContent.includes("health-check")),"technical stage remains available in details");
assert.deepEqual(buttons(updateRow("runner")).map(b=>b.textContent),["Cancel"]);
ctx.busy=true;refreshUpdates();assert.equal(buttons(updateRow("runner"))[0].disabled,true);
ctx.busy=false;refreshUpdates();assert.equal(buttons(updateRow("runner"))[0].disabled,false,"running job cancellation unlocks without catalogue refresh");
review.status="failed";review.error="Candidate health check failed";refreshUpdates();
assert.ok(label(updateRow("runner"),"Update failed"));
assert.ok(label(updateRow("runner"),"Candidate health check failed"));
assert.ok(buttons(updateRow("runner")).some(b=>b.textContent==="Retry update"));
review.status="succeeded";review.target_version="6";state.backend_versions.runner="6";state.release_runtime.runner={lambda_version:"6",version:"2.0.4"};refreshUpdates();
assert.equal(buttons(updateRow("runner")).length,0);
assert.ok(label(updateRow("runner"),"Installed"));
assert.ok(html.indexOf('id="release-catalog"')<html.indexOf("Backups &amp; rebuild"));
assert.ok(!html.includes('id="update-operation"'));
// All software installation phases have the same user-facing status.
for(const step of ["prepare","publish","health-check","switch-alias","updating-tool","unknown"]){
  ctx.statusJob={action:"update-backend",status:"running",step};
  assert.equal(vm.runInContext("updateStatus(statusJob)",ctx),"Installing…");
}
for(const [status,expected] of [["queued","Waiting to start"],["succeeded","Installed"],["failed","Update failed"],["cancelled","Cancelled"]]){
  ctx.statusJob={action:"update-backend",status};
  assert.equal(vm.runInContext("updateStatus(statusJob)",ctx),expected);
}
ctx.statusJob={action:"rollback-backend",status:"running"};
assert.equal(vm.runInContext("updateStatus(statusJob)",ctx),"Restoring previous version…");
ctx.statusJob={action:"configure-infrastructure",status:"running"};
assert.equal(vm.runInContext("updateStatus(statusJob)",ctx),"Applying changes…");
console.log("Compact update list, inline approval, progress and rollback contract passed");

// The queue-capable controller allows additions while the first update runs.
state.update_queue_supported=true;
state.jobs=[];
state.update_queue=[];
state.controller_release="builtin";
state.release_runtime={api:{lambda_version:"5",version:"2.0.3"},runner:{lambda_version:"6",version:"2.0.3"}};
state.backend_versions={api:"5",runner:"6"};
ctx.crypto={randomUUID:()=>"batch-test-12345678"};
let confirmations=[];ctx.confirm=message=>{confirmations.push(message);return true;};
refreshUpdates();
assert.equal($("update-all").hidden,false);
assert.equal($("update-all").disabled,false);
$("update-all").onclick();
assert.equal(requests.at(-1).path,"catalog-release");
assert.deepEqual(Array.from(requests.at(-1).data.digests),[controllerDigest,apiDigest,runnerDigest]);
assert.equal(requests.at(-1).data.confirm,true);
assert.match(confirmations.at(-1),/Management API 2.0.4/);
const runningApi={id:"api-live-update",action:"update-backend",status:"running",step:"publish",proposed:{component:"api",version:"2.0.4",digest:apiDigest}};
state.jobs=[runningApi];refreshUpdates();
assert.ok(label(updateRow("api"),"Installing…"));
const runnerQueue=buttons(updateRow("runner")).find(x=>x.textContent==="Install update");
assert.ok(runnerQueue&&!runnerQueue.disabled,"another component remains queueable while API is running");
runnerQueue.onclick();
assert.deepEqual(Array.from(requests.at(-1).data.digests),[runnerDigest]);
const waitingRunner={id:"runner-waiting",action:"update-backend",status:"queued",step:"waiting-for-turn",proposed:{component:"runner",version:"2.0.4",digest:runnerDigest}};
state.update_queue=[waitingRunner];refreshUpdates();
assert.ok(label(updateRow("runner"),"Waiting to start"));
assert.ok(label(updateRow("runner"),"Starts automatically."));
assert.ok(!buttons(updateRow("runner")).some(x=>x.textContent==="Install update"));
assert.ok(!buttons(updateRow("controller")).find(x=>x.textContent==="Install update").disabled);
$("update-all").onclick();
assert.deepEqual(Array.from(requests.at(-1).data.digests),[controllerDigest],"Update all only includes not-installed/not-pending components");
buttons(updateRow("runner")).find(x=>x.textContent==="Cancel update").onclick();
assert.equal(requests.at(-1).path,"cancel");
assert.equal(requests.at(-1).data.id,waitingRunner.id);
state.jobs=[];state.update_queue=[waitingRunner];refreshUpdates();
assert.ok(label(updateRow("runner"),"Waiting to start"));
assert.ok(vm.runInContext("hasPendingOperation()",ctx));
state.update_queue=[];state.jobs=[{id:"backup-job",action:"backup",status:"running",step:"snapshot-pending"}];refreshUpdates();
assert.equal($("update-all").disabled,true);
assert.ok(buttons(updateRow("api")).find(x=>x.textContent==="Install update").disabled);
state.jobs=[];state.update_queue_supported=false;refreshUpdates();
assert.equal($("update-all").hidden,true);
assert.ok(buttons(updateRow("api")).some(x=>x.textContent==="Review update"),"legacy installations retain the review operation");
console.log("Bulk and individual queueing, pending components, cancellation and legacy fallback passed");

// Studio shortcuts do not bypass the existing feature and DNS checks.
const studio=(power,live=null)=>{
  ctx.studioPower=power;ctx.studioLive=live;
  vm.runInContext("renderOverviewStudio(studioPower,studioLive)",ctx);
};
state.instance_id="i-test";state.tailnet_dns="example.tail123.ts.net";
state.features={opencode:true,vscode:false,files:true,hub:true};
state.hub_version="test";
studio("running");
assert.equal($("workshop-hero")["data-state"],"running");
assert.equal($("workshop-message").textContent,"Your workshop is open.");
assert.equal($("overview-tools").hidden,false);
const shortcutRows=()=>$("overview-tool-list").children;
const shortcutNames=()=>shortcutRows().map(node=>walk(node).find(n=>n.tagName==="strong").textContent);
assert.deepEqual(shortcutNames(),["OpenCode","Files","Development Hub","SSH details"]);
assert.equal(shortcutRows()[0].href,"https://example.tail123.ts.net:8446/");
assert.equal(shortcutRows()[0].rel,"noreferrer");
shortcutRows().at(-1).onclick();
assert.equal(pages.at(-1),"workspace");
const firstShortcut=shortcutRows()[0];
studio("running");
assert.equal(shortcutRows()[0],firstShortcut,"polling preserves shortcut focus");
studio("running",{action:"update-controller",status:"running"});
assert.equal($("workshop-hero")["data-state"],"updating");
studio("stopped");
assert.equal($("workshop-hero")["data-state"],"stopped");
assert.equal(shortcutRows().length,0,"stopped servers do not advertise available tools");
studio("offline");
assert.equal($("workshop-hero")["data-state"],"offline");
assert.match($("overview-tools-hint").textContent,/unavailable/);
state.hub_version=null;studio("running");
assert.deepEqual(shortcutNames(),["OpenCode","Files","SSH details"]);
state.tailnet_dns="https://unexpected.example";studio("running");
assert.equal($("overview-tools").hidden,true);
assert.equal(shortcutRows().length,0,"untrusted DNS cannot create a shortcut");
state.instance_id=null;studio("absent");
assert.equal($("workshop-hero")["data-state"],"absent");
assert.equal($("overview-tools").hidden,true);
console.log("Studio server state, feature-aware private shortcuts and offline status contract passed");

require("./update-contract.cjs");
