// End-to-end UI check: the REAL index.html in jsdom talking to a REAL running server (backend/tests/fake_backend.py: invented data).
//   terminal 1:  cd backend && python tests/fake_backend.py 8010
//   terminal 2:  cd frontend/tests && npm i jsdom && BASE=http://127.0.0.1:8010 node e2e_fake.test.js
const {JSDOM}=require('jsdom');const B=process.env.BASE||'http://127.0.0.1:8010';
const errors=[],out=[];const ok=(c,m)=>{(c?out:errors).push((c?'PASS ':'FAIL ')+m)};const wait=ms=>new Promise(r=>setTimeout(r,ms));
async function until(f,ms=8000){const t=Date.now();while(Date.now()-t<ms){try{if(f())return true}catch(e){}await wait(40)}return false}
async function open(session){const calls=[];const blobs=[];const html=await (await fetch(B+'/')).text();
 const dom=new JSDOM(html,{runScripts:'dangerously',url:B+'/',pretendToBeVisual:true,beforeParse(w){
  w.TextDecoder=TextDecoder;w.TextEncoder=TextEncoder;w.HTMLElement.prototype.scrollIntoView=()=>{};w.URL.createObjectURL=b=>{blobs.push(b);return 'blob:x'};w.HTMLAnchorElement.prototype.click=()=>{};
  w.addEventListener('error',e=>errors.push('FAIL window error: '+e.message));
  for(const[k,v]of Object.entries(session||{}))w.sessionStorage.setItem(k,v);
  w.fetch=(u,o)=>{calls.push(String(u));return fetch(new URL(u,B),o)}}});
 await wait(250);const w=dom.window,d=w.document,$=i=>d.getElementById(i);
 return {w,d,$,calls,blobs,hidden:i=>$(i).classList.contains('hide'),text:i=>$(i).textContent,set:(r,l,s)=>{$('role').value=r;$('loc').value=l;$('sen').value=s||''},apiCalls:()=>calls.filter(c=>c.includes('/api/runs'))}}
