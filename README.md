<p align="center"><a href="https://oasis-philadelphia.up.railway.app"><img src="docs/banner.png" alt="Oasis. A cooling center closes. Get a new plan. AI reads the message, code checks the details, the planner approves, an optimizer re-plans. Simulated scenario. Not for real emergency use." width="100%"></a></p>

<p align="center">
  <a href="https://oasis-philadelphia.up.railway.app"><img src="https://img.shields.io/badge/live_demo-try_Oasis-C3D8EA?style=for-the-badge&labelColor=0C1B48" alt="Live demo"></a>
  <a href="#oasis"><img src="https://img.shields.io/badge/ForgeHacks_2026-AI_for_Social_Good-ECE6DC?style=for-the-badge&labelColor=0C1B48" alt="ForgeHacks December 2026, AI for Social Good track"></a>
  <a href="#run-it-on-your-computer"><img src="https://img.shields.io/badge/tests-134_passing-ECE6DC?style=for-the-badge&labelColor=0C1B48" alt="134 tests passing"></a>
</p>

# Oasis

**Simulated scenario. Not for real emergency use.**

**Oasis turns messy field updates into checked changes, then finds the least disruptive way to keep vulnerable
Philadelphia neighborhoods covered during a heat emergency.** It is a student project, designed for an emergency
planner, not for residents looking for a cooling site.

- **Live demo:** https://oasis-philadelphia.up.railway.app
- **To try it:** choose "Try a sample message", answer the one question, approve the updates, then get a new plan.
  Refreshing the page starts over.

## What you get

| The plan: what to do, in order | The map: numbers match the steps |
|---|---|
| [![The Oasis results screen for the simulated sample: "Switch to the Oasis plan" above three numbered steps, two sites to open and one to keep closed](docs/results.jpg)](docs/results.jpg) | [![The Oasis first screen after the same re-plan: a map of Philadelphia where the numbers 1, 2 and 3 match the steps](docs/dashboard.jpg)](docs/dashboard.jpg) |
| **The checks: a question when something is unclear** | **The reason: shown even when it is a tie** |
| [![Two update cards read by AI. Stenton Park is ready to approve. Haddington needs an answer about when the change starts and ends](docs/checks.jpg)](docs/checks.jpg) | [![Bars of simulated need unserved: 61.0% before updates, 65.2% for the current plan after updates and 63.6% for Oasis, with a note that Oasis tied greedy repair](docs/why.jpg)](docs/why.jpg) |

## The problem

During a heat emergency, cities open cooling sites. Then things change: an air conditioner breaks, staff do not
arrive, a site closes early. That news often comes as informal messages. A planner has to work out what each message
means, whether it is clear enough to act on, and which few changes would best protect the people most at risk.

## The idea in one paragraph

A language model is good at reading an informal message, but it can misread one, and it should not decide which cooling
sites run. So Oasis splits the work. The AI only proposes updates, each with an exact quote. Ordinary code checks them.
The planner approves them. An optimizer then picks the sites, changing at most 3. The page shows the result next to two
simpler options, including when Oasis only ties or loses.

## How it works

1. **Read.** The planner pastes a message. An AI model turns it into proposed updates, each with an exact quote.
2. **Check.** Ordinary code, not the AI, checks the quote, site, time, amount and conflicts with earlier updates. If
   something is unclear, it asks a specific question. An update that repeats the same facts is not listed twice.
3. **Approve.** Nothing changes the plan until the planner clicks Approve. Every step is kept in an event history.
4. **Re-plan.** An optimizer picks which sites to run, changing at most 3. Sites forced closed do not count toward the 3.
5. **Decide.** The page says to switch or to stay with the current plan, then lists the steps with addresses and hours.
   It also shows how Oasis compares with keeping the current plan and with greedy repair, including ties and losses.

If the AI service is down, a simpler keyword parser reads the message and the page says so.

```mermaid
flowchart TD
    M[Field message] --> R{AI available?}
    R -->|yes| AI[AI reader]
    R -->|no| K[Keyword parser, labeled]
    AI --> C[Checks in code]
    K --> C
    C -->|unclear| Q[Question to planner]
    Q --> C
    C -->|clear| A{Planner approves?}
    A -->|no| X[Rejected, plan unchanged]
    A -->|yes| F[Approved facts]
    D[(Tracts, population, sites, assumptions)] --> P
    F --> P[Re-plan: keep old, greedy repair, Oasis optimizer]
    P --> V[Map, changes and comparison table]
```

The server is Python with FastAPI. The optimizer is OR-Tools with the SCIP solver. The page is plain JavaScript with
Leaflet. Each visitor has a separate plan, held in memory. The AI key stays on the server.

### What the optimizer does

