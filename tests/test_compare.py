"""Three-way comparison on small made-up examples."""
import json
import random
from pathlib import Path

import pytest

import make_disruptions
from compare import (FastObjective, Setup, apply_update, greedy_repair, keep_old,
                     planning_objective, replan, score_disruptions, score_plan, summarize)
from optimizer import Scenario, Site, Tract, solve

EXPECTED = Scenario("expected")
DATA = Path(__file__).resolve().parent.parent / "data"


def tract(id, people, weight=1.0, lat=0.0, blocks=("9-12",)):
    return Tract(id, lat, 0.0, weight, {b: people for b in blocks})


def site(id, capacity, lat=0.0, blocks=("9-12",), staff=1):
    return Site(id, lat, 0.0, capacity, staff, list(blocks))


def setup_for(tracts, sites, scenarios=(EXPECTED,), blocks=("9-12",),
              max_sites=99, total_staff=99, **options):
    return Setup(tracts, sites, list(scenarios), list(blocks), max_sites, total_staff, **options)


def test_update_closes_later_blocks_and_leaves_the_original_alone():
    day = ("9-12", "12-4", "4-7")
    before = [site("A", 100, blocks=day), site("B", 100, blocks=day)]
    after = apply_update(before, ["12-4", "4-7"], closed=["A"], capacity_factor={"B": 0.5})
    assert after[0].blocks == ["9-12"] and after[1].capacity == 50
    assert before[0].blocks == list(day) and before[1].capacity == 100
    with pytest.raises(ValueError):
        apply_update(before, ["12-4"], closed=["not a site"])


def test_score_matches_hand_calculation():
    # Room for 120: all 100 of A (weight 2), then 20 of B. B misses 80.
    setup = setup_for([tract("A", 100, 2), tract("B", 100, 1)], [site("S", 120)])
    score = score_plan({"S"}, setup, EXPECTED, top_quarter=["B"])
    assert score == pytest.approx({"weighted_unserved": 80 / 300, "total_unserved": 80 / 200,
                                   "top_quarter_coverage": 20 / 100})


def test_keep_old_drops_the_closed_site_and_reassigns_its_people():
    setup = setup_for([tract("A", 60)], [site("S1", 60, blocks=()), site("S2", 40)])
    assert keep_old({"S1", "S2"}, setup) == {"S2"}
    # Everyone moves to S2, which has room for 40 of 60.
    assert score_plan({"S2"}, setup, EXPECTED)["weighted_unserved"] == pytest.approx(20 / 60)


def test_greedy_takes_the_best_change_first_and_stops_at_three():
    tracts = [tract(f"T{i}", 100, lat=i) for i in range(5)]
    sites = [site(f"S{i}", 20 * (i + 1), lat=i) for i in range(5)]
    assert greedy_repair(set(), setup_for(tracts, sites)) == {"S2", "S3", "S4"}
    assert greedy_repair(set(), setup_for(tracts, sites, total_staff=2)) == {"S3", "S4"}


def test_greedy_stops_when_nothing_helps():
    setup = setup_for([tract("A", 50)], [site("S1", 50), site("S2", 50)])
    assert greedy_repair({"S1"}, setup) == {"S1"}


def test_greedy_can_swap_and_a_swap_uses_two_changes():
    # One site allowed: neither opening nor closing alone can help, a swap can.
    setup = setup_for([tract("A", 100)], [site("small", 10), site("big", 100)], max_sites=1)
    results = replan({"small"}, setup)
    assert results["greedy"].active == results["oasis"].active == {"big"}
    assert results["greedy"].changed == {"small", "big"}


def test_greedy_swaps_stay_inside_the_three_changes():
    # Several swaps would help, but only one fits in three changes. Best: open new2
    # (90) beside old2 (10) to serve all 100 there, and close old0. old1 keeps 10.
    tracts = [tract(f"T{i}", 100, lat=i) for i in range(3)]
    sites = [site(f"old{i}", 10, lat=i) for i in range(3)]
    sites += [site(f"new{i}", 70 + 10 * i, lat=i) for i in range(3)]
    result = replan({"old0", "old1", "old2"}, setup_for(tracts, sites, max_sites=3))["greedy"]
    assert result.active == {"old1", "old2", "new2"}
    assert result.objective == pytest.approx(1 - 110 / 300)


