"""The Oasis web app. Run from the project folder:

    python -m uvicorn --app-dir src app:app --port 8000

Each visitor gets a private session, so one visitor's updates never change
another's plan. Sessions live in memory and are lost when the server restarts.
"""
import ipaddress
import os
import secrets
import threading
import time
from collections import OrderedDict, defaultdict, deque
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

import extract
import keyword_parser
import times
from blocks import BLOCKS
from compare import HIGHER_IS_BETTER, TIE, Setup, forced_closed, replan, score_plan
from make_disruptions import top_quarter
from optimizer import miles, solve
from run_comparison import load, load_inputs
from updates import MAX_MESSAGE, AmountUnit, ChangeType, NeedsAnswer, UpdateDesk, quote_parts

STATIC = Path(__file__).resolve().parent.parent / "static"
SCENARIO_TIME = "12:00"
MESSAGES_PER_MINUTE, REPLANS_PER_MINUTE = 8, 6  # per visitor address
# After either daily cap, the labeled keyword parser is used instead of the AI. Hack Club AI allows $3 a day, reset at
# midnight UTC. A message costs about $0.0007. The counts restart if the server restarts, so the cap leaves room.
AI_CALLS_PER_DAY, AI_CALLS_PER_VISITOR = 300, 60
ON_RAILWAY = "RAILWAY_ENVIRONMENT_ID" in os.environ  # set by Railway on every deployment
MAX_SESSIONS, SESSION_SECONDS = 300, 3 * 60 * 60
SAMPLE = ("Frankford Libary lost its AC and is closed until 4. Logan Library is closing at 3pm, and Stenton Park "
          "is missing 2 staff from 4 to 7. Haddington is at half capacity.")
METRICS = ("planning_objective", "weighted_unserved", "total_unserved", "top_quarter_coverage")


