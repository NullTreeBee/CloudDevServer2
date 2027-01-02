// Local UI smoke test with explicitly simulated AWS responses. No cloud calls.
const {chromium}=require("playwright");
const http=require("node:http"),fs=require("node:fs"),path=require("node:path");
const assert=require("node:assert/strict");
const root=path.join(__dirname,"..","controller");
const config={region:"eu-west-2",bedrock_region:"eu-west-2",instance_type:"m7i-flex.large",root_gb:24,workspace_gb:40,max_session_hours:2,monthly_runtime_hours:60,monthly_budget_usd:25,ergo_monthly_budget_usd:8,enable_ergo:false,agent_concurrency:1,backup_interval_hours:0,backup_limit:7};
let state={revision:1,config_revision:0,config,power:"stopped",instance_id:"i-test",runtime_seconds:3600,snapshots:["snap-example"],jobs:[],tailnet_dns:"example.tail123.ts.net"};
const calls=[];
const releases=[
 {component:"controller",version:"2.0.6",digest:"a".repeat(64),summary:"Controller"},
 {component:"api",version:"2.0.6",digest:"b".repeat(64),summary:"API"},
 {component:"runner",version:"2.0.6",digest:"c".repeat(64),summary:"Runner"}
];
const server=http.createServer(async(req,res)=>{
 const url=new URL(req.url,"http://localhost");
 const send=(body,status=200,type="application/json")=>{res.writeHead(status,{"content-type":type});res.end(type==="application/json"?JSON.stringify(body):body)};
 if(url.pathname==="/config.json")return send({clientId:"test",authOrigin:"https://example.invalid",installation:"test-preview"});
 if(url.pathname==="/api/status")return send(state);
 if(url.pathname==="/api/usage")return send({costs:{total:{actual:"1.23"}},model:{InputTokenCount:1234,OutputTokenCount:234}});
 if(url.pathname==="/api/catalog")return send({entries:releases});
 if(url.pathname==="/api/catalog-release"){
  let body="";for await(const chunk of req)body+=chunk;const data=JSON.parse(body);calls.push(data);
  const item=releases.find(x=>x.digest===data.digest);
  const proposed={component:item.component,version:item.version,digest:item.digest};
  const job={id:data.id,action:"update-backend",status:"awaiting-approval",step:"accepted",proposed,plan_digest:"release-plan",plan:{current:{},proposed}};
  state.jobs=[job];return send({job},202);
 }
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
  // First-time setup: each Edit control lands on the matching category.
  state.instance_id=null;state.power="absent";state.tailnet_dns=null;
  await page.evaluate(()=>document.dispatchEvent(new Event("visibilitychange")));
  await page.getByRole("button",{name:"Continue setup",exact:true}).click();
  for(const [name,heading,visible,hidden] of [
    ["Edit machine and storage","Machine & storage","#workspace-group-machine","#workspace-group-automatic-shutdown"],
    ["Edit runtime and backups","Runtime & backups","#workspace-group-automatic-shutdown","#workspace-group-machine"],
    ["Edit tools and features","Tools & features","#feature-settings","#configuration-settings"],
    ["Edit costs and budget alerts","Costs","#cost-settings","#feature-settings"]
  ]){
    await page.getByRole("button",{name,exact:true}).click();
    await page.getByRole("heading",{name:heading,exact:true}).waitFor();
    assert.equal(await page.locator(visible).isVisible(),true);
    assert.equal(await page.locator(hidden).isVisible(),false);
    assert.equal(await page.locator('[data-settings-tab][aria-pressed="true"]').innerText(),heading);
    await page.getByRole("button",{name:"Back to setup",exact:true}).first().click();
    await page.getByRole("heading",{name:"Workspace setup",exact:true}).waitFor();
  }
  assert.equal(calls.length,0);
  state.instance_id="i-test";state.power="stopped";state.tailnet_dns="example.tail123.ts.net";
  await page.evaluate(()=>document.dispatchEvent(new Event("visibilitychange")));
  await page.getByRole("button",{name:"Back to overview",exact:true}).click();
  await page.getByRole("heading",{name:"Stopped",exact:true}).waitFor();
  await page.locator("header").getByText("Dev Workshop",{exact:true}).waitFor();
  assert.equal(await page.locator("header small").count(),0);
  assert.equal(await page.getByRole("button",{name:"Start",exact:true}).isEnabled(),true);
  assert.equal(await page.getByRole("button",{name:"Stop",exact:true}).isEnabled(),false);
  assert.equal(await page.locator("#workshop-hero").getAttribute("data-state"),"stopped");
  assert.equal(await page.locator("#overview-tool-list a").count(),0);
  state.power="running";
  await page.evaluate(()=>document.dispatchEvent(new Event("visibilitychange")));
  await page.getByRole("heading",{name:"Running",exact:true}).waitFor();
  assert.equal(await page.locator("#workshop-hero").getAttribute("data-state"),"running");
  await page.locator("#overview-tool-list").getByRole("link",{name:"OpenCode",exact:true}).waitFor();
  assert.equal(await page.locator("#overview-tool-list").getByRole("link",{name:"OpenCode",exact:true}).getAttribute("href"),"https://example.tail123.ts.net:8446/");
  assert.equal(await page.getByRole("button",{name:"Stop",exact:true}).isEnabled(),true);
  await page.setViewportSize({width:320,height:760});
  for(const colorScheme of ["light","dark"]){
    await page.emulateMedia({colorScheme});
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
    assert.equal(await page.locator("#workshop-message").isVisible(),true);
  }
  await page.setViewportSize({width:390,height:844});
  state.power="stopped";
  await page.evaluate(()=>document.dispatchEvent(new Event("visibilitychange")));
  await page.getByRole("heading",{name:"Stopped",exact:true}).waitFor();
  await page.getByRole("button",{name:"Settings"}).click();
  await page.getByRole("button",{name:"Machine & storage",exact:true}).click();
  assert.equal(await page.locator("#configuration-settings").isVisible(),true);
  assert.equal(await page.locator("#feature-settings").isVisible(),false);
  assert.equal(await page.locator("#workspace-advanced").evaluate(n=>n.open),false);
  await page.getByRole("button",{name:/Balanced/}).click();
  assert.equal(await page.locator('[name="instance_type"]').inputValue(),"t3a.large");
  assert.equal(await page.locator('[name="workspace_gb"]').inputValue(),"40");
  assert.equal(calls.length,0);
  await page.getByText("All instance types & price comparison",{exact:true}).click();
  await page.locator('[name="instance_type"]').selectOption("t3.medium");
  await page.getByRole("button",{name:"Review configuration changes"}).click();
  await page.getByRole("button",{name:"Overview"}).click();
  await page.getByRole("button",{name:"Approve plan"}).waitFor();
  await page.getByRole("button",{name:"Approve plan"}).click();
  await page.getByText("Waiting to start").first().waitFor();
  assert.equal(calls[0].config.instance_type,"t3.medium");
  assert.equal(calls[1].digest,"test-digest");
  // Simulate the reviewed operation completing and a settings page refresh.
  state.jobs=[];state.config_revision=1;await page.evaluate(()=>document.dispatchEvent(new Event("visibilitychange")));
  await page.getByRole("button",{name:"Settings",exact:true}).click();
  await page.getByRole("button",{name:"Connections",exact:true}).click();
  assert.equal(await page.getByText("https://example.tail123.ts.net:8445/",{exact:true}).isVisible(),true);
  await page.getByRole("button",{name:"Tools & features",exact:true}).click();
  await page.getByRole("heading",{name:"Tools & features"}).waitFor();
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
  await page.getByText("Waiting to start").first().waitFor();
  state.jobs=[];state.config_revision=2;state.features=calls[2].config;state.features_applied=state.features;
  await page.evaluate(()=>document.dispatchEvent(new Event("visibilitychange")));
  await page.locator("nav").getByRole("button",{name:"Workspace",exact:true}).click();
  assert.equal(await page.locator('#links').getByRole("link",{name:"VS Code",exact:true}).count(),0);
  await page.getByRole("button",{name:"Settings",exact:true}).click();
  await page.getByRole("button",{name:"Costs",exact:true}).click();
  await page.getByRole("heading",{name:"Costs",exact:true}).waitFor();
  assert.equal(await page.getByText("Immutable GitHub releases; no separate signing key",{exact:true}).count(),1);
  // The maintenance list reserves exactly one row per component. Review,
  // progress and technical disclosure belong to that same row.
  state.controller_release=releases[0].digest;
  state.release_runtime={api:{lambda_version:"2",version:"2.0.6"},runner:{lambda_version:"3",version:"2.0.5"}};
  await page.evaluate(()=>document.dispatchEvent(new Event("visibilitychange")));
  await page.getByRole("button",{name:"Maintain",exact:true}).click();
  const runner=page.locator("#update-runner");
  await runner.getByRole("button",{name:"Review update"}).waitFor();
  assert.equal(await page.locator("#release-catalog>.update-row").count(),3);
  await page.locator("#update-controller").getByText("Installed",{exact:true}).waitFor();
  await page.locator("#update-api").getByText("Installed",{exact:true}).waitFor();
  await runner.getByRole("button",{name:"Review update"}).click();
  await runner.getByRole("button",{name:"Install update",exact:true}).waitFor();
  // The plan may arrive during the request; it becomes actionable without
  // pressing Check for updates or forcing a catalogue redraw.
  await page.waitForFunction(()=>[...document.querySelectorAll("#update-runner button")].filter(b=>["Install update","Cancel"].includes(b.textContent)).length===2&&[...document.querySelectorAll("#update-runner button")].filter(b=>["Install update","Cancel"].includes(b.textContent)).every(b=>!b.disabled));
  assert.equal(await runner.getByRole("button",{name:"Install update",exact:true}).isEnabled(),true);
  assert.equal(await runner.getByRole("button",{name:"Cancel",exact:true}).isEnabled(),true);
  assert.equal(await runner.getByRole("button",{name:"Review update"}).count(),0);
  assert.equal((await runner.innerText()).includes(releases[2].digest),false);
  await runner.getByText("Technical details",{exact:true}).click();
  assert.equal((await runner.innerText()).includes(releases[2].digest),true);
  await runner.getByText("Technical details",{exact:true}).click();
  await runner.getByRole("button",{name:"Install update",exact:true}).click();
  await runner.getByText("Waiting to start",{exact:true}).waitFor();
  assert.equal(calls.at(-1).digest,"release-plan");
  state.jobs[0].status="running";state.jobs[0].step="health-check";
  await page.evaluate(()=>document.dispatchEvent(new Event("visibilitychange")));
  await runner.getByText("Installing…",{exact:true}).waitFor();
  await page.setViewportSize({width:320,height:760});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  assert.equal(await page.locator(".maintenance-details[open]").count(),0);
  assert.deepEqual(errors,[]);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  await page.screenshot({path:"/tmp/clouddev2-mobile-test.png",fullPage:true});
  console.log("Mobile UI smoke test passed");
 }finally{await browser.close();server.close();}
})().catch(e=>{console.error(e);server.close();process.exitCode=1;});
