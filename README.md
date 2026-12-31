# TTBT2

Code for table-tennis statistical analysis and for the existing BlinQ display integration.
No historical matches, player lists, forecasts, bookmaker quotes, reports, trained parameters,
screenshots, credentials, or data branch history are distributed in this repository.

## Offline verification

Requires Python 3.11+ and standard-library modules for inference and tests.

```sh
python3 -m unittest discover
python3 ttbt_cli.py --help
```

All test fixtures are constructed in code or in temporary directories, using invented data.
Training requires separate, authorised private data and optional numerical libraries; training
is not part of a public workflow. The production paths under `reports/` are intentionally
absent from a clean clone, and inference that needs them fails rather than substituting test weights.

## Production integration (disabled until reviewed cutover)

Configure only after code and data rights review and private-repository verification:

- `DATA_REPO`: exact owner/repository name of the approved private data repository.
- `DATA_MODEL_REF`: approved full commit SHA in that same private repository (pinned by the runtime loader) containing the original
  `reports/czech-top.json`, `reports/v2.json`, and `reports/elite-v3-01.json` through
  `reports/elite-v8-01.json`, plus `table/preview.html`. These are retrieved as private runtime inputs,
  never committed here. Settlement loads only the pinned template, not the model reports.
- `SPORT_DATA_TOKEN`: a fine-grained token restricted to the approved private data repositories
  and Contents read/write. It is injected only in the steps reading or writing those repositories.
- Preserve the existing `TTBT_DAILY` setting and existing provider secret aliases. No new provider
  entitlement is implied. Do not copy secret values into code, issues, logs or artifacts.
- `SPORT_SPLIT_ENABLED=on`: explicit activation gate. Keep it unset until the old production
  workflows and cron dispatchers have been stopped, old run queues are drained, and the receiving
  application accepts the new repository identity. The public workflow path `.github/workflows/display.yml`
  is unchanged. The state branch remains `ttbt-state` in the private repository.

The external clock alone dispatches hourly price collection. A settlement-only watch at 23:47
and 02:47 UTC checks main dispatch metadata. Active writers and successful hourly or settlement
runs started in the preceding hour suppress the fallback. Otherwise the watch requests
`settle.yml` on main. The watch has no checkout or private credentials. It cannot replace
monitoring of the external price clock. Settlement shares the daily/hourly writer group and
continues to trigger the existing display readback. GitHub keeps only one pending run in this group.
A queued settlement can therefore replace a pending hourly run. Disable settlement-watch.yml to revert
to the external clock alone. Schedule delivery can be delayed by GitHub.
The private monthly claim branch is authoritative; a reservation must be pushed before Pulse
collection. A daily refresh must succeed, save frozen forecasts and verify at least one current
priceable fixture before reserving or calling Pulse. A failed preflight leaves the full slot unclaimed
for the next ordinary external dispatch; there is no immediate catch-up or extra quota.
Daily and hourly new-issuance gates share the same private run-local official refresh proof.
Public TOP and its private comparisons only consider accepted new quotes from that run.
Both clock inputs accept an explicit `book=fortuna` in place of (not alongside) another
bookmaker. `auto` remains Niké in even hours and Tipsport in odd hours; changing the external
rotation is a separate operator decision. Fortuna uses the existing SK endpoint and one
reserved board (at most one same-book retry), with no extra page or bookmaker fallback. A
partial paginated response is not evidence of full coverage. Measure distinct, freshly
linked pre-start eligible fixtures per slot before choosing a different rotation.
LOCKS remain odds-independent but require an exact fixture from the current successful official
refresh. Settlement is independent of price collection and never freezes a new pick. Retain the old
provider budgets and concurrency groups. Run bulk research/coverage
manually, not concurrently with production state writers; separate research groups existed before
the migration. No public artifacts are uploaded. Private command output and exceptions are
discarded from the Actions console; exit status and UTC time are the operational diagnostics.

Before activation, test in a disposable private fixture state without provider calls. After approval,
compare authorised display and data read-back privately. Rollback: unset `SPORT_SPLIT_ENABLED`,
stop and drain new dispatches and runs, restore the receiving repository identity and old dispatchers,
then re-enable only the old production jobs using the same private state and claims. Do not rewrite
the state branch or reset API budget claims.

## Public TOP and LOCKS

The 29 December 2026 morning TOP trial used V5 from 60 %. The restoration in #13 uses V3
from 72 % for new TOP picks with a verified Slovak price from the current run. The price must
be at least 1.50 and the same bookmaker's probability after removing the margin at least 50 %.
The earliest eligible observation is 12:15:36 UTC on 29 December. The stored rule identifies
each batch, including V5 batches issued between that decision and deployment. Existing ranks,
prices and predictions stay in the public ledger.

LOCKS continues to use V5 from 72 %. Its extra lower-price picks require an original price
on the selected side of at least 1.40 and strictly below 1.50. A later average cannot change
eligibility. A pick outside that band must meet the regular LOCKS checks and daily limit.