def test_greedy_swaps_obey_the_staff_budget():
    sites = [site("small", 10, staff=1), site("big", 100, staff=3)]
    setup = setup_for([tract("A", 100)], sites, max_sites=1, total_staff=2)
    assert greedy_repair({"small"}, setup) == {"small"}


def test_oasis_can_combine_three_changes_when_greedy_is_stuck():
    # Four staff. "large" uses all four; the two small sites use two each and
    # together hold more. No single open, close or swap improves on "large".
    sites = [site("large", 50, staff=4), site("s1", 40, staff=2), site("s2", 40, staff=2)]
    results = replan({"large"}, setup_for([tract("A", 100)], sites, total_staff=4))
    assert results["greedy"].active == {"large"}
    assert results["oasis"].active == {"s1", "s2"}
    assert results["oasis"].status == "optimal"


def test_oasis_can_lose_on_a_disruption_it_did_not_plan_for():
    """The held-out test is a real test: a better plan on paper can do worse."""
    setup = setup_for([tract("A", 100)], [site("small", 60), site("big", 100)], max_sites=1)
    results = replan({"small"}, setup)
    surprise = Scenario("big fails", failed_sites={"big"})
    scores = score_disruptions(results, setup, [EXPECTED, surprise])
    summary = summarize(scores, "weighted_unserved")
    assert summary["oasis"] == pytest.approx({"average": 0.5, "worst": 1.0})
    assert summary["keep_old"]["average"] == pytest.approx(0.4)
    assert summary["keep_old"]["oasis_record"] == {"wins": 1, "ties": 0, "losses": 1}


def test_worst_coverage_is_the_lowest():
    rows = {n: [{"top_quarter_coverage": c} for c in v]
            for n, v in {"oasis": [0.9, 0.5], "greedy": [0.8, 0.5]}.items()}
    summary = summarize(rows, "top_quarter_coverage")
    assert summary["oasis"]["worst"] == 0.5
    assert summary["greedy"]["oasis_record"] == {"wins": 1, "ties": 1, "losses": 0}


def test_ten_random_cases_follow_the_rules():
    """Everyone obeys the limits, the optimizer agrees with the separate scorer,
    and an optimal Oasis never trails on its own planning objective."""
    rng = random.Random(11)
    blocks = ["9-12", "12-4", "4-7"]
    for _ in range(10):
        tracts = [tract(f"T{i}", rng.randint(10, 80), rng.uniform(1, 2),
                        rng.uniform(0, 0.05), blocks) for i in range(8)]
        sites = [site(f"S{j}", rng.randint(20, 90), rng.uniform(0, 0.05),
                      rng.sample(blocks, rng.randint(1, 3)), rng.randint(1, 4)) for j in range(9)]
        scenarios = [EXPECTED, Scenario("fail", failed_sites={"S0", "S1"}),
                     Scenario("spike", demand_factor={"T0": 1.5, "T1": 1.5})]
        old = solve(tracts, sites, scenarios, blocks, 5, 12).active
        left = blocks[1:]
        after = apply_update(sites, left, closed=sorted(old)[:2])
        setup = setup_for(tracts, after, scenarios, left, 5, 12)
        results = replan(old, setup)
        fast = FastObjective(setup)
        for _ in range(20):
            trial = set(rng.sample([s.id for s in sites], rng.randint(0, 6)))
            assert fast(trial) == pytest.approx(planning_objective(trial, setup), abs=1e-8)
        staff = {s.id: s.staff for s in sites}
        for r in results.values():
            assert len(r.changed) <= 3 and len(r.active) <= 5
            assert sum(staff[j] for j in r.active) <= 12
            assert not r.active & set(sorted(old)[:2])
        assert results["oasis"].status == "optimal"
        check = solve(tracts, after, scenarios, left, 5, 12, old_plan=old)
        assert results["oasis"].objective == pytest.approx(check.objective, abs=1e-5)
        assert results["oasis"].objective <= results["greedy"].objective + 1e-5
        assert results["greedy"].objective <= results["keep_old"].objective + 1e-9


def test_committed_disruptions_come_from_their_seed_and_rule():
    saved = json.loads((DATA / "experiment.json").read_text())
    tracts = json.loads((DATA / "processed/tracts.json").read_text())
    sites = json.loads((DATA / "processed/sites.json").read_text())
    assert saved["held_out_disruptions"] == make_disruptions.held_out(tracts, sites)
    assert saved["planning_scenarios"] == make_disruptions.planning_scenarios(tracts, sites)
    assert len(saved["held_out_disruptions"]) == 30
