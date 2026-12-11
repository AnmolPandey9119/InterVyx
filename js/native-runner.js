/* ════════════════════════════════════════════════
   Intervyx — C / C++ / Java "Run" inside the candidate's browser
   File: js/native-runner.js   (loaded on demand by js/code-runner.js)

   WHAT THIS IS FOR
   "Run" (practice, sample cases) for C, C++ and Java now happens in the
   student's own browser, so it costs the server nothing and 100 students
   can press Run at once. "Submit" is NOT here: Submit is always compiled and
   graded on the server with the real gcc / g++ / JDK (models/executor.py),
   so hidden tests never reach the browser.

   ENGINES (all free and open source, loaded from a CDN only when needed, then cached)
     C / C++ : Clang + LLD compiled to WebAssembly (@yowasp/clang), the program
               is then run as a WASI module in its own worker.
     Java    : OpenJDK javac + TeaVM compiled to WebAssembly (@live-codes/java-wasm).

   SAFETY NET
   If the engine cannot load (no WebAssembly GC, low memory, CDN blocked, ...)
   or the program needs something the browser engine does not have (for example
   <bits/stdc++.h> style GCC-only extras, try/catch in C++), the error carries
   fallbackToServer = true and the page quietly uses the server for that Run.

   Exposes window.HVNative = { supported(lang), prepare(lang), run(lang, source, stdin, timeoutMs) }
   Progress for the UI: window event "hv-toolchain-progress" {detail:{lang,message}}.
   ════════════════════════════════════════════════ */

