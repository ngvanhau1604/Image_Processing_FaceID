import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";
const root = process.argv[2] || path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const html = fs.readFileSync(path.join(root, "smartdoor", "web", "index.html"), "utf8");
const js = fs.readFileSync(path.join(root, "smartdoor", "web", "app.js"), "utf8");
class Option{constructor(t,v){this.text=t;this.value=String(v);}}
class El {
  constructor(tag="div"){this.tagName=tag.toUpperCase();this.children=[];this.dataset={};this.hidden=false;this.value="";this.textContent="";this.className="";this.disabled=false;this.checked=false;this.cells=[];this.attrs={};
    this.classList={_s:new Set(),add:(c)=>this.classList._s.add(c),remove:(c)=>this.classList._s.delete(c),contains:(c)=>this.classList._s.has(c),toggle:(c,f)=>{f?this.classList._s.add(c):this.classList._s.delete(c);return !!f;}};}
  get options(){return this.children.filter(c=>c instanceof Option);} set options(v){this.children=v;}
  setAttribute(k,v){this.attrs[k]=v;} getAttribute(k){return this.attrs[k];}
  append(...kids){this.children.push(...kids);} replaceChildren(...kids){this.children=[...kids]; if(kids.length && kids[0] instanceof Option && !kids.some(k=>k.value===this.value)) this.value=kids[0].value;}
  querySelector(sel){ if(sel==="b") return this._b ||= new El("b"); return new El(); }
  querySelectorAll(){ return this._qsa || []; }
  insertRow(){ const r=new El("tr"); r.cells=[]; r.insertCell=()=>{const c=new El("td"); r.cells.push(c); return c;}; this.children.push(r); return r; }
  reset(){} focus(){} click(){ if(this.onclick) return this.onclick({preventDefault(){}}); }
  getContext(){ return {drawImage(){},clearRect(){},strokeRect(){},fillText(){}}; }
}
const els={};
for (const m of html.matchAll(/id="([^"]+)"/g)) els[m[1]]=new El();
// initial hidden states from html
for (const m of html.matchAll(/<[^>]*id="([^"]+)"[^>]*>/g)) if(/\bhidden\b/.test(m[0])) els[m[1]].hidden=true;
els.username.value="admin"; els.password.value="secret-pass-123";
els.historySort.value="time_desc";
const navButtons=["users","faces","hardware","history"].map(p=>{const b=new El("button");b.dataset.page=p;return b;});
const tabButtons=["all","failed","success"].map(c=>{const b=new El("button");b.dataset.category=c;return b;});
els.historyTabs._qsa=tabButtons;
const body=new El("body");
const calls=[];
const people=[{id:1,name:"Hậu",code:"hau",consent:true,samples:10,devices:["door-kit"]},{id:2,name:"Nhật",code:"nhat",consent:true,samples:10,devices:[]}];
const devices=[{id:"webcam-demo",simulated:true,online:false,link:"offline",last_seen:1,camera_only:false,calibration_state:"current",liveness:{mode:"observe",threshold:0.9,ready:true},person:null},{id:"door-kit",simulated:false,online:true,link:"live",last_seen:Date.now(),camera_only:false,calibration_state:"current",liveness:{mode:"observe",threshold:0.9,ready:true},person:null}];
let authed=false;
async function fakeFetch(url,opts={}){
  calls.push([opts.method||"GET",url]);
  if(url.includes("/login")) authed=true;
  else if(!authed) return {ok:false,status:401,json:async()=>({detail:"Chưa đăng nhập"}),headers:{has:()=>false,get:()=>null}};
  let data={};
  if(url.includes("/login")) data={ok:true};
  else if(url.endsWith("/people")) data=people;
  else if(url.includes("/devices/health")) data=devices;
  else if(url.includes("/access/visits")){ if(url.includes("q=loi")) return {ok:false,status:500,json:async()=>({detail:"loi"}),headers:{has:()=>false,get:()=>null}};
    const u=new URL(url,"http://x"); const cat=u.searchParams.get("category")||"all"; const off=Number(u.searchParams.get("offset")||0); const q=u.searchParams.get("q")||""; const person=u.searchParams.get("person");
    let all=Array.from({length:1300},(_,i)=>({id:1300-i,time:Date.now()-i*1000,visit_start:Date.now()-i*1000,decision:i%2?"DENIED":"GRANTED",reason:i%2?"unknown":"authorized",execution:"stopped",outcome:i%2?"failed":"success",cause:i%2?"unknown":"success",people:i%2?[]:[{id:1,name:"Hậu",code:"hau"}],faces:[{name:i%2?null:"Hậu",reason:i%2?"unknown":"authorized"}]}));
    if(q==="nguoi la") all=all.filter(r=>r.cause==="unknown");
    else if(q) all=all.filter(r=>r.people.length);
    if(person) all=all.filter(r=>r.people.some(p=>String(p.id)===person));
    const counts={all:all.length,failed:all.filter(r=>r.outcome==="failed").length,success:all.filter(r=>r.outcome==="success").length};
    const filtered=cat==="all"?all:all.filter(r=>r.outcome===cat);
    data={rows:filtered.slice(off,off+25),total:filtered.length,counts,opens_by_person:[{person:1,id:1,name:"Hậu",code:"hau",count:650}],manual_opens:1}; }
  else if(url.includes("enrollment-sessions")) data=[];
  return {ok:true,status:200,json:async()=>data,headers:{has:()=>false,get:()=>null}};
}
const sandbox={console,document:{body,hidden:false,getElementById:(id)=>els[id]||(els[id]=new El()),
  querySelector:(sel)=>{const m=sel.match(/data-page="([^"]+)"/); if(m) return navButtons.find(b=>b.dataset.page===m[1]); if(sel==="nav button") return navButtons[0]; return new El();},
  querySelectorAll:(sel)=> sel==="nav button"?[...navButtons,...tabButtons]:sel==="[data-page]"?navButtons:[],
  createElement:(tag)=>new El(tag)},
  localStorage:{getItem:()=>null,setItem(){}},fetch:fakeFetch,setInterval:()=>0,setTimeout,clearTimeout,
  performance,URLSearchParams,Option,confirm:()=>true,AbortSignal};
