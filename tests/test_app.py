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
    assert visitor.post("/api/reset").json() == start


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
