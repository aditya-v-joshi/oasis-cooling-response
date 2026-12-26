"""Re-plan after an approved update, three ways, under identical conditions.

  keep_old  same sites minus any forced closed
  greedy    repeatedly make the single best move (open, close, or swap), up to the change limit
  oasis     the optimizer

All three are scored by the same `score_plan`, which reassigns people as well as
possible for a fixed set of sites. No strategy grades its own work.
"""
import time
from dataclasses import dataclass, replace

from ortools.linear_solver import pywraplp

from optimizer import miles, solve

TIE = 1e-5  # differences smaller than this are ties (solver tolerance is 1e-6)
HIGHER_IS_BETTER = {"top_quarter_coverage"}


@dataclass
class Setup:
    """Everything the three strategies must share."""
    tracts: list
    sites: list
    scenarios: list
    blocks: list
    max_sites: int
    total_staff: float
    alpha: float = 0.5
    distance_limit: float = 1.0
    change_limit: int = 3


@dataclass
class Result:
    active: set
    changed: set
    objective: float  # planning objective, from score_plan
    status: str  # solver status, or "rule" for the two simple strategies
    seconds: float
    tie_break: str = "rule"


def apply_update(sites, remaining_blocks, closed=(), capacity_factor=None):
    """Turn approved facts into new site data. The originals are not modified."""
    factor = capacity_factor or {}
    unknown = (set(closed) | set(factor)) - {s.id for s in sites}
    if unknown:
        raise ValueError(f"Unknown sites: {sorted(unknown)}")
    return [replace(s, capacity=s.capacity * factor.get(s.id, 1),
                    blocks=[b for b in s.blocks
                            if s.id not in closed or b not in remaining_blocks])
            for s in sites]


def score_plan(active, setup, scenario, top_quarter=()):
    """Serve as much weighted need as possible with these sites, then measure it."""
    solver = pywraplp.Solver.CreateSolver("GLOP")
    open_sites = [j for j in setup.sites
                  if j.id in active and j.id not in scenario.failed_sites]
    top_quarter = set(top_quarter)
    goal, served = solver.Objective(), []
    goal.SetMaximization()
    room = {(j.id, b): solver.Constraint(0, j.room(b) * scenario.capacity_factor.get(j.id, 1))
            for j in open_sites for b in setup.blocks if b in j.blocks}
    need = need_weighted = need_top = 0
    for t in setup.tracts:
        near = [j for j in open_sites
                if miles(t.lat, t.lon, j.lat, j.lon) <= setup.distance_limit]
        for b in setup.blocks:
            people = t.demand.get(b, 0) * scenario.demand_factor.get(t.id, 1)
            need += people
            need_weighted += t.weight * people
            need_top += people if t.id in top_quarter else 0
            usable = [j for j in near if (j.id, b) in room]
            if not people or not usable:
                continue
            limit = solver.Constraint(0, people)
            for j in usable:
                z = solver.NumVar(0, solver.infinity(), "")
                limit.SetCoefficient(z, 1)
                room[j.id, b].SetCoefficient(z, 1)
                goal.SetCoefficient(z, t.weight)
                served.append((t, z))
    if served and solver.Solve() != pywraplp.Solver.OPTIMAL:
        raise RuntimeError("Scoring did not solve to optimality")
    met = [(t, z.solution_value()) for t, z in served]
    return {
        "weighted_unserved": 1 - sum(t.weight * n for t, n in met) / need_weighted
        if need_weighted else 0.0,
        "total_unserved": 1 - sum(n for _, n in met) / need if need else 0.0,
        "top_quarter_coverage": sum(n for t, n in met if t.id in top_quarter) / need_top
        if need_top else None,
    }


def planning_objective(active, setup):
    shares = [score_plan(active, setup, s)["weighted_unserved"] for s in setup.scenarios]
    return setup.alpha * sum(shares) / len(shares) + (1 - setup.alpha) * max(shares)


