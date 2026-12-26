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
  `reports/elite-v8-01.json`. These are retrieved as runtime inputs, never committed here.
- `SPORT_DATA_TOKEN`: a fine-grained token restricted to the approved private data repositories
  and Contents read/write. It is injected only in the steps reading or writing those repositories.
- Preserve the existing `TTBT_DAILY` setting and existing provider secret aliases. No new provider
  entitlement is implied. Do not copy secret values into code, issues, logs or artifacts.
- `SPORT_SPLIT_ENABLED=on`: explicit activation gate. Keep it unset until the old production
  workflows and cron dispatchers have been stopped, old run queues are drained, and the receiving
  application accepts the new repository identity. The public workflow path `.github/workflows/display.yml`
  is unchanged. The state branch remains `ttbt-state` in the private repository.

The externally owned clock dispatches `hourly.yml`; daily and settlement actions do not add their own
GitHub schedule. Monitor external dispatch success/age rather than adding a second competing clock.
The private monthly claim branch is authoritative; a reservation must be pushed before Pulse
collection. Retain the old provider budgets and concurrency groups. Run bulk research/coverage
manually, not concurrently with production state writers; separate research groups existed before
the migration. No public artifacts are uploaded. Private command output and exceptions are
discarded from the Actions console; exit status and UTC time are the operational diagnostics.

Before activation, test in a disposable private fixture state without provider calls. After approval,
compare authorised display and data read-back privately. Rollback: unset `SPORT_SPLIT_ENABLED`,
stop and drain new dispatches and runs, restore the receiving repository identity and old dispatchers,
then re-enable only the old production jobs using the same private state and claims. Do not rewrite
the state branch or reset API budget claims.
