// Simulated DOM (not browser or AWS acceptance).
const vm=require("node:vm"),fs=require("node:fs"),assert=require("node:assert/strict");
const source=fs.readFileSync(require("node:path").join(__dirname,"../controller/app.js"),"utf8");
class Node {
  constructor(tag,text=""){this.tagName=tag;this.textContent=text;this.children=[];this.value="";this.checked=false;this.disabled=false;}
  append(...nodes){this.children.push(...nodes);}
  replaceChildren(...nodes){this.children=[...nodes];}
  querySelector(tag){return walk(this).find(n=>n.tagName===tag);}
  get elements(){return {namedItem:n=>walk(this).find(x=>x.name===n)};}
}
function walk(n){return [n,...n.children.flatMap(walk)];}
const elements=new Map();
const $=id=>{if(!elements.has(id))elements.set(id,new Node("div"));return elements.get(id);};
const submitted=[],pages=[],requests=[];
const state={config_revision:0,power:"stopped",instance_id:"i-test",jobs:[],config:{
 region:"eu-west-2",bedrock_region:"eu-west-2",instance_type:"m7i-flex.large",root_gb:24,workspace_gb:40,
 max_session_hours:2,monthly_runtime_hours:60,monthly_budget_usd:25,ergo_monthly_budget_usd:8,
 enable_ergo:false,agent_concurrency:1,backup_interval_hours:0,backup_limit:7
},hub_version:"test",runtime_seconds:3600,tailnet_dns:"example.tail123.ts.net"};
const ctx=vm.createContext({state,config:{installation:"test",authOrigin:"https://auth.example"},$,element:(tag,text)=>new Node(tag,text),
 document:{createElement:tag=>new Node(tag),querySelectorAll:selector=>selector==="[data-setup-return]"?[$("back-to-setup")]:[]},notice:()=>{},busy:false,
 showPage:id=>pages.push(id),openSettings:id=>pages.push(id),mutate:(path,data)=>requests.push({path,data}),
 usageAt:0,location:{origin:"https://controller.example"},submitJob:(action,config)=>submitted.push({action,config})});
const start=source.indexOf("const features =");
const end=source.indexOf("function render(){",start);
assert.ok(start>=0&&end>start);
vm.runInContext(source.slice(source.indexOf("const actions="),source.indexOf("const features =")),ctx);
vm.runInContext(source.slice(start,end),ctx);
const form=$("config-form"),feature=$("feature-form"),find=n=>form.elements.namedItem(n),flag=n=>feature.elements.namedItem(n);
$("infra-form").append(new Node("button"));
vm.runInContext("renderConfig();renderSettingsDirectory()",ctx);
assert.equal(flag("vscode").checked,true);
assert.equal(flag("docker").checked,true);
assert.equal(Number(find("diagnostic_interval_minutes").value),5);
assert.equal(find("root_gb").disabled,true);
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
find("diagnostic_interval_minutes").value="0";
form.onsubmit({preventDefault(){}});
assert.equal(submitted[1].action,"configure");
assert.equal(submitted[1].config.instance_type,"t3a.medium");
assert.equal(submitted[1].config.max_session_hours,2);
assert.equal(submitted[1].config.workspace_gb,40);
assert.equal(submitted[1].config.monthly_budget_usd,25);
assert.equal(submitted[1].config.diagnostic_interval_minutes,0);
console.log("Settings DOM contract passed (simulated DOM, no browser)");

