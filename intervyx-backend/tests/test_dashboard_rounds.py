"""Dashboard shows aptitude and coding results next to the interviews."""
import json
from datetime import datetime, timedelta

import main
from models import database as db_mod
from routes.auth import get_current_user


def _user(session, email):
    u = db_mod.User(name="Dash Tester", email=email, password_hash="x", is_verified=True)
    session.add(u)
    session.commit()
    return u


def _apt(session, uid, score, correct, status="completed", minutes_ago=0):
    session.add(db_mod.AptitudeAttempt(
        user_id=uid, topic="percentages", difficulty="easy", question_ids=json.dumps([1, 2, 3, 4]),
        total_questions=4, correct_count=correct, score_percent=score, time_taken_seconds=120,
        status=status, completed_at=datetime.utcnow() - timedelta(minutes=minutes_ago)))


def _cod(session, uid, score, solved, status="completed", minutes_ago=0):
    session.add(db_mod.CodingAttempt(
        user_id=uid, topic="arrays", difficulty="medium", question_ids=json.dumps([1, 2, 3]),
        total_questions=3, solved_count=solved, score_percent=score, time_taken_seconds=900,
        status=status, completed_at=datetime.utcnow() - timedelta(minutes=minutes_ago)))


def _dashboard(client, session, user):
    previous = main.app.dependency_overrides.get(get_current_user)    # the shared fake login from conftest
    main.app.dependency_overrides[get_current_user] = lambda: user
    try:
        r = client.get("/api/dashboard")
    finally:
        main.app.dependency_overrides[get_current_user] = previous      # put it back for the other tests
    assert r.status_code == 200, r.text
    return r.json()


def test_dashboard_without_any_rounds_has_empty_blocks(client):
    s = db_mod.SessionLocal()
    try:
        u = _user(s, "dash-empty@example.com")
        body = _dashboard(client, s, u)
    finally:
        s.close()
    assert body["aptitude"] == {"completed": 0, "average_score": None, "best_score": None, "recent": []}
    assert body["coding"]["completed"] == 0 and body["coding"]["problems_solved"] == 0 and body["coding"]["recent"] == []
    assert "recent_interviews" in body and "stats" in body            # interview part untouched


def test_dashboard_shows_aptitude_and_coding_results(client):
    s = db_mod.SessionLocal()
    try:
        u = _user(s, "dash-full@example.com")
        _apt(s, u.id, 75.0, 3, minutes_ago=30)
        _apt(s, u.id, 50.0, 2, minutes_ago=20)
        _apt(s, u.id, 0.0, 0, status="cheating_terminated", minutes_ago=10)     # shown, but not in the average
        _apt(s, u.id, None, None, status="in_progress")                          # unfinished: not shown
        _cod(s, u.id, 100.0, 3, minutes_ago=15)
        _cod(s, u.id, 40.0, 1, minutes_ago=5)
        s.commit()
        body = _dashboard(client, s, u)
    finally:
        s.close()
    apt, cod = body["aptitude"], body["coding"]
    assert apt["completed"] == 2 and apt["average_score"] == 62.5 and apt["best_score"] == 75.0
    assert [r["status"] for r in apt["recent"]] == ["cheating_terminated", "completed", "completed"]   # newest first
    assert apt["recent"][1]["correct_count"] == 2 and apt["recent"][1]["total_questions"] == 4
    assert cod["completed"] == 2 and cod["average_score"] == 70.0 and cod["best_score"] == 100.0
    assert cod["problems_solved"] == 4 and cod["recent"][0]["solved_count"] == 1


def test_dashboard_shows_only_my_own_rounds_and_at_most_five(client):
    s = db_mod.SessionLocal()
    try:
        me, other = _user(s, "dash-me@example.com"), _user(s, "dash-other@example.com")
        for i in range(7):
            _apt(s, me.id, 10.0 * i, i % 4, minutes_ago=i)
        _apt(s, other.id, 99.0, 4)
        _cod(s, other.id, 99.0, 3)
        s.commit()
        body = _dashboard(client, s, me)
    finally:
        s.close()
    assert len(body["aptitude"]["recent"]) == 5 and body["aptitude"]["completed"] == 7
    assert body["aptitude"]["best_score"] == 60.0
    assert body["coding"]["completed"] == 0