It minimizes the share of vulnerability-weighted need left unserved, giving equal weight to the average and the worst
of three scenarios: expected conditions, three chosen sites failing, and a demand spike in the most vulnerable quarter
of tracts. It respects capacity, staff, opening hours, a site limit and the 1-mile limit. Among equally good plans, it
picks the one with the fewest changes.

## Results

All results are simulated.

| Question | Short answer |
|---|---|
| Does re-planning help? | Yes, in these simulations. In the main benchmark, need unserved falls from 65.4% to 62.7%. |
| Does Oasis beat a good simple rule? | **No. It tied greedy repair** in the main benchmark, and often did slightly worse at 0.4% demand. |
| Does the AI read messages better than keywords? | On a small synthetic test, yes: 16/17 updates fully correct against 12/17. This is the score of the frozen test version, not the current one. |

### Planning

Two different simulated scenarios appear in this project, so their numbers differ.

**Main benchmark.** This is the planned comparison. At the main demand rate (0.2% of residents seeking cooling per time
block), two libraries close at noon and a third site drops to half capacity. Oasis lowers vulnerability-weighted need
unserved from 65.4% to 62.7%.

| Noon to 9 PM | Vulnerability-weighted need unserved | All need unserved | Most vulnerable quarter served | Sites changed |
|---|---|---|---|---|
| Keep old plan | 65.4% | 68.0% | 64.7% | 0 |
| Greedy repair | 62.7% | 65.2% | 65.7% | 2 |
| Oasis | 62.7% | 65.2% | 65.7% | 2 |

- **Oasis tied greedy repair in the main benchmark.** Both chose the same sites. They also tied on all 30 fixed-seed
  disruptions that were not used in planning. Both beat keeping the old plan in all 30.
- At 0.1% demand the pattern was the same.
- **At 0.4% demand, Oasis often did slightly worse than greedy repair** on those 30 disruptions. It lost 11 of 30 on
  vulnerability-weighted need, by at most 0.9 percentage points, and 27 of 30 on serving the most vulnerable quarter,
  by at most 2.7 points.

**Live sample.** This is the "Try a sample message" button in the app, with all four updates approved and Haddington's
half capacity set to end at 7 PM. Oasis lowers vulnerability-weighted need unserved from 65.2% to 63.6%, and greedy
repair ties it again. It is a demonstration, not a second benchmark, and other answers give other numbers.

The optimizer gives a proven best answer for its own planning goal. These results do not show that it beats a good
simple rule. Full output: [data/results/comparison.txt](data/results/comparison.txt). Solve times in
this file were recorded before greedy repair was made faster. It is now the quicker of the two.

### Reading messages

On 15 held-out synthetic messages containing 17 updates, **the AI got 16/17 fully correct and the keyword parser 12/17**.
The AI's one miss was an unnecessary question, not a wrong reading. It read the site, change and times correctly, but
the checking code then asked whether the site was open or closed until 5 PM, which the message had already made clear.

The AI reader and a keyword parser read the same messages and go through the same code checks.

- **All messages are synthetic.** Claude Code wrote the 10 development messages. The held-out set has
  15 messages instead of the planned 20. All 15 were drafted by Claude in a separate chat.
- The prompt, model, parser and scoring were frozen (Git tag `milestone4-frozen`) and the held-out
  messages were committed before either reader ran on them. Each ran once. The scores below are for that version.
- **A stricter evidence check was added after that test.** An update's site, times and amount must now appear in
  that update's own quote, not just somewhere in the message. The planner is also asked when a
  quote about being open was read as closed, or the reverse. Fractions such as 1/2 now count as amounts, not times.
  The prompt, model and parser did not change.
  Replaying the held-out messages through the keyword parser with the current checks gave identical results (12/17).
  The AI's full held-out replies were not saved, so the current checks have not been run on them and 16/17 is not a
  score for the current version. If one quote covers two sites, the planner still has to spot a mix-up.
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

## Data sources

