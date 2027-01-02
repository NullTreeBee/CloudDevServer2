// Authentication flow contract with simulated network, storage and navigation.
// Uses the actual controller functions, not a second implementation.
const vm=require("node:vm"),fs=require("node:fs"),assert=require("node:assert/strict");
const {webcrypto}=require("node:crypto");
const {TextEncoder}=require("node:util");
const source=fs.readFileSync(require("node:path").join(__dirname,"../controller/app.js"),"utf8");
const html=fs.readFileSync(require("node:path").join(__dirname,"../controller/index.html"),"utf8");
const auth=source.slice(0,source.indexOf("function element("));
const refresh=source.slice(source.indexOf("async function refresh("),source.indexOf("async function mutate("));
const initialize=source.slice(source.indexOf("async function initialize()"),source.indexOf("await initialize();"));
const cfg={authOrigin:"https://auth.example.test",clientId:"client",installation:"test"};
const origin="https://controller.example.test";
function response(status,data={}){
  return {status,ok:status>=200&&status<300,json:async()=>data};
}
function harness({stored={},search="",path="/",status=[],tokens=[],offline=false}={}){
  const storage=new Map(Object.entries(stored)),nodes=new Map(),requests=[],navigations=[];
  const location={origin,pathname:path,search,replace:url=>navigations.push(new URL(url))};
  const doc={getElementById:id=>{
    if(!nodes.has(id))nodes.set(id,{hidden:true,textContent:"",onclick:null});
    return nodes.get(id);
  }};
  const context=vm.createContext({
    document:doc,location,history:{replaceState:(_a,_b,url)=>{location.search=new URL(url).search;}},
    sessionStorage:{getItem:key=>storage.get(key)??null,setItem:(key,value)=>storage.set(key,value),removeItem:key=>storage.delete(key)},
    crypto:webcrypto,TextEncoder,URLSearchParams,btoa:s=>Buffer.from(s,"binary").toString("base64"),
    fetch:async(url,opts={})=>{
      requests.push({url,opts});
      if(url==="/config.json"){if(offline)throw Error("offline");return response(200,cfg);}
      if(url.endsWith("/oauth2/token")){const next=tokens.shift();if(next instanceof Error)throw next;return next||response(400);}
      if(url.endsWith("/status")){const next=status.shift();if(next instanceof Error)throw next;return next||response(200,{power:"stopped"});}
      throw Error("Unexpected fetch "+url);
    },
    render(){},refreshUsage(){},renderOverviewStudio(power){doc.getElementById("workshop-hero").state=power;},notice(){},
  });
  vm.runInContext(auth+"\n"+refresh+"\n"+initialize,context);
  return {run:expr=>vm.runInContext(expr,context),nodes,requests,navigations,storage,location,
    start:()=>vm.runInContext("initialize()",context),get:id=>doc.getElementById(id)};
}
async function run(){
  // The initial screen is a loading state, not a user action.
  assert.ok(!html.includes("Sign in securely"));
  assert.match(html,/<button id="signin"[^>]* hidden>/);
  const signedOut=harness();
  await signedOut.start();
  assert.equal(signedOut.navigations.length,1);
  const authorize=signedOut.navigations[0];
  assert.equal(authorize.origin,cfg.authOrigin);
  assert.equal(authorize.pathname,"/oauth2/authorize");
  assert.equal(authorize.searchParams.get("redirect_uri"),origin+"/");
  assert.equal(authorize.searchParams.get("code_challenge_method"),"S256");
  assert.equal(authorize.searchParams.get("prompt"),null);
  const saved=JSON.parse(signedOut.storage.get("cd2.oauth"));
  assert.equal(authorize.searchParams.get("state"),saved.state);
  assert.ok(saved.verifier.length>=43);
  const expectedHash=Buffer.from(await webcrypto.subtle.digest("SHA-256",new TextEncoder().encode(saved.verifier))).toString("base64url");
  assert.equal(authorize.searchParams.get("code_challenge"),expectedHash);
  assert.equal(signedOut.get("signin").hidden,true);

  const existing=harness({stored:{"cd2.session":"valid"}});
  await existing.start();
  assert.equal(existing.navigations.length,0);
  assert.equal(existing.get("dashboard").hidden,false);
  assert.equal(existing.get("login").hidden,true);
  assert.equal(existing.requests[1].opts.headers.Authorization,"Bearer valid");
  const lostConnection=harness({stored:{"cd2.session":"valid"},status:[response(200,{power:"running"}),new Error("offline")]});
  await lostConnection.start();
  await lostConnection.run("refresh()");
  assert.equal(lostConnection.get("connection").textContent,"Offline");
  assert.equal(lostConnection.get("workshop-hero").state,"offline");
  assert.equal(lostConnection.get("dashboard").hidden,false);

  const expired=harness({stored:{"cd2.session":"expired","cd2.refresh":"refresh"},
    status:[response(401),response(200,{power:"stopped"})],
    tokens:[response(200,{access_token:"new",refresh_token:"rotated"})]});
  await expired.start();
  assert.equal(expired.get("dashboard").hidden,false);
  assert.equal(expired.storage.get("cd2.session"),"new");
  assert.equal(expired.storage.get("cd2.refresh"),"rotated");
  assert.equal(expired.navigations.length,0);

  const invalid=harness({stored:{"cd2.session":"expired","cd2.refresh":"invalid"},status:[response(401)],tokens:[response(400)]});
  await invalid.start();
  assert.equal(invalid.navigations.length,1);
  assert.equal(invalid.storage.has("cd2.session"),false);
  assert.equal(invalid.storage.has("cd2.refresh"),false);
  assert.equal(invalid.get("dashboard").hidden,true);

  const callback=harness({stored:{"cd2.oauth":JSON.stringify(saved)},search:"?code=valid-code&state="+saved.state,
    tokens:[response(200,{access_token:"valid",refresh_token:"new-refresh"})]});
  await callback.start();
  assert.equal(callback.location.search,"");
  assert.equal(callback.storage.has("cd2.oauth"),false);
  assert.equal(callback.requests[1].opts.body.get("code_verifier"),saved.verifier);
  assert.equal(callback.get("dashboard").hidden,false);
  assert.equal(callback.navigations.length,0);

  for(const search of ["?error=access_denied&state="+saved.state,"?code=invalid&state=wrong"]){
    const rejected=harness({stored:{"cd2.oauth":JSON.stringify(saved)},search});
    await rejected.start();
    assert.equal(rejected.navigations.length,0);
    assert.equal(rejected.location.search,"");
    assert.equal(rejected.get("signin").hidden,false);
    assert.equal(rejected.get("dashboard").hidden,true);
    assert.equal(rejected.requests.length,1);
  }
  // A credential issued by Cognito that the API refuses is not an excuse
  // to automatically redirect again (which could infinite-loop).
  const mismatch=harness({stored:{"cd2.oauth":JSON.stringify(saved)},search:"?code=valid-code&state="+saved.state,
    tokens:[response(200,{access_token:"wrong-audience",refresh_token:"refresh"})],status:[response(401)]});
  await mismatch.start();
  assert.equal(mismatch.navigations.length,0);
  assert.equal(mismatch.get("signin").hidden,false);
  assert.equal(mismatch.get("dashboard").hidden,true);
  assert.equal(mismatch.storage.has("cd2.session"),false);

  const offline=harness({offline:true});
  await offline.start();
  assert.equal(offline.navigations.length,0);
  assert.equal(offline.get("signin").hidden,false);
  assert.equal(offline.get("login-title").textContent,"Unable to connect");
  const serviceOutage=harness({stored:{"cd2.session":"old","cd2.refresh":"valid"},status:[response(401)],tokens:[response(503)]});
  await serviceOutage.start();
  assert.equal(serviceOutage.navigations.length,0);
  assert.equal(serviceOutage.storage.get("cd2.refresh"),"valid");
  assert.equal(serviceOutage.get("signin").hidden,false);

  const recovery=harness({path:"/recovery"});
  await recovery.start();
  assert.equal(recovery.navigations[0].searchParams.get("redirect_uri"),origin+"/recovery");

  existing.run("logout()");
  assert.equal(existing.get("dashboard").hidden,true);
  assert.equal(existing.storage.has("cd2.session"),false);
  assert.equal(existing.navigations[0].pathname,"/logout");
  assert.equal(existing.navigations[0].searchParams.get("logout_uri"),origin+"/");
  console.log("Automatic authentication contract passed (simulated Cognito/API, no browser)");
}
run().catch(e=>{console.error(e);process.exitCode=1;});
