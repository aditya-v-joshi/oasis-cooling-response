"""Small made-up examples whose answers can be worked out by hand.

One degree of latitude is about 69 miles, so 0.01 is about 0.69 miles
(inside the 1-mile limit) and 0.02 is about 1.4 miles (outside it).
"""
import itertools
import random

import pytest

from compare import FastObjective, Setup, planning_objective
from optimizer import Scenario, Site, Tract, miles, solve

EXPECTED = Scenario("expected")


def tract(id, people, weight=1.0, lat=0.0, blocks=("9-12",)):
    return Tract(id, lat, 0.0, weight, {b: people for b in blocks})


def site(id, capacity, lat=0.0, blocks=("9-12",), staff=1):
    return Site(id, lat, 0.0, capacity, staff, list(blocks))


def plan_for(tracts, sites, scenarios=(EXPECTED,), blocks=("9-12",),
             max_sites=99, total_staff=99, **options):
    return solve(tracts, sites, list(scenarios), list(blocks),
                 max_sites, total_staff, **options)


# ---------- the eight tests required by CLAUDE.md ----------

def test_1_one_tract_one_site_matches_hand_calculation():
    # 100 people, room for 60: 40 of 100 unserved.
    plan = plan_for([tract("A", 100)], [site("S", 60)])
    assert plan.status == "optimal"
    assert plan.served["A", "S", "9-12", "expected"] == pytest.approx(60)
    assert plan.objective == pytest.approx(0.40)


def test_2_room_for_one_site_picks_the_one_serving_both_tracts():
    tracts = [tract("north", 50, lat=0.01), tract("south", 50, lat=-0.01)]
    sites = [site("far_north", 100, lat=0.02), site("middle", 100, lat=0.0)]
    plan = plan_for(tracts, sites, max_sites=1)
    assert plan.active == {"middle"}
    assert plan.objective == pytest.approx(0)


@pytest.mark.parametrize("useless", [
    site("closed", 100, blocks=()), site("no_room", 0), site("too_far", 100, lat=0.02)],
    ids=lambda s: s.id)
def test_3_closed_zero_capacity_and_out_of_range_sites_serve_nobody(useless):
    plan = plan_for([tract("A", 100)], [useless])
    assert plan.served == {}
    assert plan.objective == pytest.approx(1.0)


def test_4_demand_above_capacity_reports_the_unserved_share():
    # Weight 2 fills first: 100 of A, then 20 of B. B leaves 80 unserved.
    plan = plan_for([tract("A", 100, weight=2), tract("B", 100, weight=1)], [site("S", 120)])
    assert plan.unserved_weighted["expected"] == pytest.approx(80 / 300)
    assert plan.unserved_total["expected"] == pytest.approx(80 / 200)


def test_5_equal_people_the_more_vulnerable_tract_is_served_first():
    plan = plan_for([tract("lower", 50, weight=1.2), tract("higher", 50, weight=1.8)],
                    [site("S", 50)])
    assert plan.served == {("higher", "S", "9-12", "expected"): pytest.approx(50)}


def test_6_site_closed_until_4pm_serves_only_after_4pm():
    day = ("9-12", "12-4", "4-7", "7-9")
    plan = plan_for([tract("A", 10, blocks=day)], [site("S", 10, blocks=("4-7", "7-9"))],
                    blocks=day)
    assert {block for _, _, block, _ in plan.served} == {"4-7", "7-9"}
    assert plan.objective == pytest.approx(0.5)


def neighborhoods():
    """Five far-apart tracts, each with a small old site and a big new one."""
    tracts = [tract(f"T{i}", 100, lat=i) for i in range(5)]
    old = [site(f"old{i}", 10, lat=i) for i in range(5)]
    new = [site(f"new{i}", 100, lat=i) for i in range(5)]
    return tracts, old, new


def test_7a_replanning_changes_at_most_three_sites():
    tracts, old, new = neighborhoods()
    in_use = {s.id for s in old}
    options = dict(max_sites=5, old_plan=in_use)
    assert len(plan_for(tracts, old + new, change_limit=99, **options).changed) == 10
    limited = plan_for(tracts, old + new, **options)
    # A swap is two changes, so 3 changes allow one swap (100 + 4 x 10 served).
    assert len(limited.changed) <= 3
    assert limited.objective == pytest.approx(1 - 140 / 500)


def test_7b_forced_closures_do_not_use_up_the_three_changes():
    tracts, old, new = neighborhoods()
    in_use = {s.id for s in old}
    old[0].blocks = old[1].blocks = []  # two sites closed by an approved update
    plan = plan_for(tracts, old + new, max_sites=99, old_plan=in_use)
    assert plan.forced_closed == {"old0", "old1"}
    assert len(plan.changed) == 3  # three new sites on top of the two closures
    assert len(plan.active ^ in_use) == 5


def test_8_all_sites_unavailable_is_100_percent_unserved():
    plan = plan_for([tract("A", 100)], [site("S1", 50, blocks=()), site("S2", 50, blocks=())],
                    old_plan={"S1", "S2"})
    assert plan.status == "optimal"
    assert plan.active == set()
    assert plan.unserved_weighted["expected"] == pytest.approx(1.0)


