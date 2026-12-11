/* ════════════════════════════════════════════════
   Intervyx — Coding Round page
   Python and JavaScript now compile/run right here in the browser
   (js/code-runner.js — Pyodide for Python, a sandboxed Web Worker for
   JavaScript), not through any external compiler API. This page asks
   /api/coding/questions/{id}/cases (routes/coding.py) for the stdin
   it needs, runs the candidate's code against it locally, then sends
   the resulting output back to /run or /submit for grading. Hidden
   test cases' expected_output is never sent to the browser — only
   their input is — same trust model as aptitude/questionbank.js, just
   with the execution step moved client-side.
   C, C++, and Java run on the SERVER through a job queue: Run/Submit
   answer 202 {job_id} straight away and this page long-polls
   GET /api/coding/jobs/{id}?wait=20 while showing "Running…" (nobody gets
   a "busy" error, they wait their turn).
   Submit is FINAL: one Submit per problem; the server refuses a second
   Submit for the same problem (HTTP 409).
   ════════════════════════════════════════════════ */

   if (!authToken) window.location.href = '/auth';

   let crSelectedTopic = '';
   let crSelectedDifficulty = '';
   let crSelectedCount = 3;
   let crSelectedLanguage = 'c';
   let crLanguages = []; // [{id, label, monaco_language}]
   
   let crAttemptId = null;
   let crQuestions = [];        // questions for the current round (no hidden test cases)
   let crCurrentIndex = 0;
   let crCodeByQuestion = {};   // questionId -> { language, code }
   let crSolvedMap = {};        // questionId -> { passed_count, total_count, is_solved }  (present = submitted = locked)
   let crSubmitIds = {};        // questionId -> client_request_id of the Submit in flight (same id on every retry)
   let crSecondsPerQuestion = 600; // 10 min/problem, matches the setup screen's hint
   let crSecondsRemaining = 0;
   let crTimerInterval = null;
   let crStartedAt = null;
   let crBusy = false;
   let crEditor = null;
   
   function escapeHtml(str) {
     const div = document.createElement('div');
     div.textContent = str ?? '';
     return div.innerHTML;
   }
   
   let toastTimer = null;
   function showToast(message, isError) {
     const toast = document.getElementById('hvToast');
     if (!toast) return;
     toast.textContent = message;
     toast.classList.toggle('error', !!isError);
     toast.classList.add('show');
     clearTimeout(toastTimer);
     toastTimer = setTimeout(() => toast.classList.remove('show'), isError ? 3500 : 2500);
   }
   
   async function apiGet(path) {
     const res = await fetch(`${BACKEND_URL}${path}`, {
       headers: { 'Authorization': `Bearer ${authToken}` }
     });
     if (!res.ok) throw new Error(`Request failed (${res.status})`);
     return res.json();
   }
   
   async function apiPost(path, body) {
     const res = await fetch(`${BACKEND_URL}${path}`, {
       method: 'POST',
       headers: { 'Authorization': `Bearer ${authToken}`, 'Content-Type': 'application/json' },
       body: JSON.stringify(body)
     });
     if (!res.ok) {
       const errBody = await res.json().catch(() => ({}));
       const d = errBody.detail;
       // Plan/quota blocks (402) come back as { error_code, message }.
       const err = new Error((d && typeof d === 'object' ? d.message : d) || `Request failed (${res.status})`);
       if (d && typeof d === 'object') err.code = d.error_code;
       err.status = res.status;
       throw err;
     }
     return res.json();
   }
   
   function showScreen(name) {
     document.getElementById('crSetupScreen').style.display = name === 'setup' ? '' : 'none';
     document.getElementById('crSolveScreen').style.display = name === 'solve' ? '' : 'none';
     document.getElementById('crResultsScreen').style.display = name === 'results' ? '' : 'none';
     document.getElementById('crLoadingWrap').style.display = name === 'loading' ? '' : 'none';
   }
   
   // ────────────────────────────────────────────
   // CodeMirror mode per language
   // ────────────────────────────────────────────
   const CM_MODE = {
     c: 'text/x-csrc',
     cpp: 'text/x-c++src',
     java: 'text/x-java',
     python: 'python',
     javascript: 'javascript',
   };
   
   // ────────────────────────────────────────────
   // Setup screen
   // ────────────────────────────────────────────
   // ────────────────────────────────────────────
   // Free-trial banner — free users get 2 Coding rounds in total.
   // GET /api/coding/access tells us how many are left; paid and
   // organization users are unlimited and see nothing. The backend
   // enforces the limit on /start regardless of this banner.
   // ────────────────────────────────────────────
   async function crRefreshAccess() {
     try {
       const a = await apiGet('/api/coding/access');
       const host = document.getElementById('crSetupScreen');
       const btn = document.getElementById('crStartBtn');
       let banner = document.getElementById('crTrialBanner');
       if (!host || a.unlimited) {
         if (banner) banner.remove();
         return;
       }
       if (!banner) {
         banner = document.createElement('div');
         banner.id = 'crTrialBanner';
         banner.style.cssText = 'margin:0 0 14px;padding:12px 16px;border-radius:10px;font-size:14px;line-height:1.5;border:1px solid';
         const card = host.querySelector('.cr-setup-card');
         if (card) card.parentNode.insertBefore(banner, card); else host.appendChild(banner);
       }
       if (a.can_start) {
         banner.style.background = 'rgba(99,102,241,.08)';
         banner.style.borderColor = 'rgba(99,102,241,.35)';
         banner.innerHTML = `🎟️ Free trial: <b>${a.remaining} of ${a.total}</b> Coding round${a.remaining === 1 ? '' : 's'} left.`;
       } else {
         banner.style.background = 'rgba(239,68,68,.08)';
         banner.style.borderColor = 'rgba(239,68,68,.35)';
         banner.innerHTML = `🔒 ${escapeHtml(a.message || 'Free Coding rounds used up.')} <a href="/dashboard?openPayment=1" style="font-weight:600">View plans →</a>`;
       }
     } catch (e) {
       console.warn('coding access check failed', e);
     }
   }

   async function loadTopicsForSetup() {
     try {
       const data = await apiGet('/api/questions/topics?category=coding');
       const select = document.getElementById('crTopicSelect');
       Object.keys(data.topics || {}).sort().forEach(topic => {
         const counts = data.topics[topic];
         const total = (counts.easy || 0) + (counts.medium || 0) + (counts.hard || 0);
         const opt = document.createElement('option');
         opt.value = topic;
         opt.textContent = `${topic.replace(/_/g, ' ')} (${total})`;
         select.appendChild(opt);
       });
     } catch (err) {
       console.error(err);
     }
   }
   
   async function loadLanguages() {
     try {
       const data = await apiGet('/api/coding/languages');
       crLanguages = data.languages || [];
     } catch (err) {
       console.error(err);
       crLanguages = [{ id: 'python', label: 'Python 3', monaco_language: 'python', available: true }];
     }
     const setupSelect = document.getElementById('crLanguageSelect');
     const editorSelect = document.getElementById('crEditorLangSelect');
     const optionsHtml = crLanguages.map(l => `<option value="${l.id}" ${l.available ? '' : 'disabled'}>${escapeHtml(l.label)}${l.available ? '' : ' (Coming soon)'}</option>`).join('');
     setupSelect.innerHTML = optionsHtml;
     editorSelect.innerHTML = optionsHtml;
     crSelectedLanguage = (crLanguages.find(l => l.available) || crLanguages[0])?.id || 'python';
     setupSelect.value = crSelectedLanguage;
   }
   
   document.getElementById('crTopicSelect').addEventListener('change', (e) => { crSelectedTopic = e.target.value; });
   document.getElementById('crDifficultySelect').addEventListener('change', (e) => { crSelectedDifficulty = e.target.value; });
   document.getElementById('crLanguageSelect').addEventListener('change', (e) => { crSelectedLanguage = e.target.value; });
   document.getElementById('crCountRow').addEventListener('click', (e) => {
     const chip = e.target.closest('.cr-count-chip');
     if (!chip) return;
     document.querySelectorAll('.cr-count-chip').forEach(c => c.classList.remove('active'));
     chip.classList.add('active');
     crSelectedCount = parseInt(chip.dataset.count, 10);
   });
   
   document.getElementById('crStartBtn').addEventListener('click', startRound);
   
   async function startRound() {
     const btn = document.getElementById('crStartBtn');
     btn.disabled = true;
     btn.textContent = 'Starting…';
   
     // Requested synchronously, before any await below — browsers only
     // honour a fullscreen request while it's still inside the original
     // click's "user gesture" window, which an await would otherwise break.
     if (typeof FullscreenGuard !== 'undefined') {
       FullscreenGuard.start({
         maxTabSwitches: 2,
         maxWindowBlur: 2,
         onWarn: (reason, count) => {
           if (reason === 'tab_switch') showToast(`⚠️ Tab switch detected (${count}/2) — stay on this page.`, true);
           else if (reason === 'window_blur') showToast(`⚠️ Window switch detected (${count}/2).`, true);
         },
         onTerminate: (reason) => terminateRoundForCheating(reason),
       });
     }
   
     try {
       const data = await apiPost('/api/coding/start', {
         topic: crSelectedTopic || null,
         difficulty: crSelectedDifficulty || null,
         count: crSelectedCount,
       });
   
       crAttemptId = data.attempt_id;
       crQuestions = data.questions;
       crCurrentIndex = 0;
       crCodeByQuestion = {};
       crSolvedMap = {};
       crSubmitIds = {};
       crStartedAt = Date.now();
   
       setupEditor();
       showScreen('solve');
       await renderProblem();
       startTimer();
     } catch (err) {
       console.error(err);
       if (typeof FullscreenGuard !== 'undefined') FullscreenGuard.stop();
       if (err.status === 402) {
         showToast(err.message, true);
         crRefreshAccess();
         setTimeout(() => { window.location.href = '/dashboard?openPayment=1'; }, 2200);
         return;
       }
       showToast(err.message || "Couldn't start the round. Try a different topic/difficulty.", true);
     } finally {
       btn.disabled = false;
       btn.textContent = 'Start Coding Round →';
     }
   }
   
   // ────────────────────────────────────────────
   // Cheating termination — fired by FullscreenGuard when the candidate
   // exceeds the fullscreen-exit / tab-switch / window-blur strikes.
   // Grades whatever was submitted so far (same aggregation as a normal
   // finish) but marks the attempt cheating_terminated on the backend so
   // My Reports and admin can tell the difference.
   // ────────────────────────────────────────────
   async function terminateRoundForCheating(reason) {
     if (crBusy) return;
     crBusy = true;
     clearInterval(crTimerInterval);
     saveCurrentCode();
     showScreen('loading');
   
     try {
       const result = await apiPost(`/api/coding/${crAttemptId}/terminate`, {
         time_taken_seconds: Math.round((Date.now() - crStartedAt) / 1000),
         reason,
       });
       renderResults(result);
       showScreen('results');
     } catch (err) {
       console.error(err);
       showToast('Round ended due to an integrity violation.', true);
       showScreen('setup');
     } finally {
       crBusy = false;
     }
   }
   
   // ────────────────────────────────────────────
   // Timer — total budget across every problem in the round, same model
   // as the aptitude test (spend more time on hard ones if you want).
   // ────────────────────────────────────────────
   function startTimer() {
     crSecondsRemaining = crSecondsPerQuestion * crQuestions.length;
     updateTimerDisplay();
     clearInterval(crTimerInterval);
     crTimerInterval = setInterval(() => {
       crSecondsRemaining--;
       updateTimerDisplay();
       if (crSecondsRemaining <= 0) {
         clearInterval(crTimerInterval);
         showToast("Time's up — finishing your round.", false);
         finishRoundWhenIdle();
       }
     }, 1000);
   }
   
   // If a Run/Submit is still being graded when time runs out, let it land first.
   function finishRoundWhenIdle() {
     if (!crBusy) { finishRound(); return; }
     setTimeout(finishRoundWhenIdle, 500);
   }
   
   function updateTimerDisplay() {
     const el = document.getElementById('crTimer');
     const m = Math.floor(crSecondsRemaining / 60);
     const s = crSecondsRemaining % 60;
     el.textContent = `${m}:${String(s).padStart(2, '0')}`;
     el.classList.toggle('low', crSecondsRemaining <= 60);
   }
   
   // ────────────────────────────────────────────
   // Editor
   // ────────────────────────────────────────────
   function setupEditor() {
     if (crEditor) return;
     const textarea = document.getElementById('crCodeArea');
     crEditor = CodeMirror.fromTextArea(textarea, {
       lineNumbers: true,
       theme: 'dracula',
       mode: CM_MODE[crSelectedLanguage] || 'text/x-csrc',
       indentUnit: 4,
       tabSize: 4,
       indentWithTabs: false,
       matchBrackets: true,
       extraKeys: {
         Tab: (cm) => cm.replaceSelection('    ', 'end'),
       },
     });
   }
   
   async function loadStarterCode(questionId, language) {
     const data = await apiGet(`/api/coding/questions/${questionId}/starter?language=${language}`);
     return data.starter_code || '';
   }
   
   document.getElementById('crEditorLangSelect').addEventListener('change', async (e) => {
     const q = crQuestions[crCurrentIndex];
     const newLang = e.target.value;
     crSelectedLanguage = newLang;
     crEditor.setOption('mode', CM_MODE[newLang] || 'text/plain');
     window.HVCodeRunner.preload(newLang); // start loading the in-browser compiler while the student types
   
     const cached = crCodeByQuestion[q.id];
     if (cached && cached.language === newLang) {
       crEditor.setValue(cached.code);
       return;
     }
     try {
       const starter = await loadStarterCode(q.id, newLang);
       crEditor.setValue(starter);
       showToast('Switched language — starter code reloaded for this problem.', false);
     } catch (err) {
       console.error(err);
       crEditor.setValue('');
     }
   });
   
   document.getElementById('crResetBtn').addEventListener('click', async () => {
     const q = crQuestions[crCurrentIndex];
     if (!window.confirm('Reset this problem back to the starter code? Your current code here will be lost.')) return;
     try {
       const starter = await loadStarterCode(q.id, crSelectedLanguage);
       crEditor.setValue(starter);
     } catch (err) {
       console.error(err);
       showToast("Couldn't reload starter code.", true);
     }
   });
   
   // ────────────────────────────────────────────
   // Problem panel
   // ────────────────────────────────────────────
   function saveCurrentCode() {
     const q = crQuestions[crCurrentIndex];
     if (!q || !crEditor) return;
     crCodeByQuestion[q.id] = { language: crSelectedLanguage, code: crEditor.getValue() };
   }
   
   async function renderProblem() {
     const q = crQuestions[crCurrentIndex];
     const panel = document.getElementById('crProblemPanel');
   
     const samplesHtml = (q.sample_test_cases || []).map((tc, i) => `
       <div class="cr-sample-case">
         <div><b>Sample ${i + 1} — Input:</b></div>
         <div class="cr-sample-io">${escapeHtml(tc.input)}</div>
         <div><b>Expected output:</b></div>
         <div class="cr-sample-io">${escapeHtml(tc.expected_output)}</div>
       </div>
     `).join('') || '<div class="cr-hint">No sample cases for this problem.</div>';
   
     panel.innerHTML = `
       <div class="cr-q-tags">
         <span class="cr-topic-tag">${escapeHtml((q.topic || '').replace(/_/g, ' '))}</span>
         <span class="cr-diff cr-diff-${q.difficulty}">${escapeHtml(q.difficulty)}</span>
       </div>
       <div class="cr-q-prompt">${escapeHtml(q.prompt)}</div>
       ${q.constraints ? `<div class="cr-constraints"><b>Constraints:</b> ${escapeHtml(q.constraints)}</div>` : ''}
       <div class="cr-samples-title">Sample test cases</div>
       ${samplesHtml}
     `;
   
     // Language select + editor content
     document.getElementById('crEditorLangSelect').value = crSelectedLanguage;
     const cached = crCodeByQuestion[q.id];
     document.getElementById('crResultsWrap').innerHTML = '';
     if (cached) {
       crSelectedLanguage = cached.language;
       document.getElementById('crEditorLangSelect').value = cached.language;
       crEditor.setOption('mode', CM_MODE[cached.language] || 'text/x-csrc');
       crEditor.setValue(cached.code);
     } else {
       crEditor.setOption('mode', CM_MODE[crSelectedLanguage] || 'text/x-csrc');
       try {
         const starter = await loadStarterCode(q.id, crSelectedLanguage);
         crEditor.setValue(starter);
       } catch (err) {
         console.error(err);
         crEditor.setValue('');
       }
     }
   
     const submittedCount = crQuestions.filter(x => crSolvedMap[x.id]).length;
     document.getElementById('crProgressText').textContent = `Problem ${crCurrentIndex + 1} of ${crQuestions.length} · ${submittedCount} submitted`;
     document.getElementById('crProgressFill').style.width = `${(submittedCount / crQuestions.length) * 100}%`;
   
     renderQuestionNav();

     if (crSolvedMap[q.id]) renderResultBanner(crSolvedMap[q.id], true);
   
     setTimeout(() => crEditor.refresh(), 0);
   }
   
      // Question switcher: a pill per problem. Enabled only while that problem
   // is NOT submitted; submitted problems are locked (disabled).
   function renderQuestionNav() {
     const nav = document.getElementById('crQNav');
     if (!nav) return;
     nav.innerHTML = '<span class="cr-qnav-label">Problems</span>';
     crQuestions.forEach((qq, i) => {
       const submitted = !!crSolvedMap[qq.id];
       const btn = document.createElement('button');
       btn.type = 'button';
       btn.className = 'cr-qpill' + (i === crCurrentIndex ? ' active' : '') + (submitted ? ' submitted' : '');
       btn.textContent = submitted ? `${i + 1} ✓` : `${i + 1}`;
       btn.disabled = submitted;
       btn.title = submitted ? 'Already submitted — locked' : `Go to problem ${i + 1}`;
       btn.addEventListener('click', () => switchToQuestion(i));
       nav.appendChild(btn);
     });
   }

   async function switchToQuestion(i) {
     if (crBusy || i === crCurrentIndex) return;
     const target = crQuestions[i];
     if (!target || crSolvedMap[target.id]) return; // submitted → locked
     saveCurrentCode();
     crCurrentIndex = i;
     await renderProblem();
   }

   // Next problem that hasn't been submitted yet (wraps around), or -1.
   function nextUnsubmittedIndex() {
     const n = crQuestions.length;
     for (let step = 1; step <= n; step++) {
       const idx = (crCurrentIndex + step) % n;
       if (!crSolvedMap[crQuestions[idx].id]) return idx;
     }
     return -1;
   }

   document.getElementById('crFinishBtn').addEventListener('click', () => {
     const pending = crQuestions.filter(x => !crSolvedMap[x.id]).length;
     if (pending > 0 && !window.confirm(`${pending} problem${pending === 1 ? ' is' : 's are'} not submitted yet. Finish the round anyway? Unsubmitted problems will score 0.`)) return;
     finishRound();
   });
   
   // ────────────────────────────────────────────
   // Run / Submit
   // ────────────────────────────────────────────
   function renderCaseResults(results, { hideUnsolved } = {}) {
     return results.map((r, i) => {
       const label = r.is_sample ? `Sample ${i + 1}` : `Hidden case ${i + 1}`;
       const cls = r.passed ? 'pass' : 'fail';
       const icon = r.passed ? '✅' : '❌';
       let detail = '';
       if (r.is_sample) {
         detail = `
           <div class="cr-case-detail"><b>Input:</b>\n${escapeHtml(r.input || '')}
   <b>Expected:</b>\n${escapeHtml(r.expected_output || '')}
   <b>Your output:</b>\n${escapeHtml(r.actual_output || '(no output)')}</div>
         `;
       } else if (!r.passed) {
         detail = `<div class="cr-case-detail"><b>Your output:</b>\n${escapeHtml(r.actual_output || '(no output)')}</div>`;
       }
       if (r.error) {
         detail += `<div class="cr-case-detail">⚠️ ${escapeHtml(r.error)}</div>`;
       }
       return `
         <div>
           <div class="cr-case-row ${cls}">
             <span>${icon} ${label}</span>
             <span>${r.passed ? 'Passed' : 'Failed'}</span>
           </div>
           ${detail}
         </div>
       `;
     }).join('');
   }
   
   function renderResultBanner(summary, quiet) {
     const wrap = document.getElementById('crResultsWrap');
     const allPassed = summary.is_solved;
     const banner = `
       <div class="cr-result-banner ${allPassed ? 'pass' : 'fail'}">
         ${allPassed ? '✅ All test cases passed!' : `${summary.passed_count}/${summary.total_count} test cases passed`}
       </div>
     `;
     if (quiet) {
       wrap.innerHTML = banner;
       return;
     }
     const compileHtml = summary.compile_error ? `<div class="cr-compile-error">${escapeHtml(summary.compile_error)}</div>` : '';
     wrap.innerHTML = banner + compileHtml + renderCaseResults(summary.results || []);
   }
   
   // Runs the candidate's current code, locally in the browser, against
   // every case in `cases` (each { case_id, input }). Returns the
   // { case_id, actual_output, error, timed_out } array the backend's
   // /run and /submit endpoints expect for grading.
   async function runCasesInBrowser(language, sourceCode, cases) {
     if (!window.HVCodeRunner.runsInBrowser(language)) return []; // this browser can't run it: the server does
     const out = [];
     for (const c of cases) {
       const r = await window.HVCodeRunner.run(language, sourceCode, c.input);
       out.push({ case_id: c.case_id, actual_output: r.output || '', error: r.error || null, timed_out: !!r.timed_out });
     }
     return out;
   }
   
   function newRequestId() {
     if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
     return 'r' + Date.now().toString(36) + Math.random().toString(36).slice(2, 12);
   }
   
   const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
   
   // ────────────────────────────────────────────
   // C / C++ / Java: the server answers 202 {job_id}; we long-poll the job.
   //   * while waiting the page keeps showing "Running…" (never "busy")
   //   * unknown job (404: the server restarted) -> re-send the SAME request
   //     (same client_request_id, so it can never be saved twice)
   //   * short network drops are retried quietly
   // Returns the finished job: { status: 'done', result } or { status: 'failed', error }.
   // ────────────────────────────────────────────
   async function crWaitForJob(first, resend, onWaiting) {
     let jobId = first.job_id;
     let resends = 0, netFailures = 0;
     const startedAt = Date.now();
     if (onWaiting) onWaiting(first.queue_position);
     while (true) {
       if (Date.now() - startedAt > 6 * 60 * 1000) {
         throw new Error('This is taking too long. Please try again in a minute.');
       }
       let res;
       try {
         res = await fetch(`${BACKEND_URL}/api/coding/jobs/${encodeURIComponent(jobId)}?wait=20`, {
           headers: { 'Authorization': `Bearer ${authToken}` }
         });
       } catch (netErr) {
         if (++netFailures > 8) throw new Error('Connection problem. Please check your internet and try again.');
         await sleep(Math.min(5000, 1000 * netFailures));
         continue;
       }
       netFailures = 0;
       if (res.status === 404) {
         if (++resends > 3) throw new Error('The server was restarted. Please try again.');
         const again = await resend();
         if (!again.job_id) return { status: 'done', result: again };   // it had already been saved
         jobId = again.job_id;
         continue;
       }
       if (res.status === 401) { window.location.href = '/auth'; throw new Error('Please log in again.'); }
       if (!res.ok) {
         if (++netFailures > 8) throw new Error(`Request failed (${res.status})`);
         await sleep(2000);
         continue;
       }
       const body = await res.json();
       if (body.status === 'done' || body.status === 'failed') return body;
       if (onWaiting) onWaiting(body.queue_position);
     }
   }
   
   function waitingText(position, what) {
     if (position && position > 0) {
       return `Waiting in line — ${position} ahead of you. ${what} will start automatically, no need to click again.`;
     }
     return `${what}… (compiling on the server — can take a few seconds)`;
   }
   
   function setRunSubmitDisabled(disabled) {
     document.getElementById('crRunBtn').disabled = disabled;
     document.getElementById('crSubmitBtn').disabled = disabled;
   }
   
   // ────────────────────────────────────────────
   // RUN. Python / JavaScript always run in this browser. C / C++ / Java ALSO run in
   // this browser (WebAssembly compilers, js/native-runner.js) so 100 students can press
   // Run at once and the server pays nothing. If the browser cannot (old browser, low
   // memory, a program that needs the real compiler) the Run quietly goes to the server
   // (job queue). SUBMIT is different: C / C++ / Java are always graded on the server.
   // ────────────────────────────────────────────
   let crForceServerRun = false;   // set by the "Run on server" button

   // First-use messages from the in-browser compilers ("Downloading the compiler… 40%").
   window.addEventListener('hv-toolchain-progress', (ev) => {
     const hint = document.getElementById('crBrowserHint');
     if (hint && ev.detail && ev.detail.message) hint.textContent = ev.detail.message;
   });

   function hintHtml(text, id) {
     return `<div class="cr-hint" ${id ? `id="${id}"` : ''} style="padding:1rem 0;">${escapeHtml(text)}</div>`;
   }

   // After a Run that happened in the browser: the note + a button to double-check on the real compiler.
   function serverRunFooter(language) {
     if (!window.HVCodeRunner.submitsOnServer(language)) return '';
     return `<div class="cr-hint" style="margin-top:0.75rem;text-align:left;">Ran in your browser. Submit is graded on the server with the real compiler, which can behave slightly differently (for example <code>long</code> is 32-bit in the browser).
       <button class="secondary-btn" id="crRunServerBtn" style="margin-left:0.5rem;">Run on server</button></div>`;
   }

   function wireServerRunButton() {
     const b = document.getElementById('crRunServerBtn');
     if (b) b.onclick = () => { crForceServerRun = true; document.getElementById('crRunBtn').click(); };
   }

   document.getElementById('crRunBtn').addEventListener('click', async () => {
     if (crBusy) return;
     if (!window.HVCodeRunner.isAvailable(crSelectedLanguage)) {
       showToast('That language is not supported yet.', true);
       return;
     }
     crBusy = true;
     const btn = document.getElementById('crRunBtn');
     setRunSubmitDisabled(true);
     btn.textContent = 'Running…';

     const q = crQuestions[crCurrentIndex];
     const language = crSelectedLanguage;
     const forcedServer = crForceServerRun;
     crForceServerRun = false;
     let serverSide = forcedServer || !window.HVCodeRunner.runsInBrowser(language);
     let ranOnServerBecause = forcedServer ? 'You asked for the server.' : '';
     const wrap = document.getElementById('crResultsWrap');
     wrap.innerHTML = hintHtml(serverSide ? 'Running your code on the server… (compiling can take a few seconds)' : 'Running your code against sample cases…', 'crBrowserHint');

     try {
       const sourceCode = crEditor.getValue();
       let clientResults = [];
       if (!serverSide) {
         const { cases } = await apiGet(`/api/coding/questions/${q.id}/cases?mode=run`);
         try {
           clientResults = await runCasesInBrowser(language, sourceCode, cases);
         } catch (e) {
           if (e && e.fallbackToServer) {
             // This browser (or this program) needs the real compiler: use the server instead.
             serverSide = true;
             clientResults = [];
             ranOnServerBecause = 'Ran on the server with the full compiler.';
             wrap.innerHTML = hintHtml('Running your code on the server… (compiling can take a few seconds)', 'crBrowserHint');
           } else if (e && e.compileError) {
             // A real compile error from the in-browser compiler: show it, nothing to send to the server.
             wrap.innerHTML = `<div class="cr-result-banner fail">Compile error</div><div class="cr-compile-error">${escapeHtml(e.compileError)}</div>` + serverRunFooter(language);
             wireServerRunButton();
             return;
           } else {
             throw e;
           }
         }
       }
       const send = () => apiPost(`/api/coding/questions/${q.id}/run`, {
         language, source_code: sourceCode, results: clientResults,
       });
       let result = await send();
       if (result.job_id) {
         const job = await window.HVCodeRunner.waitForJob(result, send, (pos) => {
           wrap.innerHTML = hintHtml(waitingText(pos, 'Running your code'));
         });
         if (job.status !== 'done') {
           wrap.innerHTML = '';
           showToast(job.error || "Couldn't run your code. Please try again.", true);
           return;
         }
         result = job.result;
       }
       const banner = `<div class="cr-result-banner ${result.passed_count === result.total_count ? 'pass' : 'fail'}">${result.passed_count}/${result.total_count} sample case${result.total_count === 1 ? '' : 's'} passed</div>`;
       const compileHtml = result.compile_error ? `<div class="cr-compile-error">${escapeHtml(result.compile_error)}</div>` : '';
       const viaNote = serverSide && ranOnServerBecause ? `<div class="cr-hint" style="text-align:left;">${escapeHtml(ranOnServerBecause)}</div>` : '';
       wrap.innerHTML = banner + compileHtml + viaNote + renderCaseResults(result.results || []) + (serverSide ? '' : serverRunFooter(language));
       wireServerRunButton();
     } catch (err) {
       console.error(err);
       wrap.innerHTML = '';
       // 429 = "please wait N seconds" / daily fair-use limit: the server's message is already friendly.
       showToast(err.message || "Couldn't run your code. Please try again.", true);
     } finally {
       crBusy = false;
       setRunSubmitDisabled(false);
       btn.textContent = '▶ Run';
     }
   });
   
   // Moves on after a recorded Submit (shared by the normal path and the 409 path).
   // The problem is marked as submitted (locked) right away.
   function crAfterRecorded(btn, message, isError, savedResult) {
     const q = crQuestions[crCurrentIndex];
     crSolvedMap[q.id] = savedResult || { passed_count: 0, total_count: 0, is_solved: false, locked: true };
     const nextIdx = nextUnsubmittedIndex();
     renderQuestionNav(); // lock this problem's pill right away
     btn.textContent = 'Recorded — Moving on…';
     showToast(message, isError);
     setTimeout(() => {
       crBusy = false;
       setRunSubmitDisabled(false);
       btn.textContent = 'Submit ✓';
       if (nextIdx === -1) {
         finishRound();
       } else {
         crCurrentIndex = nextIdx;
         renderProblem();
       }
     }, 1400);
   }
   
   // Submit is final: ask for confirmation first (modal), then doSubmit().
   document.getElementById('crSubmitBtn').addEventListener('click', () => {
     if (crBusy) return;
     document.getElementById('crConfirmOverlay').classList.add('show');
   });
   document.getElementById('crConfirmCancel').addEventListener('click', () => {
     document.getElementById('crConfirmOverlay').classList.remove('show');
   });
   document.getElementById('crConfirmOk').addEventListener('click', () => {
     document.getElementById('crConfirmOverlay').classList.remove('show');
     doSubmit();
   });
   
   async function doSubmit() {
     if (crBusy) return;
     if (!window.HVCodeRunner.isAvailable(crSelectedLanguage)) {
       showToast('That language is not supported yet.', true);
       return;
     }
     crBusy = true;
     const btn = document.getElementById('crSubmitBtn');
     setRunSubmitDisabled(true);
     btn.textContent = 'Grading…';
   
     const q = crQuestions[crCurrentIndex];
     const language = crSelectedLanguage;
     const serverSide = window.HVCodeRunner.isServerSide(language);
     const wrap = document.getElementById('crResultsWrap');
     wrap.innerHTML = '<div class="cr-hint" style="padding:1rem 0;">Running your code against every test case…</div>';
   
     // ONE id per Submit. The same id is re-used if this click has to be retried,
     // so the server can never save two rows for one problem.
     if (!crSubmitIds[q.id]) crSubmitIds[q.id] = newRequestId();
     const requestId = crSubmitIds[q.id];
   
     try {
       const sourceCode = crEditor.getValue();
       let clientResults = [];
       if (!serverSide) {
         const { cases } = await apiGet(`/api/coding/questions/${q.id}/cases?mode=submit`);
         clientResults = await runCasesInBrowser(language, sourceCode, cases);
       }
       const timeTaken = Math.round((Date.now() - crStartedAt) / 1000);
       const send = () => apiPost(`/api/coding/questions/${q.id}/submit`, {
         language,
         source_code: sourceCode,
         results: clientResults,
         attempt_id: crAttemptId,
         time_taken_seconds: timeTaken,
         client_request_id: requestId,
       });
       let result = await send();
       if (result.job_id) {
         const job = await crWaitForJob(result, send, (pos) => {
           wrap.innerHTML = `<div class="cr-hint" style="padding:1rem 0;">${escapeHtml(waitingText(pos, 'Grading your answer'))}</div>`;
         });
         if (job.status !== 'done') {
           // A failed Submit does NOT use up the one Submit: the student can try again.
           wrap.innerHTML = '';
           showToast((job.error || "Couldn't grade your code.") + ' You can press Submit again.', true);
           return finishSubmitUi(btn);
         }
         result = job.result;
       }
   
       saveCurrentCode();
       renderResultBanner(result, false);
   
       if (result.recorded === false) {
         // Compile error and the owner chose "a typo doesn't use up the Submit".
         showToast('Your code did not compile. This did NOT use your Submit — fix it and Submit again.', true);
         return finishSubmitUi(btn);
       }
   
       // Recorded — move on automatically. A short pause lets the candidate
       // actually see the pass/fail banner before the next problem replaces it.
       delete crSubmitIds[q.id];
       crAfterRecorded(
         btn,
         result.is_solved ? '✅ Solved! Your answer is recorded.' : `${result.passed_count}/${result.total_count} test cases passed — answer recorded.`,
         !result.is_solved,
         result
       );
       return; // crBusy/btn reset happens inside crAfterRecorded's timeout
     } catch (err) {
       console.error(err);
       if (err.status === 409) {
         // The server already has this problem's answer (a re-sent request, a refresh...).
         delete crSubmitIds[q.id];
         wrap.innerHTML = '';
         crAfterRecorded(btn, err.message || 'You have already submitted this problem.', true);
         return;
       }
       wrap.innerHTML = '';
       showToast(err.message || "Couldn't submit your code. Please try again.", true);
     }
     finishSubmitUi(btn);
   }
   
   function finishSubmitUi(btn) {
     crBusy = false;
     setRunSubmitDisabled(false);
     btn.textContent = 'Submit ✓';
   }
   
   // ────────────────────────────────────────────
   // Finish round → results screen
   // ────────────────────────────────────────────
   async function finishRound() {
     if (crBusy) return;
     crBusy = true;
     if (typeof FullscreenGuard !== 'undefined') FullscreenGuard.stop();
     saveCurrentCode();
     clearInterval(crTimerInterval);
     showScreen('loading');
   
     try {
       const result = await apiPost(`/api/coding/${crAttemptId}/finish`, {
         time_taken_seconds: Math.round((Date.now() - crStartedAt) / 1000),
       });
       renderResults(result);
       showScreen('results');
     } catch (err) {
       console.error(err);
       showToast(err.message || "Couldn't finish the round. Please try again.", true);
       showScreen('solve');
     } finally {
       crBusy = false;
     }
   }
   
   function scoreColor(pct) {
     if (pct >= 70) return 'var(--hv-success)';
     if (pct >= 40) return 'var(--hv-warning)';
     return 'var(--hv-error-light)';
   }
   
   function formatDuration(seconds) {
     if (seconds == null) return '—';
     const m = Math.floor(seconds / 60);
     const s = seconds % 60;
     return m > 0 ? `${m}m ${s}s` : `${s}s`;
   }
   
   function renderResults(result) {
     const wrap = document.getElementById('crResultsScreen');
     const color = scoreColor(result.score_percent);
     const terminated = result.status === 'cheating_terminated';
     const terminatedBanner = terminated ? `
       <div class="cr-result-banner fail" style="margin-bottom:1rem;">
         🚨 Round Ended Early — Integrity Violation Flagged
       </div>
     ` : '';
   
     const reviewHtml = result.questions.map((q, i) => `
       <div class="cr-review-card">
         <div class="cr-q-tags">
           <span class="cr-topic-tag">${escapeHtml((q.topic || '').replace(/_/g, ' '))}</span>
           <span class="cr-diff cr-diff-${q.difficulty}">${escapeHtml(q.difficulty)}</span>
           <span class="cr-diff" style="background:${q.is_solved ? 'rgba(34,197,94,0.12)' : 'rgba(239,68,68,0.12)'}; color:${q.is_solved ? 'var(--hv-success)' : 'var(--hv-error-light)'}">
             ${q.attempted ? (q.is_solved ? '✅ Solved' : `❌ ${q.passed_count}/${q.total_count} passed`) : '— Not attempted'}
           </span>
         </div>
         <div class="cr-q-prompt" style="font-size:1.02rem;">Q${i + 1}. ${escapeHtml(q.prompt)}</div>
         ${q.attempted ? `
           <div class="cr-hint" style="text-align:left; margin-top:0.5rem;">Language: ${escapeHtml(q.language)}</div>
           <pre class="cr-case-detail">${escapeHtml(q.source_code || '')}</pre>
         ` : ''}
       </div>
     `).join('');
   
     wrap.innerHTML = `
       ${terminatedBanner}
       <div class="cr-results-summary">
         <div class="cr-score-ring" style="color:${color}">${result.score_percent}%</div>
         <div class="cr-score-sub">${result.solved_count} of ${result.total_questions} problems fully solved</div>
         <div class="cr-stats-row">
           <div class="cr-stat-chip">
             <div class="cr-stat-chip-value" style="color:${color}">${result.solved_count}/${result.total_questions}</div>
             <div class="cr-stat-chip-label">Solved</div>
           </div>
           <div class="cr-stat-chip">
             <div class="cr-stat-chip-value" style="color:#818cf8">${formatDuration(result.time_taken_seconds)}</div>
             <div class="cr-stat-chip-label">Time Taken</div>
           </div>
           <div class="cr-stat-chip">
             <div class="cr-stat-chip-value" style="color:#ec4899">${escapeHtml(result.difficulty || 'Mixed')}</div>
             <div class="cr-stat-chip-label">Difficulty</div>
           </div>
         </div>
         <div class="cr-results-actions">
           <button class="secondary-btn" onclick="window.location.href='/history'">View in My Reports</button>
           <button class="start-btn" onclick="resetToSetup()">Start Another Round</button>
         </div>
       </div>
       <div class="cr-review-title">📋 Problem Review</div>
       ${reviewHtml}
     `;
     window.scrollTo({ top: 0, behavior: 'smooth' });
   }
   
   function resetToSetup() {
     if (typeof FullscreenGuard !== 'undefined') FullscreenGuard.stop();
     crAttemptId = null;
     crQuestions = [];
     crCodeByQuestion = {};
     crSolvedMap = {};
     crSubmitIds = {};
     crCurrentIndex = 0;
     showScreen('setup');
     crRefreshAccess();
   }
   
   // ────────────────────────────────────────────
   // Init
   // ────────────────────────────────────────────
   (async function init() {
     await loadLanguages();
     loadTopicsForSetup();
     crRefreshAccess();
     window.HVCodeRunner.preload(crSelectedLanguage); // warm up Pyodide in the background if needed
   })();