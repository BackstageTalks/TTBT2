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

## Final public model

From the betting day of 29 December 2026 (06:00 Bratislava) V5 gives the probability of every new
public TOP pick and of the LOCKS picks below its odds floor. TOP needs the model at
least 60 % (owner trial, before 72 %), odds from 1.50 and the bookmaker without margin at least 50 %.
LOCKS stays at 72 %, also below 1.50. Every pick keeps its probability, so the picks from 72 % can be
scored apart from the same ledger. The trial is judged after 100 settled picks. Issued picks never change. If V5
is unavailable no new public pick is made; there is no silent return to V3. V3 keeps running in the
private comparison rules. Results of the two models are scored apart.