(function () {
  // Exact versions, pinned on purpose. Change them only after testing.
  const VERSIONS = { clang: '22.0.0-git20695-13', java: '0.1.0', wasi: '0.4.2' };
  // Tried in this order. Override with window.INTERVYX_TOOLCHAIN_SOURCES = ['/vendor/npm'] to self-host
  // (see tools/vendor_toolchains.sh).
  const DEFAULT_SOURCES = ['https://cdn.jsdelivr.net/npm', 'https://unpkg.com'];
  const sources = () => (Array.isArray(window.INTERVYX_TOOLCHAIN_SOURCES) && window.INTERVYX_TOOLCHAIN_SOURCES.length
    ? window.INTERVYX_TOOLCHAIN_SOURCES : DEFAULT_SOURCES);

  const SCRIPT_DIR = new URL('.', (document.currentScript && document.currentScript.src) || location.href).href;
  const WORKER_CLANG = new URL('workers/clang-worker.js', SCRIPT_DIR).href;
  const WORKER_RUN = new URL('workers/wasm-run-worker.js', SCRIPT_DIR).href;

  const LOAD_TIMEOUT_MS = 180000;     // first download of the compiler on a slow network
  const COMPILE_TIMEOUT_MS = 90000;
  const MAX_OUTPUT_CHARS = 20000;     // same cap the server applies

  function progress(lang, message) {
    try { window.dispatchEvent(new CustomEvent('hv-toolchain-progress', { detail: { lang, message } })); } catch (e) { /* ignore */ }
  }

  function fallback(message, extra) {
    return Object.assign(new Error(message), { fallbackToServer: true }, extra || {});
  }

  // ────────────────────────────────────────────
  // What this browser can do
  // ────────────────────────────────────────────
  function hasWasmGC() {
    try {
      // a tiny module that declares a GC struct type: valid only when WasmGC exists
      return WebAssembly.validate(new Uint8Array([0, 97, 115, 109, 1, 0, 0, 0, 1, 5, 1, 95, 1, 120, 0]));
    } catch (e) { return false; }
  }

  function supported(lang) {
    if (typeof Worker === 'undefined' || typeof WebAssembly === 'undefined') return false;
    if (window.INTERVYX_DISABLE_BROWSER_RUN) return false;
    if (lang === 'java') return hasWasmGC();
    if (lang === 'c' || lang === 'cpp') {
      // Clang needs a lot of memory; phones / very small laptops use the server instead.
      if (typeof navigator !== 'undefined' && navigator.deviceMemory && navigator.deviceMemory < 4) return false;
      return true;
    }
    return false;
  }

  // ────────────────────────────────────────────
  // C / C++
  // ────────────────────────────────────────────
  let clang = null;            // { worker, ready: Promise }
  const pending = new Map();   // compile id -> {resolve, reject}
  let nextId = 1;
  const compileCache = new Map(); // "lang\0source" -> Promise<ArrayBuffer>

  function startClang() {
    if (clang) return clang.ready;
    let worker;
    try {
      worker = new Worker(WORKER_CLANG, { type: 'module' });
    } catch (e) {
      return Promise.reject(fallback('This browser cannot start the in-browser compiler.'));
    }
    const ready = new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(fallback('The in-browser compiler took too long to download.')), LOAD_TIMEOUT_MS);
      worker.onmessage = (ev) => {
        const m = ev.data || {};
        if (m.type === 'ready') { clearTimeout(timer); resolve(); return; }
        if (m.type === 'progress') {
          if (m.total) progress('c', `Downloading the C/C++ compiler (first time only)… ${Math.min(99, Math.round((m.done / m.total) * 100))}%`);
          return;
        }
        if (m.type === 'internal-error' && !m.id) { clearTimeout(timer); reject(fallback('Could not load the in-browser compiler: ' + m.message)); return; }
        const job = pending.get(m.id);
        if (!job) return;
        pending.delete(m.id);
        if (m.type === 'compiled') job.resolve(m.wasm);
        else if (m.type === 'compile-error') job.reject(Object.assign(new Error('compile error'), { compileError: m.message }));
        else job.reject(fallback('In-browser compiler error: ' + m.message));
      };
      worker.onerror = (ev) => { clearTimeout(timer); reject(fallback('The in-browser compiler could not start.')); };
      progress('c', 'Preparing the C/C++ compiler (first time only)…');
      worker.postMessage({ cmd: 'init', sources: sources(), version: VERSIONS.clang });
    });
    clang = { worker, ready };
    ready.catch(() => { try { worker.terminate(); } catch (e) { /* ignore */ } clang = null; });
    return ready;
  }

  function resetClang() {
    if (clang) { try { clang.worker.terminate(); } catch (e) { /* ignore */ } }
    clang = null;
    pending.forEach((j) => j.reject(fallback('The in-browser compiler was restarted.')));
    pending.clear();
  }

  // Compile errors that only mean "the browser engine is missing something the
  // real g++ has": do not blame the student, ask the server instead.
  function looksLikeEngineLimit(text) {
    return /file not found|cannot use '(try|catch|throw)' with exceptions disabled|exceptions disabled|__cxa_|undefined symbol|wasm-ld|memory|ext\/pb_ds|unsupported/i.test(text);
  }

  async function compileNative(lang, source) {
    const key = lang + '\u0000' + source;
    if (compileCache.has(key)) return compileCache.get(key);
    const promise = (async () => {
      await startClang();
      progress(lang, 'Compiling in your browser…');
      const id = nextId++;
      const result = new Promise((resolve, reject) => {
        pending.set(id, { resolve, reject });
        clang.worker.postMessage({ cmd: 'compile', id, lang, source });
      });
      let timer;
      const timeout = new Promise((_, reject) => {
        timer = setTimeout(() => { resetClang(); reject(fallback('Compiling took too long in the browser.')); }, COMPILE_TIMEOUT_MS);
      });
      try {
        return await Promise.race([result, timeout]);
      } finally { clearTimeout(timer); }
    })();
    compileCache.set(key, promise);
    if (compileCache.size > 6) compileCache.delete(compileCache.keys().next().value);
    promise.catch(() => compileCache.delete(key));
    return promise;
  }

  function runWasm(wasmBuffer, stdin, timeoutMs) {
    return new Promise((resolve, reject) => {
      let worker;
      try {
        worker = new Worker(WORKER_RUN, { type: 'module' });
      } catch (e) { reject(fallback('This browser cannot run the program.')); return; }
      const done = (fn, v) => { clearTimeout(timer); try { worker.terminate(); } catch (e) { /* ignore */ } fn(v); };
      const timer = setTimeout(() => done(resolve, { timedOut: true }), timeoutMs);
      worker.onmessage = (ev) => {
        const m = ev.data || {};
        if (m.type === 'done') done(resolve, m);
        else done(reject, fallback('Could not run the program in the browser: ' + m.message));
      };
      worker.onerror = () => done(reject, fallback('Could not run the program in the browser.'));
      worker.postMessage({ wasm: wasmBuffer.slice(0), stdin, sources: sources(), wasiVersion: VERSIONS.wasi });
    });
  }

  async function runC(lang, source, stdin, timeoutMs) {
    let wasm;
    try {
      wasm = await compileNative(lang, source);
    } catch (e) {
      if (e && e.compileError) {
        if (looksLikeEngineLimit(e.compileError)) throw fallback('Needs the full compiler.', { compileError: e.compileError });
        throw e;                                   // a real compile error: show it to the student
      }
      throw e;
    }
    const r = await runWasm(wasm, stdin, timeoutMs);
    if (r.timedOut) return { output: '', error: null, timed_out: true };
    let error = null;
    if (r.exitCode !== 0 || r.trap) {
      error = r.trap && r.exitCode === 1 && !r.stderr
        ? 'Runtime error: the program crashed (for example an out-of-bounds access, division by zero or a failed assert).'
        : `Runtime error: exited with code ${r.exitCode}.`;
      if (r.stderr && r.stderr.trim()) error += '\n' + r.stderr.trim();
      if (r.trap && /OUTPUT_LIMIT/.test(r.trap)) error = 'Runtime error: the program printed too much output.';
      error = error.slice(0, 2000);
    }
    return { output: (r.stdout || '').slice(0, MAX_OUTPUT_CHARS), error, timed_out: false };
  }

  // ────────────────────────────────────────────
  // Java
  // ────────────────────────────────────────────
  let javaRuntime = null;
  let javaLoading = null;

  function loadScriptTag(src) {
    return new Promise((resolve, reject) => {
      const s = document.createElement('script');
      s.src = src;
      s.onload = resolve;
      s.onerror = () => reject(new Error('Could not load ' + src));
      document.head.appendChild(s);
    });
  }

  function startJava() {
    if (javaRuntime) return Promise.resolve(javaRuntime);
    if (javaLoading) return javaLoading;
    javaLoading = (async () => {
      let lastError = null;
      for (const root of sources()) {
        const base = `${root}/@live-codes/java-wasm@${VERSIONS.java}/dist/`;
        try {
          if (!window.JavaWasm) await loadScriptTag(base + 'java-wasm.iife.js');
          progress('java', 'Preparing the Java compiler (first time only)…');
          const rt = await Promise.race([
            window.JavaWasm.createRuntime({ baseUrl: base, onProgress: (p) => { if (p && p.stage === 'init') progress('java', 'Preparing the Java compiler (first time only)…'); } }),
            new Promise((_, rej) => setTimeout(() => rej(new Error('timeout')), LOAD_TIMEOUT_MS)),
          ]);
          javaRuntime = rt;
          return rt;
        } catch (e) { lastError = e; }
      }
      throw fallback('Could not load the in-browser Java compiler: ' + ((lastError && lastError.message) || 'unknown error'));
    })();
    javaLoading.catch(() => { javaLoading = null; });
    return javaLoading;
  }

  function resetJava() {
    if (javaRuntime) { try { javaRuntime.destroy(); } catch (e) { /* ignore */ } }
    javaRuntime = null;
    javaLoading = null;
  }

  // javac reports compile errors as "Main.java:4: <message>" on stderr and the
  // program never starts. (A program that ran and crashed prints no file:line.)
  function isJavaCompileError(r) {
    return !r.ok && /^\s*\w+\.java:\d+:/m.test(r.stderr || r.error || '');
  }

  // The Java engine gives no "program started" signal, so one total limit covers
  // javac + TeaVM (about 1-4 s) plus the program's own time (runLimitMs, like the server's 6 s).
  const JAVA_COMPILE_ALLOWANCE_MS = 9000;

  async function runJava(source, stdin, runLimitMs) {
    const rt = await startJava();
    progress('java', 'Compiling in your browser…');
    let timedOut = false;
    let timer = null;
    const stuck = new Promise((resolve) => {
      timer = setTimeout(() => { timedOut = true; resolve('TIMEOUT'); }, runLimitMs + JAVA_COMPILE_ALLOWANCE_MS);
    });
    let r;
    try {
      r = await Promise.race([rt.run(source, { input: stdin || '' }), stuck]);
    } finally {
      clearTimeout(timer);
    }
    if (timedOut || r === 'TIMEOUT') {
      resetJava();                                   // kill the stuck worker; the next Run starts a fresh one
      return { output: '', error: null, timed_out: true };
    }
    if (isJavaCompileError(r)) {
      const text = (r.stderr || r.error || '').trim();
      // The in-browser class library is a subset of the real JDK (for example no System.exit):
      // a missing class or method is not the student's fault, so ask the real JDK on the server.
      if (/cannot find symbol|package .* does not exist|does not exist/i.test(text)) {
        throw fallback('Needs the full JDK.', { compileError: text });
      }
      throw Object.assign(new Error('compile error'), { compileError: text.slice(0, 4000) });
    }
    let error = null;
    if (!r.ok || r.exitCode !== 0) {
      error = `Runtime error: exited with code ${r.exitCode}.`;
      const msg = (r.stderr || r.error || '').trim();
      if (msg) error += '\n' + msg;
      error = error.slice(0, 2000);
    }
    return { output: (r.stdout || r.output || '').slice(0, MAX_OUTPUT_CHARS), error, timed_out: false };
  }

  // ────────────────────────────────────────────
  // Public API
  // ────────────────────────────────────────────
  async function prepare(lang) {
    if (lang === 'java') { await startJava(); return; }
    if (lang === 'c' || lang === 'cpp') { await startClang(); }
  }

  async function run(lang, source, stdin, timeoutMs) {
    if (!supported(lang)) throw fallback('The browser cannot run ' + lang + '.');
    if (lang === 'java') return runJava(source, stdin, timeoutMs || 6000);   // 6 s of program time, like the server
    return runC(lang, source, stdin, timeoutMs || 3000);
  }

  window.HVNative = { supported, prepare, run, VERSIONS };
})();