#!/usr/bin/env python3
"""Load test: N students (default 40) press Submit on C++ / Java code at the same time.

    python tools/load_test.py --base-url http://localhost:8000 --email-prefix loadtest --password 'Secret123!' --question-id 1

Needs a RUNNING backend and N existing test accounts named <prefix>1@example.com ... (same password),
or --tokens-file with one login token per line (one line per student). Each student must be a different
account: the server allows only one Submit in the line per student, which is what is being protected.
Use --practice to skip the round attempt (no one-Submit-per-problem guard) if you want to repeat the test.
Prints waits (p50, p95, longest) and any failures. Acceptance: 40 simultaneous Submits, zero errors.
Only needs: pip install httpx
"""
import argparse
import statistics
import sys
import threading
import time
import uuid

import httpx

CPP = '#include <iostream>\nint main(){ long long a,b; std::cin>>a>>b; std::cout<<a+b<<"\\n"; }'
JAVA = "import java.util.*;\npublic class Main { public static void main(String[] x){ Scanner s=new Scanner(System.in); System.out.println(s.nextLong()+s.nextLong()); } }"


def login(client, base, email, password):
    r = client.post(f"{base}/api/auth/login", json={"email": email, "password": password})
    r.raise_for_status()
    return r.json()["access_token"]


def student(i, args, results, barrier, tokens):
    h = {}
    try:
        with httpx.Client(timeout=40) as c:
            token = tokens[i - 1] if tokens else login(c, args.base_url, f"{args.email_prefix}{i}@example.com", args.password)
            h = {"Authorization": f"Bearer {token}"}
            attempt_id = None
            if not args.practice:
                r = c.post(f"{args.base_url}/api/coding/start", json={"count": 1}, headers=h)
                r.raise_for_status()
                attempt_id = r.json()["attempt_id"]
            lang, src = ("java", JAVA) if i % 2 else ("cpp", CPP)
            body = {"language": lang, "source_code": src, "attempt_id": attempt_id,
                    "client_request_id": uuid.uuid4().hex, "time_taken_seconds": 60}
            barrier.wait()                                # everybody presses Submit now
            t0 = time.time()
            r = c.post(f"{args.base_url}/api/coding/questions/{args.question_id}/submit", json=body, headers=h)
            if r.status_code == 200:
                results.append({"ok": True, "wait": time.time() - t0})
                return
            if r.status_code != 202:
                results.append({"ok": False, "why": f"HTTP {r.status_code}: {r.text[:120]}"})
                return
            job_id = r.json()["job_id"]
            while time.time() - t0 < args.timeout:
                p = c.get(f"{args.base_url}/api/coding/jobs/{job_id}?wait=20", headers=h, timeout=40)
                if p.status_code != 200:
                    results.append({"ok": False, "why": f"poll HTTP {p.status_code}"})
                    return
                j = p.json()
                if j["status"] == "done":
                    results.append({"ok": True, "wait": time.time() - t0})
                    return
                if j["status"] == "failed":
                    results.append({"ok": False, "why": j.get("error")})
                    return
            results.append({"ok": False, "why": "timed out"})
    except Exception as exc:      # noqa: BLE001
        results.append({"ok": False, "why": f"{type(exc).__name__}: {exc}"})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://localhost:8000")
    ap.add_argument("--students", type=int, default=40)
    ap.add_argument("--email-prefix", default="loadtest")
    ap.add_argument("--password", default="")
    ap.add_argument("--tokens-file", default="", help="file with one login token per line")
    ap.add_argument("--question-id", type=int, required=True, help="id of a coding question with test cases")
    ap.add_argument("--practice", action="store_true", help="no round attempt (no one-Submit guard)")
    ap.add_argument("--timeout", type=int, default=300)
    args = ap.parse_args()
    tokens = [t.strip() for t in open(args.tokens_file)] if args.tokens_file else []
    tokens = [t for t in tokens if t]
    if tokens and len(tokens) < args.students:
        sys.exit(f"--tokens-file has {len(tokens)} tokens but --students is {args.students}")
    if not tokens and not args.password:
        sys.exit("Give --password (accounts <prefix>1..N@example.com) or --tokens-file")

    results, barrier = [], threading.Barrier(args.students)
    threads = [threading.Thread(target=student, args=(i + 1, args, results, barrier, tokens)) for i in range(args.students)]
    t0 = time.time()
    [t.start() for t in threads]
    [t.join() for t in threads]
    ok = sorted(r["wait"] for r in results if r["ok"])
    bad = [r for r in results if not r["ok"]]
    print(f"students: {args.students}   finished OK: {len(ok)}   failed: {len(bad)}   total time: {time.time() - t0:.1f}s")
    if ok:
        p = lambda q: ok[min(len(ok) - 1, int(q * len(ok)))]
        print(f"wait until result: p50 {statistics.median(ok):.1f}s   p95 {p(0.95):.1f}s   longest {ok[-1]:.1f}s")
    for r in bad[:10]:
        print("FAILURE:", r["why"])
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()