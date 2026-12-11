"""Tasks 5 and 6: the server-side interview cap (INTERVIEW_MAX_CHAT_CALLS) and
AI token usage recording. The AI providers are replaced by fakes (no network)."""
import pytest

from models import database as db_mod
from routes import interviews, admin
import main


@pytest.fixture(autouse=True)
def _no_spam_guards(monkeypatch):
    monkeypatch.setattr(interviews, "MIN_SECONDS_BETWEEN_CALLS", 0)
    monkeypatch.setattr(interviews, "USER_BURST_LIMIT", 10_000)
    interviews._last_call_at.clear()


def _new_interview(user_id=1, calls=0):
    s = db_mod.SessionLocal()
    try:
        i = db_mod.Interview(user_id=user_id, role="Dev", difficulty="medium", status="in_progress",
                             chat_call_count=calls)
        s.add(i)
        s.commit()
        return i.id
    finally:
        s.close()


def _row(interview_id):
    s = db_mod.SessionLocal()
    try:
        i = s.query(db_mod.Interview).filter(db_mod.Interview.id == interview_id).first()
        return i.chat_call_count, i.ai_input_tokens, i.ai_output_tokens
    finally:
        s.close()


def _fake_groq(usage=True):
    async def fake(messages, temperature, max_tokens, task="interview"):
        r = {"choices": [{"message": {"role": "assistant", "content": "Next question?"}}], "_provider": "groq"}
        r["_usage"] = {"input": 5000, "output": 120} if usage else None
        return r
    return fake


def chat(client, interview_id, task="interview"):
    return client.post("/api/chat", json={"interview_id": interview_id, "task": task,
                                          "messages": [{"role": "system", "content": "persona"},
                                                       {"role": "user", "content": "my answer"}]})


def test_default_server_limit_is_40_and_comes_from_the_environment_variable():
    assert interviews.INTERVIEW_MAX_CHAT_CALLS == 40
    assert not hasattr(interviews, "MAX_CHAT_CALLS_PER_INTERVIEW")
    import importlib, os
    os.environ["INTERVIEW_MAX_CHAT_CALLS"] = "55"
    try:
        assert interviews._env_int("INTERVIEW_MAX_CHAT_CALLS", 40) == 55
        os.environ["INTERVIEW_MAX_CHAT_CALLS"] = "garbage"
        assert interviews._env_int("INTERVIEW_MAX_CHAT_CALLS", 40) == 40
    finally:
        os.environ.pop("INTERVIEW_MAX_CHAT_CALLS", None)


def test_server_rejects_call_41_but_allows_call_40(client, monkeypatch):
    monkeypatch.setattr(interviews, "_call_groq", _fake_groq())
    iid = _new_interview(calls=39)
    assert chat(client, iid).status_code == 200          # call 40: allowed
    r = chat(client, iid)                                 # call 41: refused
    assert r.status_code == 429 and "message limit" in r.json()["detail"]
    assert _row(iid)[0] == 40


def test_a_normal_30_question_interview_reaches_feedback_without_hitting_the_limit(client, monkeypatch):
    monkeypatch.setattr(interviews, "_call_groq", _fake_groq())
    iid = _new_interview()
    for n in range(30):                                   # 30 questions
        assert chat(client, iid).status_code == 200, f"question call {n + 1}"
    assert chat(client, iid).status_code == 200           # the closing sign-off
    assert chat(client, iid, task="feedback").status_code == 200   # the feedback report
    assert _row(iid)[0] == 32 and 32 < interviews.INTERVIEW_MAX_CHAT_CALLS


def test_failed_provider_call_does_not_use_up_the_budget(client, monkeypatch):
    async def down(*a, **k):
        raise RuntimeError("groq_failover:503")
    monkeypatch.setattr(interviews, "_call_groq", down)
    monkeypatch.setattr(interviews, "_call_gemini", down)
    iid = _new_interview(calls=10)
    assert chat(client, iid).status_code == 503
    assert _row(iid)[0] == 10


# ---------------- Task 6: token usage ----------------
def test_token_usage_is_added_up_per_interview_and_not_sent_to_the_browser(client, monkeypatch):
    monkeypatch.setattr(interviews, "_call_groq", _fake_groq())
    iid = _new_interview()
    for _ in range(3):
        r = chat(client, iid)
        assert r.status_code == 200 and "_usage" not in r.json()
    calls, tin, tout = _row(iid)
    assert (calls, tin, tout) == (3, 15000, 360)


def test_feedback_call_is_counted_too(client, monkeypatch):
    monkeypatch.setattr(interviews, "_call_groq", _fake_groq())

    async def gemini(messages, temperature, max_tokens, task="interview"):
        return {"choices": [{"message": {"role": "assistant", "content": "report"}}], "_provider": "gemini",
                "_usage": {"input": 9000, "output": 800}}
    monkeypatch.setattr(interviews, "_call_gemini", gemini)
    iid = _new_interview()
    chat(client, iid)
    assert chat(client, iid, task="feedback").status_code == 200
    assert _row(iid)[1:] == (14000, 920)


def test_provider_without_usage_numbers_is_tolerated(client, monkeypatch):
    monkeypatch.setattr(interviews, "_call_groq", _fake_groq(usage=False))
    iid = _new_interview()
    assert chat(client, iid).status_code == 200
    calls, tin, tout = _row(iid)
    assert calls == 1 and (tin or 0) == 0 and (tout or 0) == 0


def test_old_rows_with_null_tokens_still_work(client, monkeypatch):
    monkeypatch.setattr(interviews, "_call_groq", _fake_groq())
    s = db_mod.SessionLocal()
    i = db_mod.Interview(user_id=1, role="Dev", difficulty="easy", status="in_progress")
    s.add(i); s.commit()
    s.execute(db_mod.text("UPDATE interviews SET ai_input_tokens=NULL, ai_output_tokens=NULL WHERE id=:i"), {"i": i.id})
    s.commit(); iid = i.id; s.close()
    assert chat(client, iid).status_code == 200
    assert _row(iid)[1:] == (5000, 120)


def test_usage_parsers_for_groq_and_gemini_shapes():
    assert interviews._usage_from_groq({"usage": {"prompt_tokens": 100, "completion_tokens": 20}}) == {"input": 100, "output": 20}
    assert interviews._usage_from_groq({}) is None
    assert interviews._usage_from_groq({"usage": {"prompt_tokens": "x"}}) == {"input": 0, "output": 0}
    g = {"usageMetadata": {"promptTokenCount": 7000, "candidatesTokenCount": 300, "thoughtsTokenCount": 50}}
    assert interviews._usage_from_gemini(g) == {"input": 7000, "output": 350}
    assert interviews._usage_from_gemini({}) is None


def test_admin_stats_show_token_totals(client):
    main.app.dependency_overrides[admin.get_current_admin] = lambda: {"role": "admin"}
    try:
        body = client.get("/api/admin/stats").json()
    finally:
        main.app.dependency_overrides.pop(admin.get_current_admin, None)
    assert body["interviews_with_token_data"] >= 1
    assert body["ai_input_tokens_total"] > 0 and body["avg_ai_input_tokens_per_interview"] > 0