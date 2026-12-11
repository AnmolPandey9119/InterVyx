/* ════════════════════════════════════════════════
   Intervyx — In-browser code execution engine
   File: js/code-runner.js

   Python and JavaScript run entirely in the candidate's own browser.
   C, C++ and Java now ALSO RUN in the browser (js/native-runner.js:
   Clang and javac+TeaVM compiled to WebAssembly, loaded on demand), but
   SUBMIT for C, C++ and Java is always compiled and graded on the server
   (real gcc / g++ / JDK, models/executor.py): hidden tests never reach
   the browser. If the browser engine is unavailable or cannot handle a
   program, Run quietly falls back to the server (job queue).

   IMPORTANT — this file only ever produces an *actual_output* string
   (plus error/timeout info) for a given (source_code, stdin) pair. It
   never sees or compares against expected_output. Hidden test cases'
   expected_output still lives only on the server (routes/coding.py),
   which is what actually grades a submission — same trust model as
   before, just with the compute moved client-side. See _grade_cases
   in routes/coding.py.

   Exposes: window.HVCodeRunner = {
     AVAILABLE_LANGUAGES: ['python', 'javascript', 'c', 'cpp', 'java'],
     submitsOnServer(languageId) -> bool // C/C++/Java: Submit is graded by the backend
     isServerSide(languageId)    -> bool // old name of submitsOnServer
     runsInBrowser(languageId)   -> bool // Run happens in this browser (false = ask the server)
     isAvailable(languageId) -> bool,
     preload(languageId) -> Promise<void>   // warm up Pyodide early
     run(languageId, sourceCode, stdin, timeoutMs) ->
       Promise<{ output: string, error: string|null, timed_out: boolean }>
       (C/C++/Java may throw an Error with .compileError (show it to the student)
        or .fallbackToServer (use the server for this Run))
     waitForJob(firstResponse, resend, onWaiting) -> finished server job (shared by coding.js / questionbank.js)
   }
   ════════════════════════════════════════════════ */

