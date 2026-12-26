"""Write the experiment's scenarios and disruptions. Run once, before comparing.

    python src/make_disruptions.py

Uses only site locations and heat scores: no population, no plan, no results.
"""
import json
import random
from pathlib import Path

from optimizer import miles

DATA = Path(__file__).resolve().parent.parent / "data"
HELD_OUT_SEED = 20261225


def top_quarter(tracts):
    """The most vulnerable quarter of tracts that have a published score."""
    scored = sorted((t for t in tracts if t["hvi_score"] is not None),
                    key=lambda t: (-t["hvi_score"], t["geoid"]))
    return [t["geoid"] for t in scored[:len(scored) // 4]]


def planning_scenarios(tracts, sites):
    score = {t["geoid"]: t["hvi_score"] for t in tracts}
    ranked = sorted((s for s in sites if score[s["tract"]] is not None),
                    key=lambda s: (-score[s["tract"]], s["id"]))
    return [
        {"name": "expected"},
        {"name": "sites_fail", "failed_sites": [s["id"] for s in ranked[:3]]},
        {"name": "demand_spike", "demand_factor": {g: 1.5 for g in top_quarter(tracts)}},
    ]


def held_out(tracts, sites, count=30, seed=HELD_OUT_SEED):
    """Each mixes site failures, reduced capacity and a local demand spike."""
    rng = random.Random(seed)
    ids = sorted(s["id"] for s in sites)
    tracts = sorted(tracts, key=lambda t: t["geoid"])
    result = []
    for n in range(1, count + 1):
        hit = rng.sample(ids, rng.randint(1, 5) + rng.randint(0, 4))
        failures = rng.randint(1, min(5, len(hit)))
        centre = rng.choice(tracts)
        factor = round(rng.uniform(1.25, 2.0), 2)
        result.append({
            "name": f"held_out_{n:02d}",
            "failed_sites": hit[:failures],
            "capacity_factor": {j: round(rng.uniform(0.25, 0.75), 2) for j in hit[failures:]},
            "demand_factor": {t["geoid"]: factor for t in tracts if miles(
                centre["centroid_lat"], centre["centroid_lon"],
                t["centroid_lat"], t["centroid_lon"]) <= 1.5},
        })
    return result


def main():
    tracts = json.loads((DATA / "processed/tracts.json").read_text())
    sites = json.loads((DATA / "processed/sites.json").read_text())
    experiment = {
        "note": "SIMULATED. Fixed before any comparison was run. Do not change after seeing results.",
        "planning_scenarios_rule": "Expected conditions; the 3 sites in the highest-scoring tracts "
                                   "fail; demand is 1.5 times higher in the most vulnerable quarter of tracts.",
        "planning_scenarios": planning_scenarios(tracts, sites),
        "demo_disruption": {
            "rule": "At noon, sort the original plan's active sites that can still open today by id. "
                    "With this seed, draw 3: the first 2 close for the day, the third drops to half capacity.",
            "seed": 2026, "remaining_blocks": ["12-4", "4-7", "7-9"],
            "close": 2, "reduce": 1, "capacity_factor": 0.5},
        "held_out_rule": "After the demo disruption each strategy's plan is frozen, then scored on each "
                         "of these without re-planning. People may be reassigned. Per disruption: 1-5 sites "
                         "fail, others drop to 25-75% capacity, and demand rises 1.25-2 times within 1.5 "
                         "miles of a random tract. Drawn from all candidate sites, not only active ones.",
        "held_out_seed": HELD_OUT_SEED,
        "held_out_disruptions": held_out(tracts, sites),
    }
    (DATA / "experiment.json").write_text(json.dumps(experiment, indent=1))


if __name__ == "__main__":
    main()