# ---------- extra checks on the parts those eight do not reach ----------

def test_average_and_worst_scenarios_are_combined_by_alpha():
    # Expected leaves 20% unserved, failure leaves 100%. Average 60%, worst 100%.
    fails = Scenario("S fails", failed_sites={"S"})
    plan = plan_for([tract("A", 100)], [site("S", 80)], [EXPECTED, fails], alpha=0.5)
    assert plan.unserved_weighted == pytest.approx({"expected": 0.2, "S fails": 1.0})
    assert plan.objective == pytest.approx(0.5 * 0.6 + 0.5 * 1.0)


def test_planning_for_a_failure_opens_a_backup_site():
    sites = [site("S1", 100), site("S2", 100)]
    either_fails = [EXPECTED, Scenario("S1 fails", failed_sites={"S1"}),
                    Scenario("S2 fails", failed_sites={"S2"})]
    assert len(plan_for([tract("A", 100)], sites).active) == 1
    plan = plan_for([tract("A", 100)], sites, either_fails)
    assert plan.active == {"S1", "S2"}
    # The tie-break may give up one millionth of the objective, so not exactly 0.
    assert plan.objective == pytest.approx(0, abs=1e-5)


def test_ties_go_to_the_plan_with_fewer_changes():
    plan = plan_for([tract("A", 50)], [site("S1", 50), site("S2", 50)], old_plan={"S2"})
    assert plan.active == {"S2"} and plan.changed == set()


def test_staff_budget_and_impossible_plans():
    a = [tract("A", 100)]
    sites = [site("big", 100, staff=5), site("small", 30, staff=2)]
    assert plan_for(a, sites, total_staff=4).active == {"small"}
    # Five sites open, only one allowed, three changes: no legal plan exists.
    five = [site(f"S{i}", 10) for i in range(5)]
    assert plan_for(a, five, max_sites=1, old_plan={s.id for s in five}).status == "infeasible"


def test_distance_is_in_miles():
    assert miles(39.0, -75.0, 40.0, -75.0) == pytest.approx(69.1, abs=0.1)


def test_matches_trying_every_combination_on_20_random_cases():
    """Everything in range and one block, so the best service for a fixed set of
    sites is simply: fill the total room in order of vulnerability."""
    rng = random.Random(7)
    for _ in range(20):
        tracts = [tract(f"T{i}", rng.randint(10, 100), rng.uniform(1, 2)) for i in range(4)]
        sites = [site(f"S{j}", rng.randint(10, 90), staff=rng.randint(1, 4)) for j in range(6)]
        scenarios = [EXPECTED, Scenario("fail", failed_sites={"S0", "S1"}),
                     Scenario("spike", demand_factor={"T0": 1.5})]
        best = 1.0
        for n in range(4):
            for chosen in itertools.combinations(sites, n):
                if sum(j.staff for j in chosen) > 8:
                    continue
                shares = []
                for s in scenarios:
                    room = sum(j.capacity for j in chosen if j.id not in s.failed_sites)
                    need = missed = 0
                    for t in sorted(tracts, key=lambda t: -t.weight):
                        people = t.demand["9-12"] * s.demand_factor.get(t.id, 1)
                        got = min(room, people)
                        room -= got
                        need += t.weight * people
                        missed += t.weight * (people - got)
                    shares.append(missed / need)
                best = min(best, 0.5 * sum(shares) / 3 + 0.5 * max(shares))
        plan = plan_for(tracts, sites, scenarios, max_sites=3, total_staff=8)
        assert plan.status == "optimal"
        assert plan.objective == pytest.approx(best, abs=1e-5)


# ---------- scenarios in which nobody needs cooling ----------

NOBODY = Scenario("nobody", demand_factor={"A": 0})


def test_a_scenario_without_demand_is_left_out_of_the_average():
    # 100 people, room for 60: 40% unserved in the one scenario that counts, not an average of 40% and 0%.
    setup = Setup([tract("A", 100)], [site("S", 60)], [EXPECTED, NOBODY], ["9-12"], 9, 9)
    plan = plan_for(setup.tracts, setup.sites, setup.scenarios)
    assert plan.objective == pytest.approx(0.40)
    assert plan.unserved_weighted == {"expected": pytest.approx(0.40), "nobody": 0}
    # The scoring used for all three strategies must agree.
    assert planning_objective(plan.active, setup) == pytest.approx(0.40)
    assert FastObjective(setup)(plan.active) == pytest.approx(0.40)


def test_no_demand_in_any_scenario_changes_nothing():
    setup = Setup([tract("A", 100)], [site("S", 60)], [NOBODY], ["9-12"], 9, 9)
    first = plan_for(setup.tracts, setup.sites, setup.scenarios)
    assert (first.status, first.active, first.objective) == ("optimal", set(), 0)
    again = plan_for(setup.tracts, setup.sites, setup.scenarios, old_plan={"S"})
    assert (again.active, again.changed, again.objective) == ({"S"}, set(), 0)
    assert planning_objective({"S"}, setup) == FastObjective(setup)({"S"}) == 0


def test_planning_needs_at_least_one_scenario():
    with pytest.raises(ValueError):
        plan_for([tract("A", 100)], [site("S", 60)], [])
