"""Milestone 3: run the real three-way comparison and print the report.

    python src/run_comparison.py

Every input comes from the locked files data/assumptions.json and
data/experiment.json. All results are SIMULATED.
"""
import json
import random
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from blocks import BLOCKS
from compare import HIGHER_IS_BETTER, Setup, apply_update, replan, score_disruptions, score_plan, summarize
from make_disruptions import top_quarter
from optimizer import Scenario, Site, Tract, solve

DATA = Path(__file__).resolve().parent.parent / "data"
METRICS = {"weighted_unserved": "Vulnerability-weighted unserved share",
           "total_unserved": "Total unserved share",
           "top_quarter_coverage": "Coverage of most vulnerable quarter (higher is better)"}
NAMES = {"keep_old": "Keep old plan", "greedy": "Greedy repair", "oasis": "Oasis"}


def load(name):
    return json.loads((DATA / name).read_text())


def scenario(d):
    return Scenario(d["name"], set(d.get("failed_sites", [])),
                    d.get("capacity_factor", {}), d.get("demand_factor", {}))


def load_inputs(rate=None):
    """Tracts, sites, planning scenarios and limits from the locked files."""
    assume = {k: v["value"] for k, v in load("assumptions.json").items() if k != "note"}
    rate = assume["demand_rate"] if rate is None else rate
    raw_tracts, raw_sites = load("processed/tracts.json"), load("processed/sites.json")
    tracts = [Tract(t["geoid"], t["centroid_lat"], t["centroid_lon"], t["weight"],
                    {b: t["population"] * rate for b in BLOCKS})
              for t in raw_tracts if t["population"]]
    sites = [Site(s["id"], s["lat"], s["lon"], assume["capacity_per_block"][s["category"]],
                  assume["staff_needed"][s["category"]], s["open_blocks"]) for s in raw_sites]
    planning = [scenario(d) for d in load("experiment.json")["planning_scenarios"]]
    limits = dict(max_sites=assume["max_open_sites"], total_staff=assume["total_staff"],
                  alpha=assume["alpha"], distance_limit=assume["distance_limit_miles"])
    return tracts, sites, planning, limits, assume["change_limit"]


def run(rate):
    """The whole experiment at one demand rate."""
    experiment, raw_tracts = load("experiment.json"), load("processed/tracts.json")
    tracts, sites, planning, limits, change_limit = load_inputs(rate)
    held_out = [scenario(d) for d in experiment["held_out_disruptions"]]
    most_vulnerable = top_quarter(raw_tracts)

    start = time.perf_counter()
    original = solve(tracts, sites, planning, list(BLOCKS), **limits)
    original_seconds = time.perf_counter() - start

    demo = experiment["demo_disruption"]
    left = demo["remaining_blocks"]
    usable = sorted(s.id for s in sites if s.id in original.active and set(s.blocks) & set(left))
    drawn = random.Random(demo["seed"]).sample(usable, demo["close"] + demo["reduce"])
    closed, reduced = drawn[:demo["close"]], drawn[demo["close"]:]
    after = apply_update(sites, left, closed, {j: demo["capacity_factor"] for j in reduced})
    setup = Setup(tracts, after, planning, left, change_limit=change_limit, **limits)
    results = replan(original.active, setup)

    expected = planning[0]
    before = Setup(tracts, sites, planning, left, **limits)
    scores = score_disruptions(results, setup, held_out, most_vulnerable)
    staff = {s.id: s.staff for s in sites}
    return {
        "demand_rate": rate,
        "people_per_block": sum(t.demand[left[0]] for t in tracts),
        "original": {"status": original.status, "tie_break": original.tie_break_status,
                     "seconds": original_seconds, "objective": original.objective,
                     "active": sorted(original.active),
                     "staff": sum(staff[j] for j in original.active),
                     "afternoon_before_demo": score_plan(original.active, before, expected, most_vulnerable)},
        "demo": {"closed": closed, "half_capacity": reduced},
        "every_site_open": score_plan({s.id for s in sites}, setup, expected, most_vulnerable),
        "strategies": {name: {
            "status": r.status, "tie_break": r.tie_break, "seconds": r.seconds,
            "planning_objective": r.objective, "active": sorted(r.active),
            "opened": sorted(r.active - original.active),
            "closed_by_choice": sorted(r.changed - r.active),
            "sites_changed": len(r.changed), "staff": sum(staff[j] for j in r.active),
            "demo_expected": score_plan(r.active, setup, expected, most_vulnerable),
        } for name, r in results.items()},
        "held_out_summary": {m: summarize(scores, m) for m in METRICS},
        "held_out_scores": scores,
    }