sandbox.window=sandbox;
vm.createContext(sandbox);
vm.runInContext(js,sandbox,{filename:"app.js"});
const tick=()=>new Promise(r=>setTimeout(r,30));
await tick();
console.log("loaded ok; login onsubmit:", typeof els.login.onsubmit, "viewToggle hidden:", els.viewToggle.hidden, "loginTitle:", els.loginTitle.textContent);
if(!els.viewToggle.hidden) throw new Error("view toggle visible before login");
if(typeof els.login.onsubmit!=="function") throw new Error("login handler not attached");
await els.login.onsubmit({preventDefault(){}});
await tick();
console.log("after login workspace hidden:", els.workspace.hidden, "login hidden:", els.login.hidden, "toggle hidden:", els.viewToggle.hidden, "calls:", JSON.stringify(calls));
if(els.workspace.hidden) throw new Error("workspace not shown after login");
console.log("status device:", els.device.value, "doorStatus:", els.doorStatus.dataset.state, els.doorStatus.attrs["aria-label"]);
if(els.device.value!=="door-kit") throw new Error("simple view selected stale simulated device");
if(els.doorStatus.dataset.state!=="online") throw new Error("green status not shown for live door camera");
// toggle to demo and back
els.viewToggle.onclick(); console.log("demo body simple:", body.classList.contains("simple"), "loginTitle:", els.loginTitle.textContent);
els.viewToggle.onclick(); console.log("simple body simple:", body.classList.contains("simple"), "loginTitle:", els.loginTitle.textContent);
// history tab
await navButtons[3].onclick(); await tick();
console.log("history hidden:", els.history.hidden, "events rows:", els.events.children.length, "pageInfo:", els.pageInfo.textContent);
// filters/search/pagination/sort/error retry as ordinary user
for(const b of tabButtons){ await b.onclick({preventDefault(){}}); await tick(); if(!els.events.children.length) throw new Error("blank history filter "+b.dataset.category); }
els.historySearch.value="Hau"; await els.historyTools.onsubmit({preventDefault(){}}); await tick();
if(els.events.children.length!==25) throw new Error("accent search failed");
await els.clearSearch.onclick({preventDefault(){}}); await tick();
els.historySort.value="name"; await els.historySort.onchange({preventDefault(){}}); await tick();
if(els.newest.disabled!==true) throw new Error("prev pagination not disabled at first page");
els.historySearch.value="loi"; await els.historyTools.onsubmit({preventDefault(){}}); await tick();
if(els.retryHistory.hidden) throw new Error("retry not shown on history error");
if(!els.events.children.length) throw new Error("history blanked on error");
els.historySearch.value=""; await els.retryHistory.onclick({preventDefault(){}}); await tick();
console.log("history filters/search/sort/pagination/retry ok", els.pageInfo.textContent);
if (!html.includes("Đăng nhập quản lý cửa") || html.includes("Đăng nhập quản trị")) throw new Error("login title not unified");
if (html.includes('value="admin"')) throw new Error("admin prefill still present");
if (html.includes('id="subtitle"')) throw new Error("subtitle still present");
// large pagination bottom controls + drill-down + add-face primary action
await tabButtons[0].onclick({preventDefault(){}}); await tick(); await els.lastPage.onclick({preventDefault(){}}); await tick();
if(!els.pageInfo.textContent.includes("52/52")) throw new Error("last page failed "+els.pageInfo.textContent);
els.jumpPage.value="3"; await els.goPage.onclick({preventDefault(){}}); await tick();
if(!els.pageInfo.textContent.includes("3/52")) throw new Error("jump page failed");
await els.firstPage.onclick({preventDefault(){}}); await tick();
const card=els.opensCards.children[0]; if(!card||typeof card.onclick!=="function") throw new Error("person card not drill-down button");
await card.onclick({preventDefault(){}}); await tick();
if(els.activeFilter.hidden) throw new Error("active person filter not shown");
if(html.indexOf('class="paging"')<html.indexOf('id="events"')) throw new Error("pagination not at bottom");
if(!html.includes('</details>')) throw new Error("start face button hidden in details");
if(js.includes("Chưa mở được")) throw new Error("ambiguous result text remains");
console.log("large history/drilldown/pagination/add-face ok");
console.log("HARNESS PASS");
