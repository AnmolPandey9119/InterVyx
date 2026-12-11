/* ════════════════════════════════════════════════
   Intervyx — C / C++ compiler worker (Clang compiled to WebAssembly)
   File: js/workers/clang-worker.js   (loaded as a MODULE worker by native-runner.js)

   Compiles C / C++ source into a WASI .wasm program INSIDE the candidate's
   browser (package @yowasp/clang, LLVM license, free). It only compiles;
   the program is run by wasm-run-worker.js. Nothing here talks to our server.
   Runs in its own worker so the page never freezes while compiling.
   ════════════════════════════════════════════════ */

let runClang = null;

// Competitive-programming code often does `#include <bits/stdc++.h>`, a GCC-only
// header the real server compiler (g++) accepts but libc++ does not have. This
// tiny stand-in keeps such programs working in the browser too.
const BITS_STDCXX = `#pragma once
#include <algorithm>
#include <array>
#include <bitset>
#include <cassert>
#include <cctype>
#include <cfloat>
#include <chrono>
#include <climits>
#include <cmath>
#include <complex>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <deque>
#include <forward_list>
#include <functional>
#include <iomanip>
#include <iostream>
#include <iterator>
#include <limits>
#include <list>
#include <map>
#include <memory>
#include <numeric>
#include <optional>
#include <queue>
#include <random>
#include <set>
#include <sstream>
#include <stack>
#include <string>
#include <string_view>
#include <tuple>
#include <type_traits>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <variant>
#include <vector>
`;

// 8 MB stack (like a normal Linux program) and at most 512 MB of memory, so a
// runaway program cannot eat the student's computer.
const LINK_FLAGS = ['-Wl,-z,stack-size=8388608', '-Wl,--max-memory=536870912'];

function decode(bytes) {
  return bytes ? new TextDecoder().decode(bytes) : '';
}

async function loadCompiler(sources, version) {
  let lastError = null;
  for (const root of sources) {
    try {
      const mod = await import(`${root}/@yowasp/clang@${version}/gen/bundle.js`);
      return mod.runClang || mod.runLLVM;
    } catch (e) {
      lastError = e;
    }
  }
  throw lastError || new Error('No toolchain source available');
}

self.onmessage = async (event) => {
  const m = event.data || {};
  try {
    if (m.cmd === 'init') {
      runClang = await loadCompiler(m.sources, m.version);
      // Warm up: the first real compile pays for unpacking the 100 MB toolchain,
      // so do a tiny one now while the student is still typing.
      try {
        await runClang(['clang', '--target=wasm32-wasip1', '-c', '-o', 'w.o', 'w.c'], { 'w.c': 'int w(void){return 0;}' },
          { stdout: null, stderr: null, fetchProgress: (p) => self.postMessage({ type: 'progress', done: p.doneLength, total: p.totalLength }) });
      } catch (e) { /* warm-up only */ }
      self.postMessage({ type: 'ready' });
      return;
    }

    if (m.cmd === 'compile') {
      const isCpp = m.lang === 'cpp';
      const file = isCpp ? 'main.cpp' : 'main.c';
      const args = [isCpp ? 'clang++' : 'clang', '--target=wasm32-wasip1', '-O1', '-w',
        ...(isCpp ? ['-std=c++17', '-fno-exceptions', '-Iinc'] : ['-std=gnu17']),
        ...LINK_FLAGS, '-o', 'a.wasm', file];
      const files = { [file]: m.source };
      if (isCpp) files.inc = { bits: { 'stdc++.h': BITS_STDCXX } };

      let stderr = '';
      try {
        const out = await runClang(args, files, {
          stdout: null,
          stderr: (b) => { if (b) stderr += decode(b); },
        });
        const wasm = out && out['a.wasm'];
        if (!wasm) throw new Error(stderr || 'The compiler produced no program.');
        const copy = new Uint8Array(wasm).buffer;
        self.postMessage({ type: 'compiled', id: m.id, wasm: copy }, [copy]);
      } catch (e) {
        // A normal compile error: clang exits with a non-zero code.
        const text = (stderr || (e && e.message) || 'Compilation failed').trim();
        self.postMessage({ type: 'compile-error', id: m.id, message: text.slice(0, 4000) });
      }
    }
  } catch (e) {
    self.postMessage({ type: 'internal-error', id: m.id, message: String((e && e.message) || e) });
  }
};