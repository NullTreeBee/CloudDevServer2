const vm=require("node:vm"),fs=require("node:fs"),assert=require("node:assert/strict");
const source=fs.readFileSync(require("node:path").join(__dirname,"../controller/app.js"),"utf8");
const mutate=source.slice(source.indexOf("function operationName("),source.indexOf("function submitJob("));
const refresh=source.slice(source.indexOf("async function refresh("),source.indexOf("function operationName("));
// Maintenance opened during a submission must check automatically once
// the request ends; ordinary polling must not repeatedly call GitHub.
const autoCheck=source.slice(source.indexOf("function maybeCheckCatalog("),source.indexOf("async function checkCatalog("));
function testAutoCheck(){
  const panel={hidden:false};let checks=0;
  const ctx=vm.createContext({state:{jobs:[]},token:"token",busy:true,catalogAutoChecked:false,catalogLoading:false,$:()=>panel,
    checkCatalog:()=>{checks++;ctx.catalogAutoChecked=true;}});
  vm.runInContext(autoCheck,ctx);
  const run=()=>vm.runInContext("maybeCheckCatalog()",ctx);
  run();assert.equal(checks,0);
  ctx.busy=false;run();assert.equal(checks,1);
  run();assert.equal(checks,1);
  ctx.catalogAutoChecked=false;panel.hidden=true;run();assert.equal(checks,1);
  panel.hidden=false;ctx.catalogLoading=true;run();assert.equal(checks,1);
}
testAutoCheck();
function deferred(){let resolve;const promise=new Promise(r=>{resolve=r;});return {promise,resolve};}
async function test(){
 const state={jobs:[],instance_id:null},waiting=deferred(),statuses=[waiting.promise,Promise.resolve({jobs:[{id:"review",action:"update-backend",status:"awaiting-approval"}]})];
 let statusCalls=0;const messages=[],pages=[],calls=[],notices=[],nodes=new Map();
 const ctx=vm.createContext({state,token:"token",redirecting:false,freshSession:false,refreshInFlight:null,busy:false,pendingUpdateJob:null,pendingQueueJobs:[],terminal:new Set(["succeeded","failed","cancelled"]),
  updateActions:new Set(["update-backend","update-controller"]),updateComponent:job=>job?.proposed?.component,releaseLabels:{api:"Management API",runner:"Lifecycle worker"},actions:{},notice:message=>notices.push(message),render:()=>{},renderReleaseCatalog:()=>{},refreshUsage:()=>{},
  maintenanceFeedback:(...args)=>messages.push(args),showPage:x=>pages.push(x),authScreen:()=>{},
  $:id=>{if(!nodes.has(id))nodes.set(id,{scrollIntoView(){},append(){}});return nodes.get(id);},
  api:async(path,data)=>{calls.push(path);if(path==="status"){statusCalls++;return statuses.shift();}if(path==="catalog-release")return {job:{id:data.id,action:"update-backend",status:"awaiting-approval"}};throw Error("Unexpected call "+path);}});
 vm.runInContext(refresh+"\n"+mutate,ctx);
 const polling=vm.runInContext("refresh()",ctx);
 const request=vm.runInContext('mutate("catalog-release",{id:"review",digest:"test"})',ctx);
 await Promise.resolve();await Promise.resolve();
 waiting.resolve({jobs:[]});
 await Promise.all([polling,request]);
 assert.equal(statusCalls,2,"a fresh status request must follow the earlier poll");
 assert.equal(pages.at(-1),"maintenance");
 assert.equal(messages.at(-1)[0],"","successful review relies on the inline operation instead of a duplicate notice");
 // The same error that was formerly above the fold is shown by Maintenance.
 ctx.api=async()=>{throw Error("Fresh sign-in required");};
 await vm.runInContext('mutate("catalog-release",{id:"second",digest:"test"})',ctx);
 assert.deepEqual(messages.at(-1),["Fresh sign-in required",true,true,true]);
 assert.equal(ctx.busy,false);
 const batch=[{id:"waiting-api",action:"update-backend",status:"queued",step:"waiting-for-turn",proposed:{component:"api"}},{id:"waiting-runner",action:"update-backend",status:"queued",step:"waiting-for-turn",proposed:{component:"runner"}}];
 ctx.api=async(path,data)=>path==="catalog-release"?{jobs:batch,accepted:true}:{jobs:[],update_queue:batch};
 await vm.runInContext('mutate("catalog-release",{id:"batch-request",digests:["a"],confirm:true})',ctx);
 assert.equal(ctx.state.update_queue[0].id,"waiting-api");
 assert.equal(ctx.pendingQueueJobs[0].id,"waiting-api");
 assert.equal(messages.at(-1)[0],"Updates scheduled: Management API, Lifecycle worker. Updates install automatically, one at a time. You can close the app and check back later.");
 // A non-maintenance action can require approval or run automatically.
 const install={id:"install",action:"install",status:"awaiting-approval"};
 ctx.api=async path=>path==="jobs"?{job:install}:{jobs:[install]};
 await vm.runInContext('mutate("jobs",{action:"install",id:"install"})',ctx);
 assert.equal(notices.at(-1),"Workspace installation is ready to review. Review and approve it to continue.");
 ctx.api=async path=>path==="approve"?{accepted:true}:{jobs:[{...install,status:"queued"}]};
 await vm.runInContext('mutate("approve",{id:"install",digest:"plan"})',ctx);
 assert.equal(notices.at(-1),"Workspace installation will begin automatically. You can close the app and check back later.");
 ctx.api=async path=>path==="cancel"?{accepted:true}:{jobs:[{...install,status:"cancelled"}]};
 await vm.runInContext('mutate("cancel",{id:"install"})',ctx);
 assert.equal(notices.at(-1),"Workspace installation was cancelled.");
 ctx.api=async path=>path==="stop-now"?{accepted:true}:{jobs:[]};
 await vm.runInContext('mutate("stop-now",{})',ctx);
 assert.match(notices.at(-1),/^Workspace shutdown requested/);
 assert.equal(vm.runInContext('operationFeedback("providers",{}, {job:{action:"configure-providers",status:"awaiting-approval"}})',ctx),"AI provider configuration is ready to review. Review and approve it to continue.");
 assert.equal(vm.runInContext('operationFeedback("jobs",{}, {job:{action:"start",status:"running"}})',ctx),"Workspace startup is in progress. You can close the app and check back later.");
 assert.equal(vm.runInContext('operationFeedback("catalog-release",{}, {jobs:[]})',ctx),"No new updates were scheduled.");
 assert.equal(vm.runInContext('operationFeedback("catalog-release",{}, {jobs:[{action:"update-backend",proposed:{component:"api"}}]})',ctx),"Management API update scheduled. It will install automatically when the updater is ready. You can close the app and check back later.");
 assert.equal(ctx.busy,false);
 console.log("Update submission, polling race and inline reauthentication contract passed");
}
test().catch(e=>{console.error(e);process.exitCode=1;});