// The first-time install action lives exclusively in the setup page.
const html=fs.readFileSync(require("node:path").join(__dirname,"../controller/index.html"),"utf8");
assert.equal((html.match(/data-action="install"/g)||[]).length,1);
assert.ok(html.slice(html.indexOf('id="setup"'),html.indexOf('id="workspace"')).includes('id="setup-install"'));
assert.ok(!html.slice(html.indexOf('id="server-control"'),html.indexOf('id="session-panel"')).includes('data-action="install"'));
function setup(){vm.runInContext('renderSetup(state.jobs.find(j=>!terminal.has(j.status)),state.power)',ctx);}
state.instance_id=null;state.power="absent";state.tailnet_dns=null;state.jobs=[];
state.config.instance_type="t3a.medium";state.features=submitted[0].config;
setup();
assert.equal($("server-control").hidden,true);
assert.equal($("setup-panel").hidden,false);
assert.equal($("setup-review").hidden,false);
assert.equal($("setup-install").disabled,false);
assert.equal($("back-to-setup").hidden,false);
assert.ok(walk($("setup-config-summary")).some(n=>n.textContent.includes("t3a.medium")));
assert.ok(!$("setup-features-summary").textContent.includes("VS Code"));
$("setup-next").onclick();assert.equal(pages.at(-1),"setup");
const job={id:"job-1",action:"install",status:"awaiting-approval",step:"accepted",plan_digest:"digest",plan:{current:state.config,proposed:null}};
state.jobs=[job];setup();
assert.equal($("setup-review").hidden,true);
assert.equal($("setup-operation").hidden,false);
assert.equal($("setup-next").textContent,"View installation");
assert.equal($("setup-stop-now").hidden,true);
let approve=walk($("setup-job")).find(n=>n.textContent==="Approve plan");
assert.ok(approve);approve.onclick();
assert.equal(requests.at(-1).path,"approve");assert.equal(requests.at(-1).data.digest,"digest");
job.status="running";job.step="initializing-tools";state.instance_id="i-test";state.power="running";setup();
assert.equal($("setup-stop-now").hidden,false);
assert.equal($("server-control").hidden,true);
assert.equal($("setup-panel").hidden,false);
assert.ok(walk($("setup-job")).some(n=>n.textContent.includes("initializing-tools")));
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
state.jobs=[{...job,status:"running",action:"configure"}];setup();
assert.equal($("setup-install").disabled,true);
state.jobs=[{...job,status:"failed",action:"configure",error:"Configuration was not saved"}];setup();
assert.equal($("setup-error").hidden,false);
assert.equal($("setup-error-text").textContent,"Configuration was not saved");
state.jobs=[];state.stop_requested={};setup();assert.equal($("setup-install").disabled,true);
console.log("Workspace setup DOM contract passed (simulated DOM, no browser)");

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

// The 2.0.4 controller's actual digest must remove its card, not hide API
// and runner merely because their release labels have the same version.
const controllerDigest="a".repeat(64),apiDigest="b".repeat(64),runnerDigest="c".repeat(64);
state.controller_release=controllerDigest;state.jobs=[];delete state.stop_requested;
ctx.catalogFixture=[
 {component:"controller",version:"2.0.4",digest:controllerDigest,summary:"Controller"},
 {component:"api",version:"2.0.4",digest:apiDigest,summary:"API"},
 {component:"runner",version:"2.0.4",digest:runnerDigest,summary:"Runner"}
];
vm.runInContext("catalogEntries=catalogFixture;renderReleaseCatalog()",ctx);
assert.equal($("controller-version").textContent,"Controller: 2.0.4");
assert.equal($("release-catalog").children.length,2);
assert.ok(walk($("release-catalog")).some(n=>n.textContent==="Management API · 2.0.4"));
assert.ok(walk($("release-catalog")).some(n=>n.textContent==="Lifecycle worker · 2.0.4"));
state.backend_versions={api:"2"};
state.jobs=[{action:"update-backend",status:"succeeded",step:"Backend version activated",target_version:"2",proposed:{component:"api",version:"2.0.4",digest:apiDigest}}];
vm.runInContext("renderReleaseCatalog()",ctx);
assert.equal($("release-catalog").children.length,1);
// A CloudFormation update may move a live alias without updating the old
// job history; the actually executing version must win.
state.release_runtime={api:{lambda_version:"3",version:"2.0.3"},runner:{lambda_version:"5",version:"2.0.4"}};
vm.runInContext("renderReleaseCatalog()",ctx);
assert.equal($("release-catalog").children.length,1);
assert.ok(walk($("release-catalog")).some(n=>n.textContent==="Management API · 2.0.4"));
state.release_runtime.api.version="2.0.4";
vm.runInContext("renderReleaseCatalog()",ctx);
assert.equal($("release-catalog").children.length,0);
assert.equal($("catalog-status").textContent,"All listed releases are installed.");
// Old runner rollback doesn't report runtime build; last successful alias
// change must supersede the stale observation.
state.backend_versions.runner="4";
state.release_runtime.runner.observed_at="2027-01-01T10:00:00Z";
state.jobs.unshift({action:"rollback-backend",status:"succeeded",step:"Backend version activated",target_version:"4",completed:"2027-01-01T10:01:00Z",proposed:{component:"runner",version:"4"}});
vm.runInContext("renderReleaseCatalog()",ctx);
assert.ok(walk($("release-catalog")).some(n=>n.textContent==="Lifecycle worker · 2.0.4"));
console.log("Installed release and rollback catalogue contract passed");

require("./update-contract.cjs");
