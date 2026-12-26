"""Score the AI and the keyword parser on the same messages with the same rules.

    python src/evaluate.py evaluation/dev_messages.json

Both go through the same code checks. An AI failure counts as a failure here: the
backup parser is never used to fill in for the AI.
"""
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from itertools import permutations
from pathlib import Path

from ai_client import AIUnavailable
from extract import MODEL, ask_ai, extract_keywords
from updates import Extraction, UpdateDesk

DATA = Path(__file__).resolve().parent.parent / "data"
PARTS = ("site", "change", "time", "amount", "clarification")


def judge(expected, found):
    """Which parts of one found update are right?"""
    if found is None:
        return dict.fromkeys(PARTS, False)
    record, asked = found
    p = record.proposal
    return {"site": record.site_id == expected["site"],
            "change": p.change_type == expected["change"],
            "time": (p.start_time, p.end_time) == (expected["start"], expected["end"]),
            "amount": (p.amount, p.amount_unit) == (expected.get("amount"), expected.get("amount_unit")),
            "clarification": asked == expected["ask"]}


def score_message(case, extraction, rows, assumptions):
    """Pair found updates with expected ones the best way, then count."""
    desk = UpdateDesk(rows, assumptions, lambda *_: (extraction, "test"), case.get("now", "12:00"))
    found = [(r, bool(desk.questions(r))) for r in desk.submit(case["message"])]
    asks = [[q.text for q in desk.questions(r)] for r, _ in found]
    expected = case["expected"]
    slots = found + [None] * len(expected)
    order = max(permutations(range(len(slots)), len(expected)) if len(slots) <= 9 else [range(len(expected))],
                key=lambda o: sum(sum(judge(e, slots[i]).values()) + 0.1 * (slots[i] is not None)
                                  for e, i in zip(expected, o)))
    rows_out = [(e, slots[i], judge(e, slots[i])) for e, i in zip(expected, order)]
    return {"pairs": [r for r in rows_out if not r[0].get("optional")],
            "extra": sum(i not in order for i in range(len(found))),
            "found": [desk.describe(r) for r, _ in found], "asks": asks}


def evaluate(cases, reader, rows, assumptions):
    def one(case):
        try:
            return reader(case["message"], case.get("now", "12:00"), rows), None
        except AIUnavailable as error:
            return Extraction(updates=[]), str(error)
    with ThreadPoolExecutor(4) as pool:
        replies = list(pool.map(one, cases))
    results = [dict(score_message(c, e, rows, assumptions), id=c["id"], error=error)
               for c, (e, error) in zip(cases, replies)]
    pairs = [p for r in results for p in r["pairs"]]
    totals = {part: (sum(j[part] for _, _, j in pairs), len(pairs)) for part in PARTS}
    need = [(e, f) for e, f, _ in pairs if e["ask"]]
    clear = [(e, f) for e, f, _ in pairs if not e["ask"]]
    totals["asked when it should"] = (sum(bool(f and f[1]) for _, f in need), len(need))
    totals["asked when it should not"] = (sum(bool(f and f[1]) for _, f in clear), len(clear))
    totals["fully correct updates"] = (sum(all(j.values()) for _, _, j in pairs), len(pairs))
    totals["extra updates"] = (sum(r["extra"] for r in results), None)
    totals["failed calls"] = (sum(r["error"] is not None for r in results), len(cases))
    return results, totals


def main(path):
    cases = json.loads(Path(path).read_text())["messages"]
    rows = json.loads((DATA / "processed/sites.json").read_text())
    assumptions = json.loads((DATA / "assumptions.json").read_text())
    usage = []
    ai, ai_totals = evaluate(cases, lambda *a: ask_ai(*a, usage=usage), rows, assumptions)
    kw, kw_totals = evaluate(cases, lambda *a: extract_keywords(*a)[0], rows, assumptions)
    print(f"{len(cases)} messages, {ai_totals['site'][1]} expected updates. AI model: {MODEL}\n")
    print(f"{'':<28}{'AI':>10}{'Keyword parser':>18}")
    for name in ai_totals:
        cell = [f"{n}/{d}" if d is not None else str(n) for n, d in (ai_totals[name], kw_totals[name])]
        print(f"{name:<28}{cell[0]:>10}{cell[1]:>18}")
    print("\nMistakes:")
    for label, results in (("AI", ai), ("Keyword", kw)):
        for case, r in zip(cases, results):
            wrong = [part for _, _, j in r["pairs"] for part in PARTS if not j[part]]
            if wrong or r["extra"] or r["error"]:
                print(f"  {label} {r['id']} wrong: {', '.join(wrong) or 'none'}; extra: {r['extra']}"
                      f"{'; ' + r['error'] if r['error'] else ''}\n     message: {case['message']}"
                      f"\n     read as: {r['found']}\n     asked: {r['asks']}")
    print(f"\nAI cost reported by the service: ${sum(u.get('cost') or 0 for u in usage):.5f} for "
          f"{len(usage)} calls, {sum(u.get('total_tokens') or 0 for u in usage):,} tokens")


if __name__ == "__main__":
    main(sys.argv[1])
