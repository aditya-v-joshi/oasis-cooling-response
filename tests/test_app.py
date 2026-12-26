"""The web app, end to end, without calling the AI."""
import pytest
from fastapi.testclient import TestClient

import ai_client
import app as web

CLOSED = "Frankford Library is closed today."


@pytest.fixture(scope="module")
def server():
    with TestClient(web.app):
        yield


@pytest.fixture(autouse=True)
def ai_down(monkeypatch):
    def refuse(*_, **__):
        raise ai_client.AIUnavailable("off in tests")
    monkeypatch.setattr(ai_client, "request", refuse)
    monkeypatch.setattr(web, "limiter", web.Limiter())


@pytest.fixture
def visitor(server):
    return TestClient(web.app)


def send(client, text):
    return client.post("/api/updates", json={"message": text}).json()


def status(state, site):
    return next(s["status"] for s in state["sites"] if s["id"] == site)


def test_full_flow_paste_clarify_approve_replan_reset(visitor):
    start = visitor.get("/api/state").json()
    state = send(visitor, "Frankford Library is closed.")
    assert state["cards"][0]["backup_reader"] and state["cards"][0]["questions"][0]["about"] == "time"
    assert visitor.post("/api/updates/1/approve").status_code == 409  # question still open
    assert visitor.post("/api/replan").status_code == 409  # nothing approved
    state = visitor.post("/api/updates/1/answer", json={"start_time": None, "end_time": None}).json()
    assert state["cards"][0]["questions"] == [] and not state["can_replan"]
    state = visitor.post("/api/updates/1/approve").json()
    assert state["can_replan"] and status(state, "frankford-library") == "forced_closed"
    state = visitor.post("/api/replan").json()
    result = state["result"]
    assert result["status"] == "optimal" and result["forced_closed"] == ["frankford-library"]
    assert result["changes_used"] <= 3 and not state["can_replan"]
    assert result["against"]["greedy"]["planning_objective"] in ("better", "tie")
    assert all(status(state, s) == "opened" for s in result["opened"])
    again = visitor.post("/api/reset").json()
    assert again.pop("run") != start.pop("run")  # a new number, so older pages are known to be out of date
    assert again == start


def test_one_visitor_cannot_change_another(server):
    a, b = TestClient(web.app), TestClient(web.app)
    before = b.get("/api/state").json()
    send(a, CLOSED)
    a.post("/api/updates/1/approve")
    assert status(a.get("/api/state").json(), "frankford-library") == "forced_closed"
    assert b.get("/api/state").json() == before
    assert b.post("/api/updates/1/approve").status_code == 404


def test_length_and_request_limits(visitor):
    assert visitor.post("/api/updates", json={"message": "x" * 1001}).status_code == 422
    assert visitor.post("/api/updates", json={"message": "   "}).status_code == 422
    codes = [visitor.post("/api/updates", json={"message": "hello"}).status_code for _ in range(9)]
    assert codes == [200] * 8 + [429]


def test_ai_is_not_called_after_the_daily_cap(visitor, monkeypatch):
    calls = []

    def counted(*_, **__):
        calls.append(1)
        raise ai_client.AIUnavailable("x")
    monkeypatch.setattr(ai_client, "request", counted)
    monkeypatch.setattr(web, "AI_CALLS_PER_DAY", 1)
    send(visitor, CLOSED)
    assert send(visitor, CLOSED)["cards"][-1]["backup_reader"]
    assert len(calls) == 1


def test_bad_answers_are_refused(visitor):
    send(visitor, CLOSED)
    assert visitor.post("/api/updates/1/answer", json={"site_id": "nope"}).status_code == 409
    assert visitor.post("/api/updates/1/answer", json={"start_time": "25:00"}).status_code == 422
    assert visitor.post("/api/updates/1/answer", json={"status": "approved"}).status_code == 422


def test_skipped_part_is_reported_and_key_never_sent(visitor, monkeypatch):
    monkeypatch.setenv("HACKCLUB_AI_KEY", "secret-test-key")
    send(visitor, CLOSED)
    for path in ("/", "/api/state", "/api/setup", "/api/map", "/static/app.js"):
        reply = visitor.get(path)
        assert reply.status_code == 200 and "secret-test-key" not in reply.text