class FastObjective:
    """planning_objective for many similar plans, used by greedy repair.

    Same model as score_plan, but each scenario and block is built once. Trying another plan only changes which
    sites have room. Groups of open sites that share no tract cannot affect each other, so each group is solved
    alone and remembered.
    """

    def __init__(self, setup):
        self.setup, self.parts = setup, []
        for scenario in setup.scenarios:
            need, blocks = 0, []
            for b in setup.blocks:
                people = {t.id: t.demand.get(b, 0) * scenario.demand_factor.get(t.id, 1) for t in setup.tracts}
                need += sum(t.weight * people[t.id] for t in setup.tracts)
                solver = pywraplp.Solver.CreateSolver("GLOP")
                rooms = {j.id: (solver.Constraint(0, 0), j.room(b) * scenario.capacity_factor.get(j.id, 1))
                         for j in setup.sites if b in j.blocks and j.id not in scenario.failed_sites}
                shares_tract = {j: set() for j in rooms}
                goal = solver.Objective()
                goal.SetMaximization()
                for t in setup.tracts:
                    near = [j for j in setup.sites
                            if j.id in rooms and miles(t.lat, t.lon, j.lat, j.lon) <= setup.distance_limit]
                    if not people[t.id] or not near:
                        continue
                    limit = solver.Constraint(0, people[t.id])
                    for j in near:
                        shares_tract[j.id].update(k.id for k in near)
                        z = solver.NumVar(0, solver.infinity(), "")
                        limit.SetCoefficient(z, 1)
                        rooms[j.id][0].SetCoefficient(z, 1)
                        goal.SetCoefficient(z, t.weight)
                blocks.append((solver, rooms, shares_tract, {}))
            self.parts.append((need, blocks))

    @staticmethod
    def _served(active, solver, rooms, shares_tract, seen):
        total, left = 0.0, active & rooms.keys()
        while left:
            group, todo = set(), [min(left)]
            while todo:
                site = todo.pop()
                if site not in group:
                    group.add(site)
                    todo += shares_tract[site] & left
            left = left - group
            key = frozenset(group)
            if key not in seen:
                for site, (constraint, room) in rooms.items():
                    constraint.SetUb(room if site in key else 0)
                if solver.NumVariables() and solver.Solve() != pywraplp.Solver.OPTIMAL:
                    raise RuntimeError("Scoring did not solve to optimality")
                seen[key] = solver.Objective().Value() if solver.NumVariables() else 0.0
            total += seen[key]
        return total

    def __call__(self, active):
        shares = [1 - sum(self._served(active, *b) for b in blocks) / need if need else 0.0
                  for need, blocks in self.parts]
        return self.setup.alpha * sum(shares) / len(shares) + (1 - self.setup.alpha) * max(shares)


def forced_closed(setup):
    return {j.id for j in setup.sites if not set(j.blocks) & set(setup.blocks)}


def keep_old(old, setup):
    return set(old) - forced_closed(setup)


def greedy_repair(old, setup):
    """Best single move each round: open a site, close a site, or swap one for
    another. A swap uses two changes. Equal moves go to the one with fewer changes."""
    active, changed = keep_old(old, setup), set()
    staff = {j.id: j.staff for j in setup.sites}
    objective = FastObjective(setup)
    best = objective(active)
    while len(changed) < setup.change_limit:
        free = sorted(set(staff) - forced_closed(setup) - changed)
        moves = [(j,) for j in free]
        if setup.change_limit - len(changed) >= 2:
            moves += [(out, into) for out in free if out in active
                      for into in free if into not in active]
        options = []
        for move in moves:
            trial = active ^ set(move)
            if (len(trial) <= setup.max_sites
                    and sum(staff[k] for k in trial) <= setup.total_staff):
                options.append((objective(trial), len(move), move))
        if not options:
            break
        lowest = min(options)[0]
        if lowest >= best - TIE:
            break
        best, _, chosen = min((o for o in options if o[0] <= lowest + TIE),
                              key=lambda o: (o[1], o[0], o[2]))
        active, changed = active ^ set(chosen), changed | set(chosen)
    return active


def replan(old, setup, time_limit_seconds=60):
    """Run all three strategies from the same old plan and the same facts."""
    def oasis():
        plan = solve(setup.tracts, setup.sites, setup.scenarios, setup.blocks,
                     setup.max_sites, setup.total_staff, setup.alpha,
                     setup.distance_limit, old, setup.change_limit, time_limit_seconds)
        if plan.active is None:
            raise RuntimeError(f"Oasis found no plan: {plan.status}")
        return plan.active, plan.status, plan.tie_break_status

    results = {}
    for name, run in (("keep_old", lambda: (keep_old(old, setup), "rule", "rule")),
                      ("greedy", lambda: (greedy_repair(old, setup), "rule", "rule")),
                      ("oasis", oasis)):
        start = time.perf_counter()
        active, status, tie_break = run()
        seconds = time.perf_counter() - start
        results[name] = Result(active, (active ^ set(old)) - forced_closed(setup),
                               planning_objective(active, setup), status, seconds, tie_break)
    return results


def score_disruptions(results, setup, disruptions, top_quarter=()):
    """Score each frozen plan on each disruption: {strategy: [metrics, ...]}"""
    return {name: [score_plan(r.active, setup, d, top_quarter) for d in disruptions]
            for name, r in results.items()}


def summarize(scores, metric):
    """Average and worst per strategy, plus Oasis's record against each rival."""
    sign = -1 if metric in HIGHER_IS_BETTER else 1  # after this, lower is better
    values = {name: [row[metric] for row in rows if row[metric] is not None]
              for name, rows in scores.items()}
    summary = {name: {"average": sum(v) / len(v), "worst": sign * max(sign * n for n in v)}
               for name, v in values.items()}
    for name in values:
        if name != "oasis":
            gaps = [sign * (o - r) for o, r in zip(values["oasis"], values[name])]
            summary[name]["oasis_record"] = {
                "wins": sum(g < -TIE for g in gaps), "ties": sum(abs(g) <= TIE for g in gaps),
                "losses": sum(g > TIE for g in gaps)}
    return summary
