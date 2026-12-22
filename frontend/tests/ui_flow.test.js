// UI flow check (no browser needed). Usage:  cd backend && uvicorn app.main:app --port 8000   (another terminal)
//   cd frontend/tests && npm i jsdom && node ui_flow.test.js       (BASE=http://host:port to point elsewhere)
// Verifies: role-specific sample, real result kept while viewing the sample, reload restore, downloads, offline fallback.
const {JSDOM}=require('jsdom');const fs=require('fs');
const html=fs.readFileSync(require('path').join(__dirname,'..','index.html'),'utf8');
const B=process.env.BASE||'http://127.0.0.1:8000';
const out=[];const ok=(c,m)=>{out.push((c?'PASS ':'FAIL ')+m);if(!c)process.exitCode=1};
function boot(storage){
  const dom=new JSDOM(html,{runScripts:'dangerously',url:B+'/',pretendToBeVisual:true,beforeParse(w){
    w.fetch=(u,o)=>fetch(new URL(u,B),o);w.HTMLElement.prototype.scrollIntoView=()=>{};
    w.URL.createObjectURL=()=>'blob:x';w.HTMLAnchorElement.prototype.click=function(){w.__dl=this.download};
    if(storage)for(const[k,v]of Object.entries(storage))w.sessionStorage.setItem(k,v);}});
  return dom}
const wait=ms=>new Promise(r=>setTimeout(r,ms));
(async()=>{
  let d=boot(),w=d.window;await wait(500);const $=w.document.getElementById.bind(w.document);
  // 1. sample follows the typed role
  $('role').value='Software Engineer';$('loc').value='Texas';await w.sample();
  ok(/Software Engineer/.test($('smp').textContent)&&/Texas/.test($('smp').textContent),'sample shows the typed role + location (Software Engineer · Texas)');
  ok(!/Data Analyst/.test($('smp').textContent),'sample no longer says Data Analyst');
  ok(/USD/.test($('smp').textContent)||/\$|USD/.test($('smp').innerHTML),'sample uses the market currency for Texas');
  ok(/Sample report/.test($('smp').textContent),'sample banner present');
  $('role').value='Senior Backend Engineer';$('loc').value='Bangalore';$('sen').value='senior';await w.sample();
  ok(/Senior Backend Engineer/.test($('smp').textContent)&&/LPA/.test($('smp').textContent),'second role -> its own sample, INR/LPA formatting');
  // 2. a real result survives a sample view
  const j=await (await fetch(B+'/api/sample?role=Data%20Scientist&location=London')).json();
  w.ev({type:'result',status:'completed',thread_id:'t1',brief:{...j.brief,data_source:'Adzuna (live)'},markdown:'# md'},[]);
  ok(!$('rep').classList.contains('hide')&&/Data Scientist/.test($('rep').textContent),'real result shown on the main screen');
  ok($('smp').classList.contains('hide'),'sample hidden when a real result arrives');
  $('role').value='Frontend Developer';$('loc').value='Berlin';$('sen').value='';await w.sample();
  ok($('rep').classList.contains('hide')&&!$('smp').classList.contains('hide'),'viewing sample swaps the panels');
  ok(/Data Scientist/.test($('rep').textContent),'real result is STILL in the page after viewing the sample (no re-run needed)');
  w.setView('live');
  ok(!$('rep').classList.contains('hide')&&$('smp').classList.contains('hide'),'"Your analysis" tab brings the real result back instantly');
  w.dl('json');ok(w.__dl==='market_brief.json','Download JSON downloads the REAL result');
  w.dl('json','smp');ok(w.__dl==='sample_market_brief.json','sample has its own download (sample_ prefix)');
  const saved=w.sessionStorage.getItem('live');ok(!!saved&&/Data Scientist/.test(saved),'real result saved in sessionStorage');
  // 3. reload: result comes back without any API call
  let d2=boot({live:saved});await wait(600);const w2=d2.window,$2=w2.document.getElementById.bind(w2.document);
  ok(!$2('rep').classList.contains('hide')&&/Data Scientist/.test($2('rep').textContent),'after a page reload the saved result is shown on the first screen');
  // 4. clear
  w2.clearLive();ok($2('rep').classList.contains('hide')&&w2.sessionStorage.getItem('live')===null,'Clear saved result removes it');
  // 5. offline fallback (no backend)
  const d3=new JSDOM(html,{runScripts:'dangerously',url:B+'/',pretendToBeVisual:true,beforeParse(w){w.fetch=()=>Promise.reject(new Error('offline'));w.HTMLElement.prototype.scrollIntoView=()=>{}}});
  await wait(300);await d3.window.sample();
  ok(/Offline preview/.test(d3.window.document.getElementById('smp').textContent),'static preview (no backend) falls back to the built-in sample instead of breaking');
  // 6. download with nothing
  d3.window.dl('json');ok(/Nothing to download/.test(d3.window.document.getElementById('err').textContent),'Download JSON with no result gives a clear message');
  // 7. offline preview is role-aware (not always Data Analyst)
  const d4=new JSDOM(html,{runScripts:'dangerously',url:B+'/',pretendToBeVisual:true,beforeParse(w){w.fetch=()=>Promise.reject(new Error('offline'));w.HTMLElement.prototype.scrollIntoView=()=>{}}});
  await wait(300);const w4=d4.window,$4=w4.document.getElementById.bind(w4.document);
  $4('role').value='Pastry Chef';$4('loc').value='Leeds';await w4.sample();
  ok(/Pastry Chef/.test($4('smp').textContent)&&/Customer service/.test($4('smp').textContent)&&!/Data Analyst/.test($4('smp').textContent),'offline preview follows the typed role');
  // 8. the "fetch fresh data" option is sent to the API; ticking nothing sends false
  const bodies=[];const d5=new JSDOM(html,{runScripts:'dangerously',url:B+'/',pretendToBeVisual:true,beforeParse(w){w.HTMLElement.prototype.scrollIntoView=()=>{};
    w.fetch=async(u,o)=>{if(String(u).includes('/api/runs/stream')){bodies.push(JSON.parse(o.body));const enc=new TextEncoder();let i=0;const c=[enc.encode('{"type":"error","detail":"stop"}\n')];return{ok:true,status:200,body:{getReader(){return{read:async()=>i<c.length?{value:c[i++],done:false}:{done:true}}}}}}
      return{ok:true,status:200,json:async()=>({required:false})}};w.TextDecoder=TextDecoder}});
  await wait(200);const w5=d5.window;w5.document.getElementById('role').value='Data Analyst';w5.document.getElementById('loc').value='Bangalore';w5.run();await wait(100);w5.document.getElementById('fresh').checked=true;w5.run();await wait(100);
  ok(bodies.length===2&&bodies[0].refresh===false&&bodies[1].refresh===true,'refresh flag sent only when "Fetch fresh data" is ticked');
  console.log(out.join('\n'));process.exit(process.exitCode||0)
})();
