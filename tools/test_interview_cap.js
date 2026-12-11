// Checks the interview question cap in the browser code (no browser needed):
//   node tools/test_interview_cap.js
// Loads js/interview/state.js and conversation.js into a fake browser, plays a
// whole interview with a fake AI, and checks: the 31st question is never
// requested, the 30th question's note says "FINAL", and the interview ends
// through endInterview() (the normal feedback flow).
const fs = require('fs');
const vm = require('vm');
const path = require('path');

const el = () => ({
  textContent: '', value: '', innerHTML: '', style: {}, disabled: false, dataset: {},
  classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
  addEventListener() {}, appendChild() {}, focus() {}, setAttribute() {},
});
const doc = { getElementById: () => el(), querySelector: () => el(), querySelectorAll: () => [], addEventListener() {}, createElement: () => el(), body: el() };
const ctx = {
  console, setTimeout, clearTimeout, setInterval: () => 0, clearInterval() {}, Date, Math, JSON, Promise,
  document: doc, BACKEND_URL: 'http://x', authToken: 't', currentUser: { name: 'Asha Rao' },
  currentInterviewId: 1, selectedLanguage: 'english', selectedSector: 'private',
  navigator: {}, localStorage: { getItem: () => null, setItem() {} }, sessionStorage: { getItem: () => null, setItem() {} },
  fetch: async () => { throw new Error('network must not be used in this test'); },
  alert() {}, confirm: () => true, location: {},
};
ctx.window = ctx; ctx.speechSynthesis = { cancel() {}, speak() {} };
ctx.addEventListener = () => {}; ctx.removeEventListener = () => {};
vm.createContext(ctx);
for (const f of ['js/interview/state.js', 'js/interview/conversation.js']) {
  vm.runInContext(fs.readFileSync(path.join(__dirname, '..', f), 'utf8'), ctx, { filename: f });
}

let aiCalls = 0, finalNoteSeen = [], ended = null, signoffs = 0;
vm.runInContext(`
  var __test = {};
  callGroqAPI = async (messages) => { __test.calls = (__test.calls||0)+1;
    const note = messages[messages.length-1].content; (__test.notes = __test.notes||[]).push(note);
    return 'Question text number ' + __test.calls + '?'; };
  buildSystemPrompt = () => 'persona';
  sanitizeAiText = (t) => t;
  speakAsInterviewer = (text, cb) => { if (cb) cb(); };
  composeEndSignoff = async (r) => { __test.signoffs=(__test.signoffs||0)+1; __test.reason=r; return 'Thanks, goodbye.'; };
  endInterview = async (auto, spoken) => { __test.ended = { auto, spoken }; };
  saveQAToBackend = () => {};
  trackResponseTime = () => {}; trackQuestionStart = () => {}; setAvatarThinking = () => {};
  stopListening = () => {}; autoStartListening = () => {};
  interviewStartTime = Date.now();
  conversationHistory = [{ role: 'system', content: 'persona' }];
`, ctx);

(async () => {
  await vm.runInContext('loadFirstQuestion()', ctx);
  for (let i = 0; i < 60 && !vm.runInContext('!!__test.ended', ctx); i++) {
    doc.getElementById = () => ({ value: 'my answer', textContent: 'Q', innerHTML: '', style: {}, classList: { add() {}, remove() {}, toggle() {} } });
    await vm.runInContext('submitAnswer()', ctx);
  }
  const t = vm.runInContext('__test', ctx);
  const q = vm.runInContext('questionCount', ctx);
  const checks = [
    ['AI asked for exactly 30 questions (never a 31st)', t.calls === 30 && q === 30],
    ['the 30th question was requested with the FINAL note', /FINAL question/.test(t.notes[29]) && !/FINAL question/.test(t.notes[28])],
    ['interview ended through endInterview (feedback flow)', !!t.ended && t.ended.spoken === true && t.ended.auto === false],
    ['sign-off written once, as a natural close', t.signoffs === 1 && t.reason === 'natural'],
    ['pacing note shows the new length wording', /25-35 minutes, at most 30 questions/.test(t.notes[0])],
  ];
  let bad = 0;
  for (const [name, ok] of checks) { console.log((ok ? 'PASS  ' : 'FAIL  ') + name); if (!ok) bad++; }
  process.exit(bad ? 1 : 0);
})().catch(e => { console.error(e); process.exit(2); });