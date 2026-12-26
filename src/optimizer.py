"""Choose which cooling sites to run so the least vulnerable need goes unserved.

Two kinds of decision:
  x[site]                          1 if the site is active. Shared by all scenarios.
  z[tract, site, block, scenario]  people from that tract served at that site.
"""
import math
from dataclasses import dataclass, field
from functools import lru_cache

from ortools.linear_solver import pywraplp

TOLERANCE = 1e-6  # how much the tie-break may give up on the main objective
STATUS = {
    pywraplp.Solver.OPTIMAL: "optimal",
    pywraplp.Solver.FEASIBLE: "feasible",  # a valid plan, not proven best
    pywraplp.Solver.INFEASIBLE: "infeasible",
}


@dataclass
class Tract:
    id: str
    lat: float
    lon: float
    weight: float
    demand: dict  # block -> people seeking cooling


@dataclass
class Site:
    id: str
    lat: float
    lon: float
    capacity: float  # people per block
    staff: float
    blocks: list  # blocks the site can open, after approved updates
    block_factor: dict = field(default_factory=dict)  # block -> share of capacity left

    def room(self, block):
        return self.capacity * self.block_factor.get(block, 1)


@dataclass
class Scenario:
    """What might go wrong next. Anything not mentioned stays as expected."""
    name: str
    failed_sites: set = field(default_factory=set)
    capacity_factor: dict = field(default_factory=dict)  # site id -> multiplier
    demand_factor: dict = field(default_factory=dict)  # tract id -> multiplier


@dataclass
class Plan:
    status: str  # optimal, feasible, infeasible or no_solution
    tie_break_status: str = None
    objective: float = None
    active: set = None
    changed: set = None  # changes that count toward the limit
    forced_closed: set = None
    unserved_weighted: dict = None  # scenario -> vulnerability-weighted share
    unserved_total: dict = None  # scenario -> plain share of people
    served: dict = None  # (tract, site, block, scenario) -> people


@lru_cache(maxsize=None)  # the same distances are needed thousands of times
def miles(lat1, lon1, lat2, lon2):
    """Straight-line (great-circle) distance."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    h = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * 3958.8 * math.asin(math.sqrt(h))


def has_need(tracts, blocks, scenario):
    """Does anyone need cooling in this scenario?"""
    return any(t.weight * t.demand.get(b, 0) * scenario.demand_factor.get(t.id, 1) > 0 for t in tracts for b in blocks)


def combine(shares, alpha):
    """The planning objective, from the unserved share of each scenario in which someone needs cooling."""
    return alpha * sum(shares) / len(shares) + (1 - alpha) * max(shares) if shares else 0.0


def solve(tracts, sites, scenarios, blocks, max_sites, total_staff,
          alpha=0.5, distance_limit=1.0, old_plan=None, change_limit=3,
          time_limit_seconds=60):
    """Find the best plan for `blocks` (when re-planning, only the blocks left).

    old_plan is the set of site ids active now, or None for a first plan.
    """
    if not scenarios:
        raise ValueError("Planning needs at least one scenario.")
    solver = pywraplp.Solver.CreateSolver("SCIP")
    solver.SetTimeLimit(int(time_limit_seconds * 1000))

    def demand(t, b, s):
        return t.demand.get(b, 0) * s.demand_factor.get(t.id, 1)

    def capacity(j, b, s):
        available = b in j.blocks and j.id not in s.failed_sites
        return j.room(b) * s.capacity_factor.get(j.id, 1) if available else 0

    x = {j.id: solver.BoolVar(f"x[{j.id}]") for j in sites}
    in_range = [(t, j) for t in tracts for j in sites
                if miles(t.lat, t.lon, j.lat, j.lon) <= distance_limit]
    z = {(t.id, j.id, b, s.name): solver.NumVar(0, solver.infinity(), "")
         for t, j in in_range for b in blocks for s in scenarios}

    # Group z once so each constraint can be written quickly.
    at_site, from_tract = {}, {}
    for (t, j, b, s), people in z.items():
        at_site.setdefault((j, b, s), []).append(people)
        from_tract.setdefault((t, b, s), []).append(people)

    for s in scenarios:
        for b in blocks:
            for j in sites:
                solver.Add(solver.Sum(at_site.get((j.id, b, s.name), []))
                           <= capacity(j, b, s) * x[j.id])
            for t in tracts:
                solver.Add(solver.Sum(from_tract.get((t.id, b, s.name), []))
                           <= demand(t, b, s))

    solver.Add(solver.Sum(x.values()) <= max_sites)
    solver.Add(solver.Sum(j.staff * x[j.id] for j in sites) <= total_staff)

    # A site with no usable block left is closed by events, not by our choice.
    closed = {j.id for j in sites if not set(j.blocks) & set(blocks)}
    for j in closed:
        solver.Add(x[j] == 0)

    # A change is opening a site that was closed, or closing one that was open.
    previous = set(old_plan or ())
    changes = solver.Sum(1 - x[j] if j in previous else x[j]
                         for j in x if j not in closed)
    if old_plan is not None:
        solver.Add(changes <= change_limit)

    # Unserved share per scenario, and the worst of them.
    worst = solver.NumVar(0, 1, "worst")
    shares = []
    for s in scenarios:
        need = sum(t.weight * demand(t, b, s) for t in tracts for b in blocks)
        if need == 0:
            continue  # nobody needs cooling, so this scenario has no unserved share to average
        served = solver.Sum(t.weight * people for t in tracts for b in blocks
                            for people in from_tract.get((t.id, b, s.name), []))
        shares.append(1 - served * (1 / need))
        solver.Add(worst >= shares[-1])
    objective = (alpha / max(len(shares), 1)) * solver.Sum(shares) + (1 - alpha) * worst

    def read_solution():
        active = {j for j in x if x[j].solution_value() > 0.5}
        people = {k: v.solution_value() for k, v in z.items() if v.solution_value() > 1e-6}
        weighted, total = {}, {}
        for s in scenarios:
            need = need_weighted = met = met_weighted = 0
            for t in tracts:
                d = sum(demand(t, b, s) for b in blocks)
                need, need_weighted = need + d, need_weighted + t.weight * d
                got = sum(n for (tt, _, _, ss), n in people.items()
                          if tt == t.id and ss == s.name)
                met, met_weighted = met + got, met_weighted + t.weight * got
            total[s.name] = 1 - met / need if need else 0.0
            weighted[s.name] = 1 - met_weighted / need_weighted if need_weighted else 0.0
        values = [weighted[s.name] for s in scenarios if has_need(tracts, blocks, s)]
        return Plan(status=status, active=active, served=people,
                    objective=combine(values, alpha),
                    changed=None if old_plan is None else (active ^ previous) - closed,
                    forced_closed=closed & previous,
                    unserved_weighted=weighted, unserved_total=total)

    # First solve: the best objective.
    solver.Minimize(objective)
    status = STATUS.get(solver.Solve(), "no_solution")
    if status not in ("optimal", "feasible"):
        return Plan(status=status)
    plan = read_solution()

    # Second solve: hold that objective and make the fewest changes.
    # For a first plan this means opening no more sites than needed.
    solver.Add(objective <= solver.Objective().Value() + TOLERANCE)
    solver.Minimize(changes)
    tie_break = STATUS.get(solver.Solve(), "no_solution")
    if tie_break in ("optimal", "feasible"):
        plan = read_solution()
    plan.tie_break_status = tie_break
    return plan
