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
const submitted=[];
const state={config_revision:0,power:"stopped",instance_id:"i-test",jobs:[],config:{
 region:"eu-west-2",bedrock_region:"eu-west-2",instance_type:"m7i-flex.large",root_gb:24,workspace_gb:40,
 max_session_hours:2,monthly_runtime_hours:60,monthly_budget_usd:25,ergo_monthly_budget_usd:8,
 enable_ergo:false,agent_concurrency:1,backup_interval_hours:0,backup_limit:7
},hub_version:"test",runtime_seconds:3600,tailnet_dns:"example.tail123.ts.net"};
const ctx=vm.createContext({state,config:{installation:"test",authOrigin:"https://auth.example"},$,element:(tag,text)=>new Node(tag,text),
 document:{createElement:tag=>new Node(tag)},notice:()=>{},terminal:new Set(["succeeded","failed","cancelled"]),busy:false,
 location:{origin:"https://controller.example"},submitJob:(action,config)=>submitted.push({action,config})});
const start=source.indexOf("const features =");
const end=source.indexOf("function render(){",start);
assert.ok(start>=0&&end>start);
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