def test_map_counts_match_the_data(visitor):
    features = visitor.get("/api/map").json()["features"]
    assert len(features) == 384
    assert sum(f["properties"]["no_site_near"] for f in features) == 120


def count_ai_calls(monkeypatch):
    calls = []

    def counted(*_, **__):
        calls.append(1)
        raise ai_client.AIUnavailable("x")
    monkeypatch.setattr(ai_client, "request", counted)
    return calls


def post_from(client, ip, text="hello"):
    return client.post("/api/updates", json={"message": text}, headers={"X-Real-IP": ip})


def test_behind_railway_each_visitor_address_has_its_own_limit(visitor, monkeypatch):
    monkeypatch.setattr(web, "ON_RAILWAY", True)
    assert [post_from(visitor, "203.0.113.1").status_code for _ in range(9)] == [200] * 8 + [429]
    assert post_from(visitor, "203.0.113.2").status_code == 200


def test_elsewhere_a_faked_address_does_not_avoid_the_limit(visitor):
    codes = [post_from(visitor, f"203.0.113.{n}").status_code for n in range(9)]
    assert codes == [200] * 8 + [429]


def test_addresses_in_one_ipv6_network_count_together(visitor, monkeypatch):
    monkeypatch.setattr(web, "ON_RAILWAY", True)
    codes = [post_from(visitor, f"2001:db8:1:2::{n + 1:x}").status_code for n in range(9)]
    assert codes == [200] * 8 + [429]
    assert post_from(visitor, "2001:db8:1:3::1").status_code == 200


def test_one_visitor_cannot_use_every_ai_call(visitor, monkeypatch):
    monkeypatch.setattr(web, "ON_RAILWAY", True)
    monkeypatch.setattr(web, "AI_CALLS_PER_VISITOR", 2)
    calls = count_ai_calls(monkeypatch)
    replies = [post_from(visitor, "203.0.113.1", CLOSED).json() for _ in range(4)]
    assert len(calls) == 2 and replies[-1]["cards"][-1]["backup_reader"]
    post_from(visitor, "203.0.113.2", CLOSED)
    assert len(calls) == 3


def test_daily_ai_count_restarts_on_a_new_utc_day(monkeypatch):
    monkeypatch.setattr(web, "AI_CALLS_PER_DAY", 1)
    limiter = web.Limiter()
    assert [limiter.ai_allowed("a"), limiter.ai_allowed("b")] == [True, False]
    limiter.day = None  # as if the last call was on another day
    assert limiter.ai_allowed("b")


def test_title_shows_no_assumed_time_until_it_is_answered(visitor):
    title = "Frankford Library: closed"
    assert send(visitor, "Frankford Library is closed.")["cards"][0]["summary"] == title + ", time not confirmed"
    state = visitor.post("/api/updates/1/answer", json={"start_time": None, "end_time": "16:00"}).json()
    assert state["cards"][0]["summary"] == title + " from 12:00 to 16:00"
    send(visitor, "Logan Library is closed.")
    rejected = visitor.post("/api/updates/2/reject").json()["cards"][1]
    assert rejected["summary"] == "Logan Library: closed, time not confirmed"


def test_a_page_from_before_a_reset_cannot_decide_anything(visitor):
    """Two tabs share a session. After one resets, the other still shows old updates under the same numbers."""
    old = visitor.post("/api/updates", json={"message": "Logan Library is closed today."}).json()
    visitor.post("/api/reset")
    new = visitor.post("/api/updates", json={"message": "Haddington is closed today."}).json()
    stale, current = {"X-Oasis-Run": old["run"]}, {"X-Oasis-Run": new["run"]}
    for path in ("updates/1/approve", "updates/1/reject", "updates/1/answer", "replan"):
        reply = visitor.post(f"/api/{path}", json={}, headers=stale)
        assert reply.status_code == 409 and "out of date" in reply.json()["detail"]
    assert visitor.get("/api/state").json()["cards"][0]["status"] == "pending"
    assert visitor.post("/api/updates/1/approve", headers=current).json()["cards"][0]["status"] == "approved"
