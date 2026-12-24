/* Intervyx — ATS Resume Check page. Talks to POST /api/ats/analyze. */
(function () {
    if (!authToken) { window.location.href = '/auth'; return; }
  
    const $ = (id) => document.getElementById(id);
    const esc = (s) => { const d = document.createElement('div'); d.textContent = s ?? ''; return d.innerHTML; };
    const CDN = 'https://cdnjs.cloudflare.com/ajax/libs/';
  
    function loadScript(src) {
      return new Promise((resolve, reject) => {
        const s = document.createElement('script');
        s.src = src; s.onload = resolve;
        s.onerror = () => reject(new Error('Could not load the file reader. Check your connection.'));
        document.head.appendChild(s);
      });
    }
  
    async function readResume(file) {
      if (file.size > 5 * 1024 * 1024) throw new Error('File is too large (max 5 MB).');
      const name = file.name.toLowerCase();
      if (name.endsWith('.txt')) return file.text();
      const data = await file.arrayBuffer();
      if (name.endsWith('.docx')) {
        if (!window.mammoth) await loadScript(CDN + 'mammoth/1.7.0/mammoth.browser.min.js');
        return (await window.mammoth.extractRawText({ arrayBuffer: data })).value;
      }
      if (!name.endsWith('.pdf')) throw new Error('Use a PDF, DOCX or TXT file.');
      if (!window.pdfjsLib) await loadScript(CDN + 'pdf.js/3.11.174/pdf.min.js');
      window.pdfjsLib.GlobalWorkerOptions.workerSrc = CDN + 'pdf.js/3.11.174/pdf.worker.min.js';
      const pdf = await window.pdfjsLib.getDocument({ data }).promise;
      let text = '';
      for (let i = 1; i <= pdf.numPages; i++) {
        const content = await (await pdf.getPage(i)).getTextContent();
        // keep line breaks, so section headings can be detected
        text += content.items.map((it) => it.str + (it.hasEOL ? '\n' : '')).join('') + '\n';
      }
      return text;
    }
  
    const list = (title, items) => items.length
      ? `<div class="ats-card"><h2>${title}</h2><ul>${items.map((t) => `<li>${esc(t)}</li>`).join('')}</ul></div>` : '';
    const chips = (items) => items.map((k) => `<span class="ats-chip">${esc(k)}</span>`).join('') || '<span class="ats-muted">None</span>';
  
    function render(r) {
      const fixes = r.checks.filter((c) => !c.passed).map((c) => c.tip);
      $('atsResult').innerHTML =
        `<div class="ats-card"><div class="ats-score">${r.score}/100</div>
          <div class="ats-muted">Format ${r.format_score}${r.keyword_score === null ? '' : ', keyword match ' + r.keyword_score}.
          This is a practice estimate; every company's system is different.</div>
          ${r.ai_available ? '' : '<p>Keyword review is unavailable right now, so this score covers format only.</p>'}</div>` +
        (r.ai_available ? `<div class="ats-card"><h2>Keywords found</h2>${chips(r.matched)}
          <h2>Missing (add only if you really have the skill)</h2>${chips(r.missing)}</div>` : '') +
        list('Fix these', fixes) + list('How to make it stronger', r.improvements) + list('What works', r.strengths);
    }
  
    $('atsBtn').addEventListener('click', async () => {
      const file = $('atsFile').files[0];
      const status = $('atsStatus');
      if (!file) { status.textContent = 'Choose your resume file first.'; return; }
      $('atsBtn').disabled = true;
      $('atsResult').innerHTML = '';
      status.textContent = 'Checking your resume…';
      try {
        const text = (await readResume(file)).trim();
        if (text.length < 200) throw new Error('Too little text found. A scanned image PDF cannot be read.');
        const res = await fetch(`${BACKEND_URL}/api/ats/analyze`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${authToken}` },
          body: JSON.stringify({
            resume_text: text.slice(0, 30000),
            target_role: $('atsRole').value.trim(),
            job_description: $('atsJd').value.trim(),
          }),
        });
        const body = await res.json().catch(() => ({}));
        if (res.status === 401) { window.location.href = '/auth'; return; }
        if (!res.ok) throw new Error(typeof body.detail === 'string' ? body.detail : 'Check failed. Please try again.');
        render(body);
        status.textContent = '';
      } catch (err) {
        status.textContent = err.message;
      } finally {
        $('atsBtn').disabled = false;
      }
    });
  })();