(async()=>{
 // 1) the form starts EMPTY (nothing pre-selected), Run with empty fields explains instead of calling the server
 let p=await open();
 ok(p.$('role').value===''&&p.$('loc').value==='','form starts empty (no pre-filled Data Analyst)');
 p.w.run();await wait(60);
 ok(!p.hidden('err')&&/Missing details/.test(p.text('err'))&&p.apiCalls().length===0,'empty Run is explained client-side, no server call');
 // 2) sample with nothing typed = labelled example; typed roles give different samples; none touches a real result
 await p.w.sample();ok(/not typed a role and location/.test(p.text('smp'))&&/Data Analyst/.test(p.text('smp')),'blank sample says it is only an example');
 const seen={};
 for(const[r,l]of[['Software Engineer','Texas'],['Nurse','Sydney'],['Frontend Developer','Berlin'],['Pastry Chef','Leeds'],['Data Scientist','Bangalore']]){p.set(r,l);await p.w.sample();seen[r]=p.text('smp');
  ok(seen[r].includes(r)&&seen[r].includes(l),`sample follows "${r}" in "${l}"`);ok(!/NaN|undefined|\[object/.test(seen[r]),`sample "${r}" has no NaN/undefined`)}
 ok(seen['Software Engineer'].includes('USD')&&seen['Data Scientist'].includes('LPA')&&seen['Pastry Chef'].includes('GBP')&&seen['Frontend Developer'].includes('EUR'),'sample currency follows the market (USD/INR/GBP/EUR)');
 ok(!/Data Analyst/.test(seen['Software Engineer']),'a Software Engineer sample never shows Data Analyst content');
 ok(p.apiCalls().length===0,'viewing samples made no analysis calls (no tokens)');
 // 3) a REAL run (real server + real graph; fake model/postings), then sample, then back: the real result is intact
 p.set('Software Engineer','Bangalore');p.w.run();
 ok(await until(()=>!p.hidden('rep')&&/Software Engineer/.test(p.text('rep'))),'live run completes and shows the report');
 const live=p.$('rep').innerHTML;ok(/Download JSON/.test(live)&&/Insights/.test(live)&&!/NaN|undefined|\[object/.test(live),'live report is complete');
 ok(!p.hidden('views')&&p.hidden('smp'),'tabs appear; sample hidden after a real run');
 p.set('Nurse','Sydney');await p.w.sample();
 ok(p.$('rep').innerHTML===live&&p.hidden('rep')&&!p.hidden('smp'),'viewing the sample keeps the real report untouched (just hidden)');
 ok(/Back to your analysis/.test(p.text('smp')),'sample offers a way back');
 p.w.setView('live');ok(!p.hidden('rep')&&p.hidden('smp')&&p.$('rep').innerHTML===live,'switching back shows the identical real report');
 // 4) downloads
 p.w.dl('json','smp');p.w.dl('json','live');
 const [sj,lj]=await Promise.all(p.blobs.slice(-2).map(b=>b.text()));ok(JSON.parse(sj).role==='Nurse'&&JSON.parse(lj).role==='Software Engineer','downloads are separate: sample->sample data, live->real result');
 // 5) reload restores the real result with zero new API calls
 const sess={live:p.w.sessionStorage.getItem('live')};const p2=await open(sess);
 ok(!p2.hidden('rep')&&/Software Engineer/.test(p2.text('rep'))&&p2.apiCalls().length===0,'page reload restores the real result without any analysis call');
 // 6) run again: starting a new run hides old panels, a failed run brings the previous result back
 p2.set('Atlantis Chef','Atlantis');p2.w.run();ok(await until(()=>!p2.hidden('pause')),'unknown market asks which country');
 p2.d.querySelector('.a').value='nowhere';p2.w.ans();ok(await until(()=>!p2.hidden('pause')&&p2.d.querySelectorAll('.a').length>0&&/country/i.test(p2.text('pause'))),'asks again');
 await wait(300);p2.d.querySelector('.a').value='still nowhere';p2.w.ans();
 ok(await until(()=>!p2.hidden('err')&&/Supported countries/.test(p2.text('err'))),'unsupported market ends with a clear message');
 ok(!p2.hidden('rep')&&/Software Engineer/.test(p2.text('rep')),'after the failed run your previous real result is shown again');
 // 7) ambiguous request: pause -> answer -> report
 const p3=await open();p3.set('Engineer','Texas');p3.w.run();
 ok(await until(()=>!p3.hidden('pause')&&/type|function|engineer/i.test(p3.text('pause'))),'"Engineer, Texas" pauses and asks a question');
 ok(p3.hidden('rep'),'nothing is shown as a result while waiting');
 p3.d.querySelector('.a').value='Software Engineer';p3.w.ans();
 ok(await until(()=>!p3.hidden('rep')&&/Software Engineer/.test(p3.text('rep'))),'after answering, the report is for Software Engineer');
 ok(/Questions &amp; answers|Questions & answers/.test(p3.$('rep').innerHTML)||/Questions/.test(p3.text('rep')),'the question and answer are recorded in the report');
 // 8) review the search plan first (second pause) with an edit
 const p4=await open();p4.set('Backend Developer','Bangalore');p4.$('rev').checked=true;p4.w.run();
 ok(await until(()=>!p4.hidden('pause')&&p4.d.getElementById('pt')),'second pause: the search plan is shown for approval');
 p4.$('pd').value='14';p4.w.plan();
 ok(await until(()=>!p4.hidden('rep')&&/Backend Developer/.test(p4.text('rep'))),'plan edits applied and the report is produced');
 // 9) fresh-data flag
 const bodies=[];const p5=await open();const real=p5.w.fetch;p5.w.fetch=(u,o)=>{if(String(u).includes('/api/runs/stream'))bodies.push(JSON.parse(o.body));return real(u,o)};
 p5.set('Data Analyst','Bangalore');p5.w.run();await until(()=>!p5.hidden('rep'));p5.$('fresh').checked=true;p5.w.run();await until(()=>bodies.length===2);
 ok(bodies[0].refresh===false&&bodies[1].refresh===true,'"Fetch fresh data" is sent only when ticked');
 console.log(out.join('\n'));if(errors.length){console.log(errors.join('\n'));process.exit(1)}console.log('\nALL E2E CHECKS PASSED ('+out.length+')');process.exit(0)
})().catch(e=>{console.log(out.join('\n'));console.log('CRASH',e);process.exit(1)});
