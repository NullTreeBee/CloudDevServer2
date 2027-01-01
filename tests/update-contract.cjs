const vm=require("node:vm"),fs=require("node:fs"),assert=require("node:assert/strict");
const source=fs.readFileSync(require("node:path").join(__dirname,"../controller/app.js"),"utf8");
const mutate=source.slice(source.indexOf("async function mutate("),source.indexOf("function submitJob("));
const refresh=source.slice(source.indexOf("async function refresh("),source.indexOf("async function mutate("));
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
 let statusCalls=0;const messages=[],pages=[],calls=[],nodes=new Map();
 const ctx=vm.createContext({state,token:"token",redirecting:false,freshSession:false,refreshInFlight:null,busy:false,pendingUpdateJob:null,pendingQueueJobs:[],terminal:new Set(["succeeded","failed","cancelled"]),
  updateActions:new Set(["update-backend","update-controller"]),updateComponent:()=>"runner",notice:()=>{},render:()=>{},renderReleaseCatalog:()=>{},refreshUsage:()=>{},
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
 const batch=[{id:"waiting-api",action:"update-backend",status:"queued",step:"waiting-for-turn"}];
 ctx.api=async(path,data)=>path==="catalog-release"?{jobs:batch,accepted:true}:{jobs:[],update_queue:batch};
 await vm.runInContext('mutate("catalog-release",{id:"batch-request",digests:["a"],confirm:true})',ctx);
 assert.equal(ctx.state.update_queue[0].id,"waiting-api");
 assert.equal(ctx.pendingQueueJobs[0].id,"waiting-api");
 assert.equal(ctx.busy,false);
 console.log("Update submission, polling race and inline reauthentication contract passed");
}
test().catch(e=>{console.error(e);process.exitCode=1;});
