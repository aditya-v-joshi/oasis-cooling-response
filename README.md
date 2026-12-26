# Oasis

Oasis turns messy field updates into verified changes, then finds the least disruptive way to keep
vulnerable Philadelphia neighborhoods covered during a heat emergency. It is a student project for an
emergency planner to look at, **not for real emergency use**. Demand, capacity, staffing and disruptions
are all simulated.

This project was built with Claude Code, an AI coding tool.

## Run it on your computer

With Python 3.12, from the project folder:

```bash
python -m pip install -r requirements.txt
python -m uvicorn --app-dir src app:app --port 8000
```

Then open http://localhost:8000. Without a `HACKCLUB_AI_KEY` in `.env`, the app uses the keyword parser and says so.

## AI update evaluation

The AI reader and a keyword parser read the same messages and go through the same code checks.

- **All messages are synthetic.** Claude Code wrote the 10 development messages. The held-out set has
  15 messages instead of the planned 20. All 15 were drafted by Claude in a separate chat.
- The prompt, model, parser and scoring were frozen (Git tag `milestone4-frozen`) and the held-out
  messages were committed before either reader ran on them. Each ran once. Nothing was changed afterward.
- A start time equal to the current time is treated as blank ("from now"), so the held-out test uses
  09:00 as the current time.

Held-out results: 15 messages, 17 expected updates, model `google/gemini-3.1-flash-lite`.

| | AI | Keyword parser |
|---|---|---|
| Site | 17/17 | 16/17 |
| Change | 17/17 | 14/17 |
| Time | 17/17 | 17/17 |
| Amount | 17/17 | 17/17 |
| Asked when it should | 5/5 | 4/5 |
| Asked when it should not (lower is better) | 1/12 | 3/12 |
| Fully correct updates | 16/17 | 12/17 |
| Extra updates (lower is better) | 0 | 3 |

Every mistake is listed in [evaluation/held_out_results.txt](evaluation/held_out_results.txt). This is a
small synthetic test, so it does not show how either reader would do on real field messages.