| Data | Source | Covers | Retrieved |
|---|---|---|---|
| Heat vulnerability by census tract | [OpenDataPhilly](https://opendataphilly.org/datasets/heat-vulnerability-by-census-tract/), City of Philadelphia | Historical, 2017 to 2019 | December 2026 |
| Population by tract | U.S. Census Bureau, American Community Survey 5-year, table B01003 | 2015 to 2019 | December 25, 2026 |
| Cooling sites and hours | [City heat emergency page](https://www.phila.gov/hhe) | The July 1 to 5, 2026 emergency | December 25, 2026 |
| Site coordinates | U.S. Census Bureau geocoder | | December 2026 |
| Background map | [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors | | Live |

All 384 tracts matched. The city page lists 52 sites. Five temporary, mostly outdoor sites were left out, leaving 47
candidates. Two addresses that looked wrong were corrected from official sources, recorded in
[data/corrections.json](data/corrections.json). Details: [data/processed/data_report.txt](data/processed/data_report.txt).

## Assumptions

**All demand, capacity, staffing and disruptions are simulated.** The city page gives no capacity or staffing. These
values were fixed before any comparison was run, and are in [data/assumptions.json](data/assumptions.json) with reasons.

| Assumption | Value |
|---|---|
| Residents seeking cooling per time block | 0.2% (0.1% and 0.4% also tested) |
| Vulnerability weight | 1 to 2, by score |
| Distance limit | 1 mile, straight line from the tract center |
| Places per block | Library 100, recreation center 80, older adult center 50, PHA community center 50, community partner 40, wellness center 40 |
| Staff per site | Library 4, recreation center 4, older adult center 3, PHA community center 3, community partner 2, wellness center 3 |
| Most sites open, total staff | 25 sites, 80 staff |
| Most site changes per re-plan | 3 |
| Balance of average and worst case | 0.5 |

Missing staff reduce a site's capacity in proportion. That is also an assumption.

## Limitations

- About 32% of residents live in census tracts whose center is more than a mile, in a straight line, from any candidate
  site (506,018 of 1,579,075 people, in 120 tracts). No choice among these sites can cover them in this model.
- Distances are straight-line estimates from tract centers, not walking routes. People near a tract's edge may be
  closer to or farther from a site than the model says.
- Nobody has measured how many residents would seek cooling, so the percentages of need served are not predictions.
- The vulnerability and population data are historical, and the site list is from one emergency in July 2026.
- The scenario is a weekday at noon. Hours are handled in blocks: a site closed for part of a block counts as closed
  for the whole block.
- The message test is small and synthetic. No emergency planner has tested the app.
- Sessions are kept in memory, so a server restart clears them.

## Run it on your computer

You need Python 3.12.

```bash
git clone https://github.com/aditya-v-joshi/oasis-cooling-response.git
cd oasis-cooling-response
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn --app-dir src app:app --port 8000
```

On Windows, use `.venv\Scripts\activate` instead of the `source` line. Then open http://localhost:8000.

The AI reader needs a [Hack Club AI](https://ai.hackclub.com) key in a file named `.env`, which Git ignores:

```
HACKCLUB_AI_KEY=your-key-here
```

Without a key, the app uses the keyword parser and says so.

Run the tests with `python -m pytest`. Repeat the comparison with `python src/run_comparison.py`.

## Repository map

<details>
<summary>What each file does</summary>

```text
src/app.py              The web server: pages, requests, limits and one plan per visitor
src/ai_client.py        Calls the AI service from the server
src/extract.py          Reads a message with AI, or with the keyword parser if the AI fails
src/keyword_parser.py   The backup reader: no AI, no network
src/site_match.py       Matches a written site name to the known sites
src/times.py            Reads clock times and time words
src/updates.py          Proposed updates, the checks, planner approval and re-planning
src/optimizer.py        Chooses which sites to run
src/compare.py          Keep old plan, greedy repair and Oasis under identical conditions
src/blocks.py           The four time blocks
src/build_data.py       Builds the data files and the data report
src/fetch_population.py Gets the Census population table
src/make_disruptions.py Writes the fixed test disruptions
src/run_comparison.py   Runs the main benchmark
src/evaluate.py         Scores the AI and the keyword parser
src/demo_update.py      One full example in the terminal
static/                 The page: HTML, CSS, JavaScript and fonts
data/                   Source data, assumptions, corrections and results
evaluation/             Test messages, expected answers and results
tests/                  134 tests. None of them call the AI
docs/                   Images used in this README
```

</details>

## Related work

[HeatSafeNet](https://github.com/Phoenix275/HeatSafeNet) is closely related work. It chooses where to put
cooling centers in the Houston and Phoenix areas, using weighted risk scores, travel times and an optimizer. Oasis looks
at a later step: changing a plan already in use when field updates arrive, with a limit on how much can change. Oasis is
not the first or only tool in this area, and it does not replace the City of Philadelphia's own system.

## Fonts

Titles use [Barlow Condensed](https://github.com/google/fonts/tree/main/ofl/barlowcondensed) and body text uses
[DM Sans](https://github.com/google/fonts/tree/main/ofl/dmsans), both under the SIL Open Font License. The licenses are
in [static/fonts/OFL.txt](static/fonts/OFL.txt) and [static/fonts/DMSans-OFL.txt](static/fonts/DMSans-OFL.txt).

## AI use

- **In the app:** `google/gemini-3.1-flash-lite`, through Hack Club AI, reads field messages. It does not choose sites
  or approve anything.

Built by Aditya Joshi. Claude Code helped me write the code. I chose the problem, directed each milestone, tested the app and made the final decisions. Claude and ChatGPT also helped with planning and review.