class World:
    """Data every visitor shares and nobody can change."""

    def __init__(self):
        self.rows, self.assumptions = load("processed/sites.json"), load("assumptions.json")
        self.tracts, self.sites, self.scenarios, self.limits, self.change_limit = load_inputs()
        raw = load("processed/tracts.json")
        self.top = top_quarter(raw)
        plan = solve(self.tracts, self.sites, self.scenarios, list(BLOCKS), **self.limits)
        self.plan, self.plan_status = plan.active, plan.status
        self.map = self._map(raw)
        self.solving = threading.Semaphore(2)
        self.replans = OrderedDict()  # the same facts give the same answer, so keep recent ones

    def _map(self, raw):
        info = {t["geoid"]: t for t in raw}
        ranked = sorted(t["hvi_score"] for t in raw if t["hvi_score"] is not None)
        limit = self.limits["distance_limit"]

        def rounded(c):
            return [round(c[0], 5), round(c[1], 5)] if isinstance(c[0], (int, float)) else [rounded(x) for x in c]
        features = []
        for f in load("heat_vulnerability.geojson")["features"]:
            t = info[f["properties"]["geoid10"]]
            score = t["hvi_score"]
            near = any(miles(t["centroid_lat"], t["centroid_lon"], s["lat"], s["lon"]) <= limit for s in self.rows)
            features.append({"type": "Feature", "geometry": {
                "type": f["geometry"]["type"], "coordinates": rounded(f["geometry"]["coordinates"])},
                "properties": {"tract": t["name"], "population": t["population"], "score": score,
                               "level": None if score is None else min(
                                   4, 5 * sum(s < score for s in ranked) // len(ranked)),
                               "no_site_near": bool(t["population"]) and not near}})
        return {"type": "FeatureCollection", "features": features}

    def compare(self, old, setup):
        key = (frozenset(old), tuple((s.id, tuple(s.blocks), tuple(sorted(s.block_factor.items())))
                                     for s in setup.sites))
        if key not in self.replans:
            with self.solving:
                self.replans[key] = replan(old, setup)
            while len(self.replans) > 50:
                self.replans.popitem(last=False)
        return self.replans[key]


class Session:
    def __init__(self, world):
        self.lock, self.used = threading.Lock(), time.monotonic()
        self.reset(world)

    def reset(self, world):
        self.desk = UpdateDesk(world.rows, world.assumptions, read_message, SCENARIO_TIME)
        self.plan, self.planned_sites = set(world.plan), self.desk.sites()
        self.result, self.skipped = None, []
        self.run = secrets.token_urlsafe(8)  # changes with every reset, so a page from before it can be told apart


class Limiter:
    def __init__(self):
        self.lock, self.calls, self.day, self.ai_today = threading.Lock(), defaultdict(deque), None, 0
        self.ai_by_visitor = defaultdict(int)

    def check(self, kind, who, per_minute):
        with self.lock:
            now, calls = time.monotonic(), self.calls[kind, who]
            while calls and now - calls[0] > 60:
                calls.popleft()
            if len(calls) >= per_minute:
                raise HTTPException(429, f"Too many requests. Please wait {int(61 - (now - calls[0]))} seconds and try again.")
            calls.append(now)
            if len(self.calls) > 5000:
                self.calls = defaultdict(deque, {k: v for k, v in self.calls.items() if v and now - v[-1] <= 60})

    def ai_allowed(self, who):
        """Count one AI call, or return False if the server or this visitor has none left today."""
        with self.lock:
            today = datetime.now(timezone.utc).date()
            if self.day != today:
                self.day, self.ai_today, self.ai_by_visitor = today, 0, defaultdict(int)
            if self.ai_today >= AI_CALLS_PER_DAY or self.ai_by_visitor.get(who, 0) >= AI_CALLS_PER_VISITOR:
                return False
            self.ai_today += 1
            self.ai_by_visitor[who] += 1
            return True


limiter = Limiter()
sessions, sessions_lock = OrderedDict(), threading.Lock()
asking = ContextVar("asking", default="unknown")  # the address behind the current message


def read_message(message, now, rows):
    if limiter.ai_allowed(asking.get()):
        return extract.extract(message, now, rows)
    return keyword_parser.parse(message, now, rows), extract.FALLBACK


@asynccontextmanager
async def start(app):
    app.state.world = World()
    yield

app = FastAPI(title="Oasis", lifespan=start, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(GZipMiddleware, minimum_size=1000)


@app.middleware("http")
async def guard(request: Request, call_next):
    if int(request.headers.get("content-length") or 0) > 20_000:
        return JSONResponse({"detail": "That request is too large."}, 413)
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self' https://unpkg.com; style-src 'self' 'unsafe-inline' https://unpkg.com; "
        "img-src 'self' data: https://unpkg.com https://tile.openstreetmap.org; frame-ancestors 'none'")
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


def visitor(request: Request, response: Response):
    """This visitor's private session, found by a random cookie."""
    key, now = request.cookies.get("oasis_session"), time.monotonic()
    with sessions_lock:
        for old in [k for k, s in sessions.items() if now - s.used > SESSION_SECONDS]:
            del sessions[old]
        if key not in sessions:
            key = secrets.token_urlsafe(32)
            sessions[key] = Session(request.app.state.world)
            while len(sessions) > MAX_SESSIONS:
                sessions.popitem(last=False)
            response.set_cookie("oasis_session", key, httponly=True, samesite="lax",
                                secure=ON_RAILWAY or request.url.scheme == "https", max_age=SESSION_SECONDS)
        sessions.move_to_end(key)
        sessions[key].used = now
        return sessions[key]


def address(request):
    """Who to count a request against. Behind Railway every connection comes from its proxy, so use the visitor address
    the proxy reports. Elsewhere that header could be faked, so ignore it."""
    found = request.client.host if request.client else "unknown"
    if ON_RAILWAY:
        found = request.headers.get("x-real-ip", found).strip()
    try:
        ip = ipaddress.ip_address(found)
    except ValueError:
        return "unknown"  # unreadable addresses share one allowance
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    # One home or phone usually controls a whole IPv6 /64, so count it as one visitor.
    return str(ipaddress.ip_network((ip, 64), strict=False)) if ip.version == 6 else str(ip)


# ---------- what the page sees ----------

def title(desk, record):
    """What the update says, without showing an assumed time while the time is still in question."""
    text = desk.describe(record)
    if record.status in ("approved", "superseded") or all(q.about != "time" for q in desk.questions(record)):
        return text
    if record.proposal.change_type == "hours_changed":
        return text.rpartition(": open ")[0] + ": new hours, time not confirmed"
    return text.rpartition(" from ")[0] + ", time not confirmed"


def card(desk, record):
    asks = desk.questions(record) if record.status == "pending" else []
    kinds = {q.about for q in asks}
    clashes = desk._conflicts(record)[0] if "conflict" in kinds else []

    def check(label, *about):
        return {"label": label, "passed": not kinds & set(about)}
    checks = [check("Quote is in the message", "quote"), check("Matches one known site", "site"),
              check("Change and amount are clear", "change", "amount"), check("Time is clear", "time"),
              check("No conflict with other updates", "conflict")]
    if kinds & {"site", "change", "time"}:
        checks[-1]["passed"] = None  # cannot be checked until the rest is settled
    p = record.proposal
    return {"id": record.id, "status": record.status, "source": record.source,
            "backup_reader": record.source == extract.FALLBACK, "message": record.message, "quote": p.quote,
            "quote_parts": quote_parts(record.message, p.quote),
            "summary": title(desk, record), "site_id": record.site_id, "site_text": p.site_text,
            "change_type": p.change_type, "amount": p.amount, "amount_unit": p.amount_unit,
            "start_time": p.start_time, "end_time": p.end_time, "checks": checks,
            "questions": [{"about": q.about, "text": q.text} for q in asks],
            "can_replace_earlier": any(c.status == "approved" for c in clashes)}


def history_line(desk, e):
    number = f"Update {e['update']}" if "update" in e else ""
    return {"message_received": lambda: f"Message received, read by {e['read_by']}: {e['updates_found']} update(s) found",
            "proposed": lambda: f"{number} proposed" + (f", {len(e['questions'])} question(s)" if e["questions"] else ""),
            "repeated": lambda: f"{number} was reported again, so it was not added twice",
            "not_read": lambda: "Part of the message was not turned into an update: " + " / ".join(e["sentences"]),
            "planner_answered": lambda: f"{number}: planner answered a question",
            "approved": lambda: f"{number} approved. {e['fact']}",
            "rejected": lambda: f"{number} rejected",
            "superseded": lambda: f"{number} replaced by update {e['by']}",
            "replanned": lambda: f"Re-planned ({e['status']}): {e['changes_used']} site change(s)",
            }[e["event"]]()


def view(session, world):
    desk, left = session.desk, times.remaining_blocks(SCENARIO_TIME)
    changed = session.result or {}
    current = {s.id: s for s in desk.sites()}
    facts_waiting = list(current.values()) != session.planned_sites
    sites = []
    for row in world.rows:
        s = current[row["id"]]
        blocks = [{"name": b, "open": b in s.blocks, "past": b not in left, "room": round(s.room(b))} for b in BLOCKS]
        if not set(s.blocks) & set(left):
            status = "forced_closed"
        elif s.id in session.plan:
            status = "opened" if s.id in changed.get("opened", []) else "open"
        else:
            status = "closed_by_choice" if s.id in changed.get("closed_by_choice", []) else "not_used"
        sites.append({"id": s.id, "name": row["name"], "category": row["category"].replace("_", " "),
                      "address": row["address"], "lat": s.lat, "lon": s.lon, "status": status, "blocks": blocks,
                      "capacity": s.capacity, "staff": s.staff,
                      "reduced": any(f < 1 for b, f in s.block_factor.items() if b in left)})
    return {"time": SCENARIO_TIME, "run": session.run, "sites": sites, "plan_size": len(session.plan),
            "cards": [card(desk, r) for r in desk.records], "skipped": session.skipped,
            "repeats": desk.repeats,  # updates already listed that the latest message said again
            "result": session.result, "can_replan": facts_waiting,
            "history": [{"n": e["n"], "text": history_line(desk, e)} for e in desk.history]}


# ---------- requests ----------

class Message(BaseModel):
    message: str = Field(min_length=1, max_length=MAX_MESSAGE)


class Answer(BaseModel):
    """Fields the planner filled in. Only the ones sent are used."""
    model_config = ConfigDict(extra="forbid")
    site_id: Optional[str] = None
    change_type: Optional[ChangeType] = None
    amount: Optional[float] = Field(default=None, ge=0, le=10_000)
    amount_unit: Optional[AmountUnit] = None
    start_time: Optional[str] = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    end_time: Optional[str] = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    replace_earlier: Optional[bool] = None


@app.get("/api/map")
def get_map(request: Request):
    return JSONResponse(request.app.state.world.map, headers={"Cache-Control": "public, max-age=3600"})


@app.get("/api/setup")
def get_setup(request: Request):
    """Fixed facts for the page: assumptions and the sample message."""
    world = request.app.state.world
    return {"assumptions": world.assumptions, "sample": SAMPLE, "max_message": MAX_MESSAGE,
            "sites": [{"id": r["id"], "name": r["name"]} for r in sorted(world.rows, key=lambda r: r["name"])]}


@app.get("/api/state")
def get_state(request: Request, session: Session = Depends(visitor)):
    with session.lock:
        return view(session, request.app.state.world)


@app.post("/api/updates")
def post_message(body: Message, request: Request, session: Session = Depends(visitor)):
    if not body.message.strip():
        raise HTTPException(422, "Please type or paste a message first.")
    who = address(request)
    limiter.check("message", who, MESSAGES_PER_MINUTE)
    asking.set(who)
    with session.lock:
        if len(session.desk.records) >= 60:
            raise HTTPException(409, "This session has a lot of updates. Please reset to continue.")
        session.desk.submit(body.message)
        session.skipped = session.desk.skipped
        return view(session, request.app.state.world)


def same_run(request, session):
    """Refuse a decision made on an old page, for example after a reset in another tab. Update numbers restart after
    a reset, so without this an old page could approve an update the planner never saw."""
    if request.headers.get("x-oasis-run", session.run) != session.run:
        raise HTTPException(409, "This page is out of date, because the plan was reset. Refresh the page to continue.")


def decide(session, request, update_id, action):
    world = request.app.state.world
    with session.lock:
        same_run(request, session)
        if not 1 <= update_id <= len(session.desk.records):
            raise HTTPException(404, "That update does not exist. It may have been cleared by a reset.")
        try:
            action(session.desk)
        except (NeedsAnswer, ValueError) as error:
            raise HTTPException(409, str(error)) from None
        return view(session, world)


@app.post("/api/updates/{update_id}/answer")
def post_answer(update_id: int, body: Answer, request: Request, session: Session = Depends(visitor)):
    fields = body.model_dump(exclude_unset=True)
    return decide(session, request, update_id, lambda desk: desk.answer(update_id, **fields))


@app.post("/api/updates/{update_id}/approve")
def post_approve(update_id: int, request: Request, session: Session = Depends(visitor)):
    return decide(session, request, update_id, lambda desk: desk.approve(update_id))


@app.post("/api/updates/{update_id}/reject")
def post_reject(update_id: int, request: Request, session: Session = Depends(visitor)):
    return decide(session, request, update_id, lambda desk: desk.reject(update_id))


@app.post("/api/replan")
def post_replan(request: Request, session: Session = Depends(visitor)):
    world = request.app.state.world
    with session.lock:
        same_run(request, session)
        sites = session.desk.sites()
        if sites == session.planned_sites:
            raise HTTPException(409, "Nothing to re-plan yet. Approve an update that changes a site first.")
        limiter.check("replan", address(request), REPLANS_PER_MINUTE)
        old, blocks = session.plan, times.remaining_blocks(SCENARIO_TIME)

        def setup_with(these):
            return Setup(world.tracts, these, world.scenarios, blocks, change_limit=world.change_limit, **world.limits)
        setup = setup_with(sites)
        try:
            results = world.compare(old, setup)
        except RuntimeError:
            raise HTTPException(500, "The optimizer could not find a plan. Your current plan is unchanged.") from None
        expected = world.scenarios[0]
        rows = {name: {"planning_objective": r.objective, "sites_changed": len(r.changed), "seconds": r.seconds,
                       "sites_open": len(r.active), **score_plan(r.active, setup, expected, world.top)}
                for name, r in results.items()}
        oasis = results["oasis"]
        session.result = {
            "status": oasis.status, "seconds": oasis.seconds, "change_limit": world.change_limit,
            "opened": sorted(oasis.active - old), "closed_by_choice": sorted(oasis.changed - oasis.active),
            "forced_closed": sorted(forced_closed(setup) & old), "changes_used": len(oasis.changed),
            "before": {"sites_open": len(old), **score_plan(old, setup_with(session.planned_sites), expected, world.top)},
            "strategies": rows,
            "same_plan_as_greedy": oasis.active == results["greedy"].active,
            "against": {rival: {m: outcome(rows["oasis"][m], rows[rival][m], m) for m in METRICS}
                        for rival in ("keep_old", "greedy")}}
        session.plan, session.planned_sites = set(oasis.active), sites
        session.desk.log("replanned", status=oasis.status, changes_used=len(oasis.changed),
                         opened=session.result["opened"], closed_by_choice=session.result["closed_by_choice"],
                         forced_closed=session.result["forced_closed"])
        return view(session, world)


def outcome(ours, theirs, metric):
    gap = (theirs - ours) * (-1 if metric in HIGHER_IS_BETTER else 1)
    return "tie" if abs(gap) <= TIE else "better" if gap > 0 else "worse"


@app.post("/api/reset")
def post_reset(request: Request, session: Session = Depends(visitor)):
    with session.lock:
        session.reset(request.app.state.world)
        return view(session, request.app.state.world)


@app.get("/")
def page():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