The separate prospective V5 TOP comparison uses the same Slovak price conditions and the
remaining daily capacity at the switch. It reuses V5 predictions and stays private. A missing
or failed V5 prediction cannot substitute for V3. A failed private comparison leaves its score
unavailable and does not block public issuance. Review results after 100 settled picks.

## Pulse keys

Each bookmaker is read only with its own free key: Niké `PULSE_M`, Fortuna `PULSE_B`, Tipsport `PULSE_BT`.
`ttbt_budget.py` stops each key by itself at 500 requests a month, counting reservations and retries. There is
no fallback to another key: a missing, refused or used up key leaves that bookmaker without new prices.
`PULSE_PRO` stays with tennis and handball. Only the manual, separately approved Pulse research workflows still name it.
Requests of December before the split are counted against every key. To go back, revert the change.

An hourly read asks the official website only for tournament pages with a row older than 75 minutes. A match the
answered page no longer shows is left out: no price, no pick. Only a temporary refusal or outage (408, 429, 5xx,
network) lets rows up to two hours old stand in, and the run shows a warning. Any other error, a missing tournament
or a page that contradicts a stored result stops the run. New TOP picks need a new price from this run, where the
bookmaker confirms both players and the exact kickoff. New LOCKS need a row confirmed by the same run, because no
bookmaker checks them. The two hour limit of every price and issue check is unchanged.

## Czech Liga Pro and TT Cup

`hourly.yml` with `book=leagues` reads one Fortuna board (legacy rotation: Czech Liga Pro even, TT Cup odd), instead of the TT Elite
board of Fortuna. It uses the same key, reservation and monthly cap. Before the board it reads today's API.SH day list and up to ten
missing past days, one credit each; without it no pick is made. `ttbt_leagues.py` rates the players, adds picks to the private
`leagues/ledger.json` and settles them by both player IDs and the start. The limits and weights are private (`leagues/model.json`).
TT Elite, its models, TOP and LOCKS are not touched; on the page the new picks follow the TT Elite rows of the day.


The private model may add an ordered list of codes in `order` and overrides in `leagues`, keyed by code.
Each entry needs `mode` (off by default, shadow or on), `probability`, `price`, `games` and a five-element
`weights` array. The original pair alone retain their old top-level settings when no override exists.
Each requires valid weights or an explicit off entry. Missing configuration is logged as a failed
run even with no open picks. Settlement still processes outstanding picks.
Setka Cup (`setka`) has a built-in identity only. Other codes need unique `name`, `fortuna` and exact
`api` labels and verified best-of-five results. Verify reader support before public activation.
Active codes follow the configured order, then insertion order, indexed by Bratislava hour modulo count.
Each mode pools its daily allowance without league sublimits. Live rows also respect current Elite occupancy.
Later Elite additions keep display priority. Shadow rows stay marked for life and never enter TTBT.json.
Removing an entry stops new issuance. Pending picks retain their result mapping.
Private `leagues/runs.jsonl` records first rejection per event and settlement counts across leagues.
The first run of the next local date checks yesterday's scheduled codes for zero issuance.

For a model-only study, set `mode` to `shadow` and `model_only` to true in the private entry.
This combination never enters the board rotation, request accounting, refresh scope or priced ledger.
It requires another active league to supply a fresh shared day. The worker runs after the priced picks,
uses exact event and player IDs and saves a private calibration sample in `leagues/model-shadow.json`.
Existing records are settled from local files even after the study is disabled. Neither the sample nor
its health counts in `leagues/model-health.json` are web data. Qualified forecasts are not bets and
cannot measure ROI. The ordinary priced shadow consumes a board turn and needs a separate budget review.
A model-only entry cannot switch directly to public mode.

Each new private model-only forecast freezes the five Form features in player order and a
weights_version (SHA-256 of the compact JSON weights array). Settlement never recomputes these fields.

### League results between two boards

With the repository variable `TTBT_MOVIODDS` = `on` (off by default) MoviOdds (`MOV`) is the first source of league results.
`settle.yml` asks it, one request a UTC day of all leagues, only while a league pick is open 15 minutes or more after its
start. A result needs the league, both players (each short name one person in the answer), valid sets, last seen live 8 to
50 minutes after the start and exactly one such match. API.SH keeps filling the archive and decides only picks still open
three hours after the start, and those bound to one of its events. `leagues/moviodds.json` counts the requests before they
are sent, stop at 4,500 of 5,000 a month. No prices are read. Any other value of the variable restores API.SH alone.

### Ambiguous league players

A unique archive name still uses the original path. For Czech Liga Pro and TT Cup only, one
ambiguous name may be resolved for one fixture from the existing API.SH day list. Require a
unique opponent, two disjoint archive candidate sets, a unique not-started event with matching
names and native IDs in the exact competition at the exact UTC start, and no simultaneous
conflicting assignments. Never infer an ID from the opponent alone or add an alias to history.
An issued pick using that evidence also requires the same API event at settlement.
No additional provider calls are made. The private leagues/runs.jsonl identities array explains
each attempted resolution, including failures. Confirmed rows still pass all normal selection
filters. Counts are board appearances, not distinct matches. Event IDs, names and candidates
stay in private state and are never added to the display projection or printed in the workflow.
