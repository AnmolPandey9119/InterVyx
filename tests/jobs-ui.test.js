/* Lightweight controller test: auto-load and poll, provider labels, XSS. */
const assert=require('node:assert/strict');
const vm=require('node:vm'); const fs=require('node:fs');
const code=fs.readFileSync(require('node:path').join(__dirname,'../js/jobs.js'),'utf8');
const element=value=>({value:value||'',textContent:'',innerHTML:'',disabled:false,hidden:true,addEventListener(type,fn){this[type]=fn;}});
const elements=Object.fromEntries(['jobsForm','jobsStatus','jobsResults','jobRole','jobLocation','jobType','jobDays','jobSort','jobSource','searchJobs','jobsAttribution','roleSuggestion','jobsSourceStatus'].map(n=>[n,element()]));
elements.jobType.value='any';elements.jobDays.value='14';elements.jobSort.value='relevance';elements.jobSource.value='all';
let mode='ok', poll, calls=0;
const jobs=[{title:'Junior Analyst <script>',company:'Example',location:'Noida',source:'Jooble',date_at:'2026-12-24T00:00:00Z',date_kind:'updated',feed_checked_at:'2026-12-25T00:00:00Z',apply_url:'https://in.jooble.org/jdp/1',contract_time:'full_time'},
  {title:'Remote Analyst',company:'Remote Example',source:'Jobicy',location:'APAC',remote:true,apply_url:'https://jobicy.com/jobs/2',date_kind:'posted',date_at:'2026-12-24T00:00:00Z'},
  {title:'Invalid listing',source:'Jobicy',apply_url:'javascript:alert(1)'},{title:'Wrong host',source:'Jobicy',apply_url:'https://evil.test/x'}];
const context={authToken:'test',BACKEND_URL:'https://local.test',document:{hidden:false,getElementById:id=>elements[id]},location:{search:'',href:''},
  window:{location:{href:''},setInterval(fn){poll=fn;}},URL,URLSearchParams,Date,
  fetch:async(url,init)=>{
    assert.equal(init.headers.Authorization,'Bearer test');
    if(url.endsWith('/suggestion'))return {ok:true,status:200,json:async()=>({role:'Data Analyst'})};
    calls++;
    assert.ok(url.includes('role=Data+Analyst'));
    return {ok:true,status:200,json:async()=>({status:mode,jobs:mode==='ok'?jobs:[],
      sources:[{source:'Jooble',state:'ok',available:true,checked_at:'2026-12-25T00:00:00Z'}]})};
  }};
(async()=>{vm.runInNewContext(code,context);await new Promise(resolve=>setImmediate(resolve));
  assert.equal(elements.jobRole.value,'Data Analyst');assert.equal(calls,1);
  assert.ok(elements.jobsResults.innerHTML.includes('Junior Analyst &lt;script&gt;'));
  assert.ok(elements.jobsResults.innerHTML.includes('Updated'));
  assert.ok(elements.jobsResults.innerHTML.includes('Remote Analyst'));
  assert.ok(!elements.jobsResults.innerHTML.includes('<script>'));
  assert.ok(!elements.jobsResults.innerHTML.includes('Invalid listing'));
  assert.ok(!elements.jobsResults.innerHTML.includes('Wrong host'));
  assert.ok(elements.jobsResults.innerHTML.includes('Source:'));
  assert.equal(elements.jobsAttribution.hidden,false);
  // Automatic poll of last submitted filters, not unsubmitted form edits.
  elements.jobRole.value='Unsaved edit';poll();await new Promise(resolve=>setImmediate(resolve));
  assert.equal(calls,2);context.document.hidden=true;poll();assert.equal(calls,2);
  context.document.hidden=false;elements.jobRole.value='Data Analyst';mode='warming_up';
  await elements.jobsForm.submit({preventDefault(){}});
  assert.equal(elements.jobsResults.innerHTML,'');
  assert.ok(elements.jobsStatus.textContent.includes('awaiting'));
  assert.equal(elements.jobsAttribution.hidden,true);
  assert.equal(elements.searchJobs.disabled,false);
  console.log('Jobs controller tests passed');
})().catch(e=>{console.error(e);process.exitCode=1;});
