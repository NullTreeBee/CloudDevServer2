// Exercise settings rendering and submit payload without Chromium/AWS.
// The full Playwright test covers the actual browser and is still required.
const vm=require("node:vm"), fs=require("node:fs"), assert=require("node:assert/strict");
const source=fs.readFileSync(require("node:path").join(__dirname,"../controller/app.js"),"utf8");
class Node {
  constructor(tag,text=""){this.tagName=tag;this.textContent=text;this.children=[];this.value="";this.checked=false;this.disabled=false;}
  append(...nodes){this.children.push(...nodes);}
  replaceChildren(...nodes){this.children=[...nodes];}
  get elements(){return {namedItem:n=>walk(this).find(x=>x.name===n)};}
}
function walk(n){return [n,...n.children.flatMap(walk)];}
const elements=new Map();
const $=id=>{if(!elements.has(id))elements.set(id,new Node("div"));return elements.get(id);};
const submitted=[];
const state={config_revision:0,power:"stopped",instance_id:"i-test",config:{
  region:"eu-west-2",bedrock_region:"eu-west-2",instance_type:"m7i-flex.large",root_gb:24,workspace_gb:40,
  max_session_hours:2,monthly_runtime_hours:60,monthly_budget_usd:25,ergo_monthly_budget_usd:8,
  enable_ergo:false,agent_concurrency:1,backup_interval_hours:0,backup_limit:7
},hub_version:"test",runtime_seconds:3600,tailnet_dns:"example.tail123.ts.net"};
const ctx=vm.createContext({state,config:{installation:"test"},$,element:(tag,text)=>new Node(tag,text),
  document:{createElement:tag=>new Node(tag),querySelector:()=>({click(){}})},notice:()=>{},
  location:{origin:"https://controller.example"},submitJob:(action,config)=>submitted.push({action,config})});
const start=source.indexOf("const settingsDefaults=");
const end=source.indexOf("function render(){",start);
assert.ok(start>=0&&end>start);
vm.runInContext(source.slice(start,end),ctx);
vm.runInContext("renderConfig();renderSettingsSummary()",ctx);
const form=$("config-form"),find=name=>form.elements.namedItem(name);
assert.equal(find("enable_vscode").checked,true);
assert.equal(find("enable_development_hub").checked,true);
assert.equal(find("diagnostic_interval_minutes").value,5);
assert.equal(find("root_gb").disabled,true);
assert.ok(walk($("settings-links")).some(n=>n.href==="https://example.tail123.ts.net:8447/hub"));
assert.ok(walk($("settings-links")).some(n=>n.href==="https://example.tail123.ts.net:8451"));
assert.ok(walk($("cost-breakdown")).some(n=>n.textContent.includes("64 GiB")));
walk(form).find(n=>n.textContent==="Use lightweight preset").onclick();
assert.equal(find("enable_vscode").checked,false);
assert.equal(find("enable_development_hub").checked,false);
assert.equal(find("diagnostic_interval_minutes").value,0);
find("instance_type").value="t3a.medium";
form.onsubmit({preventDefault(){}});
const next=submitted[0].config;
assert.equal(submitted[0].action,"configure");
assert.equal(next.instance_type,"t3a.medium");
assert.equal(next.enable_vscode,false);
assert.equal(next.enable_development_hub,false);
assert.equal(next.max_session_hours,2);
assert.equal(next.workspace_gb,40);
assert.equal(next.monthly_budget_usd,25);
assert.equal(next.diagnostic_interval_minutes,0);
console.log("Settings DOM contract passed (simulated DOM, no browser)");
