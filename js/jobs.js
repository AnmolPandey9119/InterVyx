/* Intervyx — shared, automatically refreshed Jooble/Jobicy catalogue.
   Every student search/poll is a read of Intervyx's cache, never a vendor call. */
(function () {
  'use strict';
  if (!authToken) { window.location.href='/auth'; return; }
  const $ = id => document.getElementById(id);
  const status = $('jobsStatus'), results = $('jobsResults');
  const sourceStatus = $('jobsSourceStatus');
  const headers = { Authorization: `Bearer ${authToken}` };
  const esc = s => String(s ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const sources = { Jooble: 'https://in.jooble.org/', Jobicy: 'https://jobicy.com/' };
  let activeFilters = null, busy = false;
  function safeUrl(value, provider) {
    try {
      const url = new URL(value), domain = provider === 'Jooble' ? 'jooble.org' : provider === 'Jobicy' ? 'jobicy.com' : null;
      if (!domain || url.protocol !== 'https:' || url.username || url.password) return null;
      return url.hostname===domain || url.hostname.endsWith('.'+domain) ? url.href : null;
    } catch (_) { return null; }
  }
  function formatDate(value, time=false) {
    const date = new Date(value);
    if (!value || !Number.isFinite(date.getTime())) return 'Not yet synced';
    if (time) return date.toLocaleString('en-IN', {day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'});
    return date.toLocaleDateString('en-IN',{day:'numeric',month:'short',year:'numeric'});
  }
  function render(jobs) {
    results.innerHTML = jobs.map(job=>{
      const url=safeUrl(job.apply_url,job.source);
      if (!url) return '';
      const dateLabel=job.date_kind==='updated'?'Updated':'Posted';
      const type=job.contract_time ? esc(job.contract_time.replaceAll('_',' ')) : '';
      return `<article class="career-job">
        <div class="career-job-meta"><span>${esc(job.remote?'Remote · '+(job.location||'Eligibility not specified'):job.location||'Location not specified')}</span>
          <span>${dateLabel} ${esc(formatDate(job.date_at))}</span></div>
        <h3>${esc(job.title)}</h3><p>${esc(job.company||'Company not specified')}</p>
        ${type?`<span class="career-tag">${type}</span>`:''}
        ${job.level?`<span class="career-tag">${esc(job.level)}</span>`:''}
        <p class="career-provider">Source: <a class="career-link" href="${sources[job.source]}" target="_blank" rel="noopener noreferrer">${esc(job.source)}</a>
        <span> · Feed synced ${esc(formatDate(job.feed_checked_at,true))}</span></p>
        <a class="career-apply" href="${esc(url)}" target="_blank" rel="noopener noreferrer">View &amp; apply on ${esc(job.source)} ↗</a>
      </article>`;
    }).join('');
  }
  function renderSources(states) {
    if (!Array.isArray(states)) {sourceStatus.textContent='';return;}
    sourceStatus.textContent = states.map(item=>{
      const source=String(item.source||'');
      if (!sources[source]) return '';
      if (item.state==='disabled') return source+': not enabled';
      if (!item.available) return source+': '+(item.state==='stale'?'last feed older than 24 hours; waiting for refresh':'awaiting a successful refresh');
      const suffix=item.state==='ok'?'':item.state==='refreshing'?' (refresh running)':' (last refresh delayed; showing previous snapshot)';
      return source+': synced '+formatDate(item.checked_at,true)+suffix;
    }).filter(Boolean).join('  •  ');
  }
  function selectedFilters() {
    const role=$('jobRole').value.trim();
    if (role && role.length<2) {status.textContent='Enter at least two characters, or leave the role empty.';return null;}
    return new URLSearchParams({role, location:$('jobLocation').value.trim(),category:$('jobType').value,
      days:$('jobDays').value,sort:$('jobSort').value,source:$('jobSource').value});
  }
  async function suggest() {
    const roleFromReport=new URLSearchParams(location.search).get('role');
    if(roleFromReport) {
      $('jobRole').value=roleFromReport.slice(0,120);
      $('roleSuggestion').textContent='Suggested from your interview report. Edit if needed.';
      return;
    }
    try {
      const res=await fetch(`${BACKEND_URL}/api/career/suggestion`,{headers});
      if ([401,403].includes(res.status)) {location.href='/auth';return;}
      if(!res.ok) throw new Error();
      const body=await res.json();
      if(body.role && !$('jobRole').value.trim()) {
        $('jobRole').value=String(body.role).slice(0,120);
        $('roleSuggestion').textContent='Suggested from your latest completed private-sector interview. You can change it.';
      } else $('roleSuggestion').textContent='Choose a target role or browse recent openings.';
    } catch (_) { $('roleSuggestion').textContent='Choose a target role or browse recent openings.'; }
  }
  async function runSearch(filters,automatic=false) {
    if (busy || !filters) return;
    busy=true; $('searchJobs').disabled=true;
    if (!automatic) {results.innerHTML=''; $('jobsAttribution').hidden=true; status.textContent='Checking the shared job catalogue…';}
    try {
      const res=await fetch(`${BACKEND_URL}/api/career/jobs?${filters}`,{headers,cache:'no-store'});
      if([401,403].includes(res.status)) {location.href='/auth';return;}
      if(!res.ok) throw new Error(res.status===429?'Too many searches. Please wait and try again.':'Job catalogue unavailable. Try later.');
      const body=await res.json();
      renderSources(body.sources);
      if (body.status!=='ok') {
        results.innerHTML=''; $('jobsAttribution').hidden=true;
        status.textContent = body.status==='not_configured'?'The selected source is not activated. Try another source or an official career portal.':
          body.status==='storage_unavailable'?'The job catalogue is temporarily unavailable. Official career portals remain available.':
          'The automated job catalogue is awaiting its first successful or next fresh sync. This page checks again automatically.';
        return;
      }
      const jobs=Array.isArray(body.jobs)?body.jobs.filter(j=>j&&safeUrl(j.apply_url,j.source)):[];
      $('jobsAttribution').hidden=false;
      render(jobs);
      status.textContent=jobs.length?`${jobs.length} recent matching opportunities from the shared catalogue.`:
        'No matching openings in the current catalogue. Try a broader role, source, city or date range; these feeds are not exhaustive.';
    } catch(err) {
      results.innerHTML=''; $('jobsAttribution').hidden=true; sourceStatus.textContent='';
      status.textContent=err.message||'Job search is unavailable. Official portals remain available.';
    } finally {busy=false;$('searchJobs').disabled=false;}
  }
  $('jobsForm').addEventListener('submit',event=>{
    event.preventDefault();
    if(busy) return;
    const filters=selectedFilters();
    if(filters) {activeFilters=filters;return runSearch(activeFilters);}
  });
  // First view automatically uses the suggested role. Form edits are not
  // silently submitted on subsequent polls; refresh the last submitted query.
  (async()=>{
    await suggest();
    if(!activeFilters) activeFilters=selectedFilters();
    await runSearch(activeFilters);
  })();
  window.setInterval(()=>{
    if(!document.hidden && activeFilters) runSearch(activeFilters,true);
  },180000); // cache-only every 3 minutes while the tab is visible
})();
