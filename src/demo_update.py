"""One full example: message -> proposals -> checks -> planner -> new plan.

    python src/demo_update.py

Uses one live AI call. The message and all planning numbers are SIMULATED.
"""
from run_comparison import load, load_inputs
from blocks import BLOCKS
from extract import extract
from optimizer import solve
from updates import NeedsAnswer, UpdateDesk

MESSAGE = ("Frankford Libary lost its AC and is closed until 4. Logan Library is closing at 3pm, and Stenton Park "
           "is missing 2 staff from 4 to 7. Haddington is at half capacity. Roxborough library is closed today.")


def main():
    tracts, sites, scenarios, limits, change_limit = load_inputs()
    original = solve(tracts, sites, scenarios, list(BLOCKS), **limits).active
    desk = UpdateDesk(load("processed/sites.json"), load("assumptions.json"), extract, now="12:00")

    print(f"1. MESSAGE at noon (simulated)\n   {MESSAGE}\n")
    records = desk.submit(MESSAGE)
    print(f"2. PROPOSED UPDATES, read by {records[0].source}")

    def show(r):
        print(f"   #{r.id} {desk.describe(r)}\n      quote: “{r.proposal.quote}”")
        asks = desk.questions(r)
        for q in asks:
            print(f"      ASK ({q.about}): {q.text}")
        if not asks:
            print("      checks passed, waiting for approval")
    for r in records:
        show(r)
    for sentence in desk.unread(MESSAGE, records):
        print(f"   WARNING, not turned into an update: “{sentence}”. Sending it again on its own:")
        for r in desk.submit(sentence):
            records.append(r)
            show(r)

    print("\n3. PLANNER DECISIONS")
    same = desk.sites() == UpdateDesk(list(desk.rows.values()), load("assumptions.json"), extract).sites()
    print(f"   Site data still untouched before any approval: {same}")
    for r in records:
        if r.site_id == "haddington" and desk.questions(r):
            try:
                desk.approve(r.id)
            except NeedsAnswer:
                print(f"   #{r.id} approval refused: a question is still open")
            left = desk.answer(r.id, start_time="12:00", end_time="19:00")
            print(f"   #{r.id} planner answers: noon to 7 PM. Open questions left: {len(left)}")
        if desk.questions(r):
            desk.reject(r.id, "not one of our sites")
            print(f"   #{r.id} REJECTED: not one of our sites")
        else:
            desk.approve(r.id)
            print(f"   #{r.id} APPROVED: {desk.describe(r)}")

    print("\n4. EFFECT ON SITE DATA (whole blocks, conservative)")
    before = {s.id: s for s in sites}
    for s in desk.sites():
        old = before[s.id]
        if s != old:
            def rooms(x):
                return ", ".join(f"{b}: {x.room(b):g}" if b in x.blocks else f"{b}: closed" for b in list(BLOCKS)[1:])
            print(f"   {desk.name(s.id)}\n      was {rooms(old)}\n      now {rooms(s)}")

    plan = desk.replan(original, tracts, scenarios, limits, change_limit)

    def names(ids):
        return ", ".join(desk.name(i) for i in ids) or "none"
    print(f"\n5. NEW PLAN ({plan['status']}), {plan['changes_used']} of {change_limit} changes used\n"
          f"   Opens: {names(plan['opened'])}\n   Closes by choice: {names(plan['closed_by_choice'])}\n"
          f"   Forced closed for the rest of the day: {names(plan['forced_closed'])}")
    for key, label in (("weighted_unserved", "Vulnerability-weighted unserved"), ("total_unserved", "Total unserved")):
        print(f"   {label}: {plan['without_replanning'][key]:.2%} without re-planning, {plan['expected'][key]:.2%} with")
    print("\n6. EVENT HISTORY")
    for e in desk.history:
        detail = e.get("fact") or e.get("reason") or e.get("answers") or ""
        print(f"   {e['n']:>2} {e['event']}{' #' + str(e['update']) if 'update' in e else ''} {detail}")


if __name__ == "__main__":
    main()
