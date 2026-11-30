# Intervyx — AI Mock Interview Platform

**Interview · Evaluate · Evolve**

**Practice Like It's Real. Perform Like a Pro.**

🚀 **Try it now:** [intervyx-ai.vercel.app](https://intervyx-ai.vercel.app)

Intervyx is an AI-powered mock interview platform built for Indian job seekers. It conducts real, adaptive interviews using a conversational AI interviewer named **Arjun**, gives you detailed, honest feedback, and detects cheating using computer vision and behavioral signals — in English, Hindi, or Hinglish, with 10 more Indian regional languages coming soon.

## Why Intervyx

Most job seekers in India walk into interviews having never practiced one in a realistic setting — friends and family can't simulate real interview pressure, and generic question banks don't adapt to *your* resume or push back on vague answers.

Intervyx fixes that: an AI interviewer that reads your resume (and the actual job description, if you have one), asks follow-up questions the way a real recruiter would, scores your performance honestly, and flags integrity issues the same way a proctored exam would — so practice actually prepares you for the real thing.

## What You Get

**A Real Interview Experience**
- AI Interviewer **Arjun** — speaks your questions aloud and listens to your spoken or typed answers, just like a real recruiter call
- Reads your actual resume and asks questions specific to *your* background — no generic question banks
- **Job Description mode** — paste or upload the JD for a role you're targeting, and Arjun tailors the entire interview to it, probing exactly the skills and gaps that role cares about
- Adaptive difficulty with real cross-questioning when your answers are vague
- **Choose your round** — Technical, HR or Mixed — and optionally name a **target company** so questions follow that company's interview style
- **Government Sector track** for exam-style interviews (UPSC/SSC/IBPS and more)
- Speak or listen in **English, Hindi, or Hinglish** today — Bengali, Tamil, Telugu, Marathi, Gujarati, Kannada, Malayalam, Punjabi, Odia, and Urdu are built in and rolling out soon
- **24/7 AI help widget** on every page — ask about pricing, how Arjun works, or general platform questions and get an instant answer

**Honest, Detailed Feedback**
- AI-generated scoring across overall performance, technical depth, and soft skills
- Clear strengths and areas to improve after every session
- Full interview history and progress tracking on your dashboard
- Download your interview recording anytime — it's never stored on our servers

**Two Account Types — Individual & College / Organization**
- **Individual** — anyone can sign up with their own email, verify it with an OTP and pick a plan (free trial, Weekly or Monthly)
- **College / Organization** — for students of colleges, institutes and training companies. Login and signup have separate *Individual* and *College / Organization* tabs, and an account can only log in through its own tab
- Each college is registered with its **email domain** (e.g. `college.edu.in`) in the admin portal — no per-student email lists. A student enters their college email on the College tab, verifies their **own personal email** with an OTP and sets a password. A **new student account is created under that college automatically** and the college's student count goes up
- Each college has a **max-students limit**. Once it is reached, any further student entering that college's email sees a pop-up — *"Student registration limit reached for new users. Please connect with your college."* Existing students can still log in; the admin (or the college, by asking Intervyx) can raise the limit
- In the admin portal each college shows a **batch track-record table** (interviews used/completed, average and best score, integrity flags, last activity) that can be exported as CSV
- Students' interviews are covered by the college's plan (interviews per student + validity); their email is managed by the college and cannot be changed from the profile page

**Beyond Interviews**
- **Aptitude tests** — topic-wise MCQ practice with instant grading and explanations
- **Coding round** — solve problems in an in-browser editor (Python and JavaScript run locally in your browser; C, C++ and Java are compiled and graded on the server)
- **Question bank** — browse aptitude, coding and interview questions by topic and difficulty
- **Analytics, badges & leaderboard** — score trends, skill radar, streaks, achievement badges, and an all-time/monthly/weekly leaderboard ranked by your Intervyx Score (blend of interview, aptitude and coding; shows first name + last initial only)
- **My Reports** — every interview, aptitude attempt and coding round saved with transcripts and question-by-question review

**Practice-Grade Integrity Checks**
- Camera and face-presence monitoring (runs locally in your browser), tab-switch/fullscreen detection, and background-audio checks
- A full integrity report after every session, so you know exactly how you'd fare under exam-like conditions

**Simple, Fair Pricing**
- Free trial — 2 interviews, 2 coding rounds and 2 aptitude rounds (lifetime, per account), no card required
- Coding and aptitude rounds are unlimited on Weekly/Monthly plans and for active Organization students
- Weekly plan — ₹149 / 7 days / 15 interviews
- Monthly plan — ₹499 / 30 days / 60 interviews
- A plan ends when its validity ends or its interviews run out, whichever comes first; buying again while active adds both
- **Organization portal** (`/org-portal`) — a separate login for the college itself. It works only for the **contact email** the admin saved on that organization. First time: verify that email with an OTP and set a password; after that, log in with email + password (forgot-password is OTP-based too). The college sees its own students' performance (completed interviews, average/best score, integrity, flagged interviews, usage, last activity), can search and sort the table, and can **download a CSV**. It is read-only and shows only that college's students; if the admin changes the contact email, the old email loses access immediately
- Organization plan — created and managed only from the admin portal: the admin creates the college, sets interviews per student, validity and the max-students limit, and saves the college's student emails. Students then register themselves from the College tab; anyone without an organization is an individual user
- Secure payments via Razorpay

## Tech Stack

- **Frontend:** static HTML/CSS/vanilla JS, deployed on Vercel (`build.js` injects `BACKEND_URL` and the private admin path at build time)
- **Backend:** FastAPI (Python) in Docker on Render — `intervyx-backend/`
- **Database:** PostgreSQL (Neon) in production, SQLite locally
- **AI:** Groq (live interview turns) with Google Gemini as fallback and primary for feedback reports
- **Browser tech:** Web Speech API (speech-to-text / text-to-speech), MediaPipe face detection, CodeMirror, Chart.js
- **Admin portal:** private, hidden-URL panel (slug injected at build time) — users, interviews, organizations (college email domain + student limit), question bank
- **Payments:** Razorpay (one-time passes) · **Email/OTP:** Brevo

## Privacy & Data

Resume/biodata, job descriptions and interview answers are sent to third-party AI providers (Groq, Google Gemini) and may be used to train and improve AI models, including under Google's free-tier Gemini API terms. Camera and microphone data is processed live in your browser and is never uploaded; session recordings stay on your device. See the full [Privacy Policy](https://intervyx.vercel.app/privacy).

## Local Setup

1. **Backend:** `cd intervyx-backend`, copy `.env.example` to `.env` and fill in keys (Groq, Gemini, Razorpay, Brevo, `SECRET_KEY`, admin credentials), then `pip install -r requirements.txt && python seed_questions.py && uvicorn main:app --reload`
2. **Frontend:** copy `js/config.template.js` to `js/config.js`, replace `__BACKEND_URL__` with your backend URL (e.g. `http://localhost:8000`), and serve the folder with any static server.

## Team

Built by a CSE team:
- **Anmol Pandey** — [GitHub](https://github.com/AnmolPandey9119) · [LinkedIn](https://www.linkedin.com/in/anmol-pandey-240105376)
- **Aryan Srivastava**
- **Prateek Tripathi**

## Contact

📧 [intervyxadmin@gmail.com](mailto:intervyxadmin@gmail.com)

## License

© 2026 Anmol Pandey. All rights reserved. Intervyx is proprietary software — the source code, design, and content in this repository are not licensed for reuse, redistribution, or derivative works. See [LICENSE](./LICENSE) for full terms.

---

**Ready to practice your next interview?** 👉 [intervyx-ai.vercel.app](https://intervyx-ai.vercel.app)