(function () {
  const BROWSER_LANGUAGES = ['python', 'javascript'];
  // C / C++ / Java: SUBMIT is compiled and graded on the backend (models/executor.py).
  // RUN happens in the browser when this browser can do it (native-runner.js).
  const SERVER_LANGUAGES = ['c', 'cpp', 'java'];
  const AVAILABLE_LANGUAGES = [...BROWSER_LANGUAGES, ...SERVER_LANGUAGES];
  const DEFAULT_TIMEOUT_MS = 8000; // mirrors the old CODE_RUN_TIMEOUT_SECONDS

  // ────────────────────────────────────────────
  // Python — Pyodide (WebAssembly CPython), loaded lazily from jsDelivr
  // so pages that never open the coding editor don't pay for it.
  // ────────────────────────────────────────────
  const PYODIDE_CDN = 'https://cdn.jsdelivr.net/pyodide/v0.26.4/full/';
  let pyodidePromise = null;

  function loadScript(src) {
    return new Promise((resolve, reject) => {
      const existing = document.querySelector(`script[data-hv-src="${src}"]`);
      if (existing) { existing.addEventListener('load', resolve); existing.addEventListener('error', reject); if (existing.dataset.hvLoaded) resolve(); return; }
      const s = document.createElement('script');
      s.src = src;
      s.dataset.hvSrc = src;
      s.onload = () => { s.dataset.hvLoaded = '1'; resolve(); };
      s.onerror = () => reject(new Error(`Couldn't load ${src}`));
      document.head.appendChild(s);
    });
  }

  async function getPyodide() {
    if (!pyodidePromise) {
      pyodidePromise = (async () => {
        await loadScript(`${PYODIDE_CDN}pyodide.js`);
        const pyodide = await window.loadPyodide({ indexURL: PYODIDE_CDN });
        return pyodide;
      })();
    }
    return pyodidePromise;
  }

  async function runPython(sourceCode, stdin, timeoutMs) {
    const pyodide = await withTimeout(getPyodide(), timeoutMs, 'Loading the Python runtime');

    // Feed stdin via a small in-memory line reader so `input()` in the
    // candidate's program works the same way it would reading real
    // stdin. Captures stdout/stderr separately, same shape Judge0 used
    // to give us (and JDoodle, notably, did not).
    pyodide.runPython(`
import sys, io
_hv_stdin_lines = ${JSON.stringify((stdin || '').split('\n'))}
_hv_stdin_iter = iter(_hv_stdin_lines)
def _hv_input(prompt=''):
    try:
        return next(_hv_stdin_iter)
    except StopIteration:
        raise EOFError('EOF when reading a line')
import builtins
builtins.input = _hv_input
sys.stdin = io.StringIO("\\n".join(_hv_stdin_lines))
_hv_stdout = io.StringIO()
_hv_stderr = io.StringIO()
`);
    pyodide.setStdout({ batched: (s) => { pyodide._hv_out = (pyodide._hv_out || '') + s + '\n'; } });
    pyodide.setStderr({ batched: (s) => { pyodide._hv_err = (pyodide._hv_err || '') + s + '\n'; } });
    pyodide._hv_out = '';
    pyodide._hv_err = '';

    let error = null;
    try {
      await withTimeout(pyodide.runPythonAsync(sourceCode), timeoutMs, 'Running your program');
    } catch (e) {
      error = (pyodide._hv_err || '') + String(e && e.message ? e.message : e);
    }
    return { output: pyodide._hv_out || '', error: error ? error.slice(0, 2000) : null, timed_out: false };
  }

  function withTimeout(promise, ms, label) {
    let timer;
    const timeout = new Promise((_, reject) => {
      timer = setTimeout(() => reject(Object.assign(new Error(`${label} took too long (possible infinite loop).`), { hvTimeout: true })), ms);
    });
    return Promise.race([promise, timeout]).finally(() => clearTimeout(timer));
  }

  // ────────────────────────────────────────────
  // JavaScript — runs inside a sandboxed Web Worker (its own thread,
  // no DOM/network/cookie access) so a candidate's code can't touch
  // the page it's being graded from. stdin is exposed as a global
  // `readLine()` helper plus a `stdinLines` array, since a Worker has
  // no real stdin. console.log output is captured as the program's
  // stdout.
  // ────────────────────────────────────────────
  const JS_WORKER_SRC = `
    let __lines = [];
    let __idx = 0;
    let __out = [];
    self.console = {
      log: (...args) => __out.push(args.map(String).join(' ')),
      error: (...args) => __out.push(args.map(String).join(' ')),
      warn: (...args) => __out.push(args.map(String).join(' ')),
      info: (...args) => __out.push(args.map(String).join(' ')),
    };
    function readLine() { return __idx < __lines.length ? __lines[__idx++] : null; }
    self.onmessage = async (e) => {
      __lines = e.data.stdin;
      __out = [];
      const stdinLines = __lines;
      let error = null;
      try {
        const fn = new Function('readLine', 'stdinLines', e.data.code);
        await fn(readLine, stdinLines);
      } catch (err) {
        error = String(err && err.stack ? err.stack : err).slice(0, 2000);
      }
      self.postMessage({ output: __out.join('\\n'), error });
    };
  `;

  function runJavaScript(sourceCode, stdin, timeoutMs) {
    return new Promise((resolve) => {
      const blob = new Blob([JS_WORKER_SRC], { type: 'application/javascript' });
      const url = URL.createObjectURL(blob);
      const worker = new Worker(url);
      let settled = false;

      const timer = setTimeout(() => {
        if (settled) return;
        settled = true;
        worker.terminate();
        URL.revokeObjectURL(url);
        resolve({ output: '', error: null, timed_out: true });
      }, timeoutMs);

      worker.onmessage = (e) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        worker.terminate();
        URL.revokeObjectURL(url);
        resolve({ output: e.data.output || '', error: e.data.error || null, timed_out: false });
      };
      worker.onerror = (e) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        worker.terminate();
        URL.revokeObjectURL(url);
        resolve({ output: '', error: String(e.message || 'Script error').slice(0, 2000), timed_out: false });
      };

      worker.postMessage({ code: sourceCode, stdin: (stdin || '').split('\n') });
    });
  }

  // ────────────────────────────────────────────
  // C / C++ / Java in the browser (js/native-runner.js, loaded on demand)
  // ────────────────────────────────────────────
  const SELF_DIR = new URL('.', (document.currentScript && document.currentScript.src) || location.href).href;
  let nativePromise = null;
  const brokenNative = {};   // languageId -> true once the browser engine failed to load (use the server from then on)

  function loadNative() {
    if (!nativePromise) {
      nativePromise = loadScript(new URL('native-runner.js', SELF_DIR).href).then(() => window.HVNative);
      nativePromise.catch(() => { nativePromise = null; });
    }
    return nativePromise;
  }

  // Quick yes/no without loading anything (the real engine re-checks).
  function nativeCapable(id) {
    if (window.INTERVYX_DISABLE_BROWSER_RUN) return false;
    if (typeof Worker === 'undefined' || typeof WebAssembly === 'undefined') return false;
    if (brokenNative[id]) return false;
    if (id === 'java') {
      try { return WebAssembly.validate(new Uint8Array([0, 97, 115, 109, 1, 0, 0, 0, 1, 5, 1, 95, 1, 120, 0])); } catch (e) { return false; }
    }
    if (navigator.deviceMemory && navigator.deviceMemory < 4) return false;   // small phones: use the server
    return true;
  }

  function runsInBrowser(id) {
    if (BROWSER_LANGUAGES.includes(id)) return true;
    return SERVER_LANGUAGES.includes(id) && nativeCapable(id);
  }

  async function runNative(id, sourceCode, stdin, timeoutMs) {
    const native = await loadNative().catch(() => {
      brokenNative[id] = true;
      throw Object.assign(new Error('Could not load the in-browser compiler.'), { fallbackToServer: true });
    });
    try {
      return await native.run(id, sourceCode, stdin, timeoutMs);
    } catch (e) {
      // The engine itself failed (not just "this program needs the real compiler"): stop trying it.
      if (e && e.fallbackToServer && !e.compileError) brokenNative[id] = true;
      throw e;
    }
  }

  // ────────────────────────────────────────────
  // Server jobs (C/C++/Java Run on the server, and every Submit): the server answers
  // 202 {job_id}; we long-poll GET /api/coding/jobs/{id}?wait=20.
  //   * unknown job (404: the server restarted) -> re-send the SAME request
  //   * short network drops are retried quietly
  // Returns { status: 'done', result } or { status: 'failed', error }.
  // ────────────────────────────────────────────
  async function waitForJob(first, resend, onWaiting) {
    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
    let jobId = first.job_id;
    let resends = 0, netFailures = 0;
    const startedAt = Date.now();
    if (onWaiting) onWaiting(first.queue_position);
    while (true) {
      if (Date.now() - startedAt > 6 * 60 * 1000) throw new Error('This is taking too long. Please try again in a minute.');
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
        if (!again.job_id) return { status: 'done', result: again };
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

  // ────────────────────────────────────────────
  // Public API
  // ────────────────────────────────────────────
  async function run(languageId, sourceCode, stdin, timeoutMs) {
    const ms = timeoutMs || DEFAULT_TIMEOUT_MS;
    if (languageId === 'python') {
      try {
        return await runPython(sourceCode, stdin, ms);
      } catch (e) {
        return { output: '', error: null, timed_out: !!(e && e.hvTimeout) };
      }
    }
    if (languageId === 'javascript') {
      return runJavaScript(sourceCode, stdin, ms);
    }
    if (SERVER_LANGUAGES.includes(languageId)) {
      if (!nativeCapable(languageId)) throw Object.assign(new Error(`${languageId} cannot run in this browser.`), { fallbackToServer: true });
      return runNative(languageId, sourceCode, stdin, timeoutMs);   // timeoutMs: engine defaults (3 s C/C++, 6 s Java)
    }
    throw new Error(`Unknown language: ${languageId}`);
  }

  window.HVCodeRunner = {
    AVAILABLE_LANGUAGES,
    isAvailable: (id) => AVAILABLE_LANGUAGES.includes(id),
    submitsOnServer: (id) => SERVER_LANGUAGES.includes(id),
    isServerSide: (id) => SERVER_LANGUAGES.includes(id),   // old name, same meaning
    runsInBrowser,
    preload: (id) => {
      if (id === 'python') return getPyodide();
      if (SERVER_LANGUAGES.includes(id) && nativeCapable(id)) {
        return loadNative().then((n) => n.prepare(id)).catch(() => { /* Run will fall back to the server */ });
      }
      return Promise.resolve();
    },
    run,
    waitForJob,
  };
})();