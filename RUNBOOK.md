# Intervyx RUNBOOK (one page, for the college IT person)

Intervyx = website (Vercel) + backend (Render, one service called `intervyx-backend`) + database (Neon).
The backend is built to run by itself. Most problems go away with ONE restart.

## 1. Is it working? Open `https://<backend-url>/api/health`
You should see `"status": "ok"`. Useful numbers:

| Field | Meaning | Normal | Worry when |
|---|---|---|---|
| `code_queue.running` | programs being compiled now | 0 to `slots` | - |
| `code_queue.waiting` | students waiting in line | 0 to ~40 during a lab | stays above 0 for 10+ min with nobody coding |
| `code_queue.slots` | programs run at once | 1 | - |
| `code_queue.oldest_wait_seconds` | longest wait right now | under 60 | above 120 |
| `code_queue.failed_total` / `expired_total` | jobs that failed / waited too long since last restart | small | growing fast |
| `code_runner.mode` | `local` = compiles inside the backend | `local` | - |

Students never see "busy": they see "Running..." and wait their turn.

## 2. How to restart the backend (fixes most problems)
1. Log in to **render.com** -> service **intervyx-backend**.
2. Click **Manual Deploy -> Restart service** (or **Deploy latest commit**).
3. Wait about 1-2 minutes until `/api/health` shows `"status": "ok"`.
A restart is safe: a Submit that was still waiting is re-sent by the student's browser by itself, and no answer is saved twice.

## 2b. In-browser Run (C, C++, Java)
Pressing **Run** for C, C++ and Java now happens inside the student's own browser (free compilers loaded from jsDelivr / unpkg the first time, about 25 MB for C/C++ and 4 MB for Java, then cached). **Submit** is always compiled and graded on the server.
- If a student's browser cannot do it (old browser, low memory, college blocks the CDN), Run quietly uses the server instead. Nothing to do.
- First Run of the day can take 10-30 seconds while the compiler downloads (a message tells the student).
- If many students report "Could not load the in-browser compiler": open `https://cdn.jsdelivr.net/npm/@yowasp/clang@22.0.0-git20695-13/gen/llvm.core.wasm` in a browser. If it does not download, ask the developer to self-host the compilers (`tools/vendor_toolchains.sh`). Until then everything still works, using the server.

## 3. Common problems
- **Coding Run/Submit says "compiler not available"**: restart the backend (step 2). Nothing is lost; the student can press the button again (it does not use up their Submit).
- **"You have already submitted this problem"**: correct behaviour. Each coding problem can be submitted only once per round.
- **"Please wait N seconds" on Run**: correct behaviour (5 seconds between runs, 30 runs per problem per day).
- **Whole site slow while many students compile**: ask students to start coding rounds in groups of 40-50.
- **Interview stops after about 30 questions**: correct behaviour (cap of 30 questions).
- **Everything down**: check https://status.render.com , then restart (step 2). If the database is the problem, check Neon (neon.tech) dashboard.

## 4. What NOT to touch
- Do **not** change the number of workers or instances (the queue lives in one process; two copies would break the limits).
- Do **not** change the environment variables on Render except as told by the developer (`CODE_EXEC_*`, `INTERVIEW_MAX_CHAT_CALLS`, `DATABASE_URL`, `SECRET_KEY`, `GROQ_API_KEY`, `GEMINI_API_KEY`).
- Do **not** delete the database or the `_handoff` / `compiler-service` folders.
- Do **not** change the plan (Render Standard, 1 CPU, 2 GB).

## 5. Whom to call
Developer / owner: ______________________  Phone: ______________  Email: ______________________
(Fill this in before handing over.)