def show(r):
    o, demo = r["original"], r["demo"]
    lines = ["", "=" * 78, f"DEMAND RATE {r['demand_rate']:.1%} of residents per block "
             f"= {r['people_per_block']:,.0f} simulated people per block", "=" * 78,
             f"Original plan: {len(o['active'])} sites, {o['staff']} staff, objective "
             f"{o['objective']:.4f}, {o['status']} (tie-break {o['tie_break']}), {o['seconds']:.1f}s",
             "  " + ", ".join(o["active"]),
             f"Demo at noon: closed {', '.join(demo['closed'])}; half capacity {', '.join(demo['half_capacity'])}",
             "", "A. DEMO, expected conditions, noon to 9 PM",
             f"{'':<22}{'planning':>10}{'weighted':>10}{'total':>10}{'top-qtr':>10}{'sites':>8}{'solve':>9}",
             f"{'':<22}{'objective':>10}{'unserved':>10}{'unserved':>10}{'covered':>10}{'changed':>8}{'time':>9}  status"]

    def row(label, m, objective="", changed="", seconds="", status=""):
        return (f"{label:<22}{objective:>10}{m['weighted_unserved']:>10.2%}{m['total_unserved']:>10.2%}"
                f"{m['top_quarter_coverage']:>10.2%}{changed:>8}{seconds:>9}  {status}")
    lines.append(row("(before disruption)", o["afternoon_before_demo"]))
    for name, s in r["strategies"].items():
        status = s["status"] if name != "oasis" else f"{s['status']} (tie-break {s['tie_break']})"
        lines.append(row(NAMES[name], s["demo_expected"], f"{s['planning_objective']:.4f}",
                         s["sites_changed"], f"{s['seconds']:.2f}s", status))
    lines.append(row("(all 47 sites open)", r["every_site_open"]))
    for name, s in r["strategies"].items():
        if s["sites_changed"]:
            lines.append(f"  {NAMES[name]}: opens {', '.join(s['opened']) or 'none'}; "
                         f"closes {', '.join(s['closed_by_choice']) or 'none'}")
    lines += ["", "B. 30 HELD-OUT DISRUPTIONS (plans frozen, not used in planning)"]
    for metric, title in METRICS.items():
        lines.append(f"  {title}")
        for name, s in r["held_out_summary"][metric].items():
            record = s.get("oasis_record")
            lines.append(f"    {NAMES[name]:<16}average {s['average']:>7.2%}   worst {s['worst']:>7.2%}" + (
                f"   Oasis wins {record['wins']}, ties {record['ties']}, loses {record['losses']}"
                if record else ""))
    lines.append("  Cases where Oasis loses (percentage points worse):")
    found = False
    for metric in METRICS:
        sign = -1 if metric in HIGHER_IS_BETTER else 1
        for rival in ("keep_old", "greedy"):
            gaps = [(100 * sign * (a[metric] - b[metric]), n + 1) for n, (a, b) in enumerate(
                zip(r["held_out_scores"]["oasis"], r["held_out_scores"][rival]))]
            lost = [f"#{n} by {g:.2f}" for g, n in gaps if g > 0.001]
            if lost:
                found = True
                lines.append(f"    {metric} vs {NAMES[rival]}: {', '.join(lost)}")
    if not found:
        lines.append("    none")
    return "\n".join(lines)


def main():
    assume = load("assumptions.json")
    main_rate = assume["demand_rate"]["value"]
    rates = [main_rate] + assume["demand_rate_sensitivity"]["value"]
    with ProcessPoolExecutor(max_workers=len(rates)) as pool:
        runs = list(pool.map(run, rates))
    text = "\n".join(["OASIS THREE-WAY COMPARISON. SIMULATED demand, capacity, staffing and disruptions.",
                      "MAIN RESULT", show(runs[0]), "", "SENSITIVITY CHECKS (do not replace the main result)"]
                     + [show(r) for r in runs[1:]])
    out = DATA / "results"
    out.mkdir(exist_ok=True)
    (out / "comparison.json").write_text(json.dumps(runs, indent=1))
    (out / "comparison.txt").write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
