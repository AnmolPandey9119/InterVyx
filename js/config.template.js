// ════════════════════════════════════════════════
// Intervyx AI — Global Config
// (This is a template checked into git. The real value
// is injected at deploy time by build.js from the
// BACKEND_URL environment variable set in Vercel.)
// ════════════════════════════════════════════════

const BACKEND_URL = '__BACKEND_URL__';
const JOBS_URL = '__JOBS_URL__';
const INTERVIEWER_NAME = 'Arjun';

// Auth token (localStorage से आएगा, यहाँ सिर्फ़ initialize)
let authToken = localStorage.getItem('hv_token') || null;
let currentUser = JSON.parse(localStorage.getItem('hv_user') || 'null');

// Interview state
let currentInterviewId = null;
let selectedLanguage = 'english';

// Resume state
let resumeText = '';
let resumeFileName = '';
let resumeFileSize = 0;

// ────────────────────────────────────────────
// SERVER WAKE-UP
// The backend can be asleep after a quiet spell and needs about a minute to
// start. Three things hide that from the user:
//   1. ping it as soon as any page opens, so it starts waking immediately;
//   2. ping it every 10 minutes while a tab stays open;
//   3. retry failed reads (GET only) until it is up. POST/PUT/DELETE are never
//      retried, so nothing can be submitted or paid for twice.
// ────────────────────────────────────────────
(function () {
  const nativeFetch = window.fetch.bind(window);
  const RETRY_DELAYS_MS = [2000, 3000, 5000, 8000, 10000, 12000, 15000, 15000];
  const ping = () => nativeFetch(`${BACKEND_URL}/api/health`, { cache: 'no-store' }).catch(() => {});

  ping();
  setInterval(ping, 10 * 60 * 1000);

  window.fetch = async function (input, init) {
    const url = typeof input === 'string' ? input : '';
    const method = ((init && init.method) || 'GET').toUpperCase();
    // Coding job polling has its own retry logic, so it is left alone.
    const retryable = method === 'GET' && url.startsWith(`${BACKEND_URL}/api/`) && !url.includes('/api/coding/jobs/');
    if (!retryable) return nativeFetch(input, init);

    for (let attempt = 0; ; attempt++) {
      const last = attempt >= RETRY_DELAYS_MS.length;
      try {
        const res = await nativeFetch(input, init);
        if (last || ![502, 503, 504].includes(res.status)) return res;
      } catch (err) {
        if (last || (err && err.name === 'AbortError')) throw err;
      }
      await new Promise((resolve) => setTimeout(resolve, RETRY_DELAYS_MS[attempt]));
    }
  };
})();