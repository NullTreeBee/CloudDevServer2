// Local UI smoke test with explicitly simulated AWS responses. No cloud calls.
const {chromium}=require("playwright");
const http=require("node:http"),fs=require("node:fs"),path=require("node:path");
const assert=require("node:assert/strict");
const root=path.join(__dirname,"..","controller");
const config={region:"eu-west-2",bedrock_region:"eu-west-2",instance_type:"m7i-flex.large",root_gb:24,workspace_gb:40,max_session_hours:2,monthly_runtime_hours:60,monthly_budget_usd:25,ergo_monthly_budget_usd:8,enable_ergo:false,agent_concurrency:1,backup_interval_hours:0,backup_limit:7};
let state={revision:1,config_revision:0,config,power:"stopped",instance_id:"i-test",runtime_seconds:3600,snapshots:["snap-example"],jobs:[],tailnet_dns:"example.tail123.ts.net"};
const calls=[];
const server=http.createServer(async(req,res)=>{
 const url=new URL(req.url,"http://localhost");
 const send=(body,status=200,type="application/json")=>{res.writeHead(status,{"content-type":type});res.end(type==="application/json"?JSON.stringify(body):body)};
 if(url.pathname==="/config.json")return send({clientId:"test",authOrigin:"https://example.invalid",installation:"test-preview"});
 if(url.pathname==="/api/status")return send(state);
 if(url.pathname==="/api/usage")return send({costs:{total:{actual:"1.23"}},model:{InputTokenCount:1234,OutputTokenCount:234}});
 if(url.pathname==="/api/jobs"){let body="";for await(const chunk of req)body+=chunk;const data=JSON.parse(body);calls.push(data);state.jobs=[{id:data.id,action:data.action,status:"awaiting-approval",step:"accepted",plan_digest:"test-digest",plan:{current:config,proposed:data.config}}];return send({accepted:true},202);}
 if(url.pathname==="/api/approve"){let body="";for await(const chunk of req)body+=chunk;calls.push(JSON.parse(body));state.jobs[0].status="queued";return send({accepted:true},202);}
 const name=url.pathname==="/"? "index.html":url.pathname.slice(1);
 if(!["index.html","app.js","style.css","manifest.webmanifest","sw.js"].includes(name))return send("not found",404,"text/plain");
 return send(fs.readFileSync(path.join(root,name)),200,name.endsWith(".js")?"text/javascript":name.endsWith(".css")?"text/css":name.endsWith(".html")?"text/html":"application/manifest+json");
});
(async()=>{
 await new Promise(resolve=>server.listen(0,"127.0.0.1",resolve));
 const browser=await chromium.launch({...(process.env.CHROMIUM_PATH?{executablePath:process.env.CHROMIUM_PATH}:{}),headless:true,args:["--no-sandbox"]});
 try{
  const page=await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true,serviceWorkers:"block"});
  await page.addInitScript(()=>sessionStorage.setItem("cd2.session","simulated-token"));
  const errors=[];page.on("pageerror",e=>errors.push(e.message));
  await page.goto("http://127.0.0.1:"+server.address().port);
  await page.getByRole("heading",{name:"Stopped",exact:true}).waitFor();
  assert.equal(await page.getByRole("button",{name:"Start",exact:true}).isEnabled(),true);
  assert.equal(await page.getByRole("button",{name:"Stop",exact:true}).isEnabled(),false);
  await page.getByRole("button",{name:"Settings"}).click();
  await page.locator('[name="instance_type"]').selectOption("t3.medium");
  await page.getByRole("button",{name:"Review configuration changes"}).click();
  await page.getByRole("button",{name:"Overview"}).click();
  await page.getByRole("button",{name:"Approve plan"}).waitFor();
  await page.getByRole("button",{name:"Approve plan"}).click();
  await page.getByText("queued · accepted").first().waitFor();
  assert.equal(calls[0].config.instance_type,"t3.medium");
  assert.equal(calls[1].digest,"test-digest");
  // Simulate the reviewed operation completing and a settings page refresh.
  state.jobs=[];state.config_revision=1;await page.evaluate(()=>document.dispatchEvent(new Event("visibilitychange")));
  await page.getByRole("button",{name:"Settings",exact:true}).click();
  await page.getByRole("heading",{name:"Optional features"}).waitFor();
  assert.equal(await page.getByText("https://example.tail123.ts.net:8445/",{exact:true}).isVisible(),true);
  await page.getByRole("button",{name:"Lean workspace"}).click();
  assert.equal(await page.locator('#feature-form [name="vscode"]').isChecked(),false);
  assert.equal(await page.locator('#feature-form [name="docker"]').isChecked(),false);
  assert.equal(await page.locator('#feature-form [name="opencode"]').isChecked(),true);
  await page.getByRole("button",{name:"Review feature changes"}).click();
  await page.getByRole("button",{name:"Approve plan"}).waitFor();
  assert.equal(calls[2].action,"configure-features");
  assert.equal(calls[2].config.max_parallel_agents,1);
  assert.equal(calls[2].config.vscode,false);
  await page.getByRole("button",{name:"Approve plan"}).click();
  await page.getByText("queued · accepted").first().waitFor();
  state.jobs=[];state.config_revision=2;state.features=calls[2].config;state.features_applied=state.features;
  await page.evaluate(()=>document.dispatchEvent(new Event("visibilitychange")));
  await page.getByRole("button",{name:"Workspace",exact:true}).click();
  assert.equal(await page.locator('#links').getByRole("link",{name:"VS Code",exact:true}).count(),0);
  await page.getByRole("button",{name:"Settings",exact:true}).click();
  await page.getByRole("heading",{name:"Costs and savings"}).waitFor();
  assert.equal(await page.getByText("No per-installation signing key; signed GitHub releases",{exact:true}).count(),1);
  assert.deepEqual(errors,[]);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  await page.screenshot({path:"/tmp/clouddev2-mobile-test.png",fullPage:true});
  console.log("Mobile UI smoke test passed");
 }finally{await browser.close();server.close();}
})().catch(e=>{console.error(e);server.close();process.exitCode=1;});
