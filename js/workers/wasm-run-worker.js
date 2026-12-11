/* ════════════════════════════════════════════════
   Intervyx — runs ONE compiled C/C++ program (WASI) in its own worker
   File: js/workers/wasm-run-worker.js   (MODULE worker, started by native-runner.js)

   A fresh worker per test case: the page can kill it (terminate) when the
   program loops forever, and the program can never touch the page, the
   cookies, the network or the login token: a WASI program only sees the
   stdin text we give it.
   ════════════════════════════════════════════════ */

const MAX_OUTPUT_BYTES = 2_000_000; // stop a program that prints endlessly

async function loadShim(sources, version) {
  let lastError = null;
  for (const root of sources) {
    try {
      return await import(`${root}/@bjorn3/browser_wasi_shim@${version}/dist/index.js`);
    } catch (e) {
      lastError = e;
    }
  }
  throw lastError || new Error('No WASI source available');
}

self.onmessage = async (event) => {
  const m = event.data || {};
  try {
    const { WASI, File, OpenFile, ConsoleStdout } = await loadShim(m.sources, m.wasiVersion);
    const out = [];
    const err = [];
    let total = 0;
    const sink = (list) => (chunk) => {
      total += chunk.length;
      if (total > MAX_OUTPUT_BYTES) throw new Error('OUTPUT_LIMIT');
      list.push(chunk.slice());
    };
    const stdin = new File(new TextEncoder().encode(m.stdin || ''));
    const wasi = new WASI(['program'], [], [new OpenFile(stdin), new ConsoleStdout(sink(out)), new ConsoleStdout(sink(err))]);
    const module = await WebAssembly.compile(m.wasm);
    const instance = await WebAssembly.instantiate(module, { wasi_snapshot_preview1: wasi.wasiImport });

    let exitCode = 0;
    let trap = null;
    try {
      exitCode = wasi.start(instance);
    } catch (e) {
      trap = String((e && e.message) || e);
      exitCode = 1;
    }
    const join = (list) => {
      const all = new Uint8Array(list.reduce((n, c) => n + c.length, 0));
      let at = 0;
      for (const c of list) { all.set(c, at); at += c.length; }
      return new TextDecoder().decode(all);
    };
    self.postMessage({ type: 'done', stdout: join(out), stderr: join(err), exitCode, trap });
  } catch (e) {
    self.postMessage({ type: 'internal-error', message: String((e && e.message) || e) });
  }
};