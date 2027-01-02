# TTD fixture pilot — opt-in, private and one-time per UTC day

Scope: **Czech Liga Pro, TT Cup and Setka Cup**. No production fixtures, prices,
predictions, results, model, settlement, TDB or public publication changes.

Baseline reviewed: TTBT2 main `923c4f61631f4a21b1403a188debe19acc6e9b1e`.
The four new implementation files (plus this note) do not modify any existing
workflow or production code. The provider client is reused from the reviewed
`ttbt_specialist_sources.py` (blob f59dd78669aaa85452434d00a447d4b313f8d655).

## Owner approval and run prerequisites

**Not activated by merge.** Workflow only accepts one manual dispatch on exact
repo main, first attempt, `SPORT_SPLIT_ENABLED=on`, correct private
`DATA_REPO=BackstageTalks/TTBT`, **separate**
`TTBT_TTD_FIXTURE_PILOT_ENABLED=on` (unset/off by default), and explicit
`confirm_free=true`. No schedules or retry jobs. Existing dedicated TTBT2
`TTD` live key must be validated by owner, free allowance/no overage confirmed,
no simultaneous outside use; required included remaining ≥16. Never reuse
another provider key. A merge, flag or run requires separate explicit approval.

The same existing `research/specialist-sources/TTD/<UTC day>/reservation.json`
path as the old specialist result collector is claimed atomically. Therefore
a TTD result collector and TTD fixture pilot cannot run on the same UTC day.
The reservation is private and immutable; before touching TTD, push the
exact reservation with the existing private repo guard and non-force CAS,
fetch/read back its exact commit. The provider step receives only TTD and the
claim identifiers; validates HEAD/FETCH_HEAD and the tracked reservation bytes
without credentials or network Git. No other state changes.

## Calls (maximum six attempts TOTAL)

1. `GET https://api.tt-lossbeater.com/v1/account/requests?limit=50`: counted
   as attempt one even if the provider accounts it differently. Existing client
   demands non-sandbox, complete reverse-chronological account history and
   conservative remaining quota (preserve ≥10 after full six attempts). If
   truncated, malformed, not free-confirmed or refused, stop; no fallback or
   retries.
2. Up to five `GET /v1/matches?day=YYYY-MM-DD&page=N&per_page=500` calls, two
   provider trading days spanning the exact next-24-hour UTC window. The
   documented combined all-leagues request omits league/status params.
   Require all-six-league metadata and complete exact page lengths/totals.
   Filter scope locally. If more than five pages are needed, reserve exhausted:
   stop and mark remaining day incomplete. No retry or silently truncated
   matrix. The changing feed cannot provide a perfectly atomic snapshot;
   detect duplicate IDs, changed total and wrong ordering and refuse partial
   coverage claims even if other pages were valid.
3. HTTP 401/403/429 (or any error), wrong day, invalid schema, sandbox,
   changing page total, duplicate or wrong ID, credential echo: stop immediately.

TTD provider trading day is 06:00 UTC, 07:00 CET / 08:00 CEST.
The local BlinQ day starts 06:00 Europe/Bratislava; these are not the same.
Reserve an exact UTC half-open 24-hour horizon, query intersecting provider
dates, retain only scope fixtures whose scheduled UTC lies inside that horizon.
The in-window matches that started before the actual page receipt are not
counted as active future. Each retained row carries page-observed UTC, update
UTC and its own scheduled UTC, IDs/status/late/duplicate flags. This detects
records ready for later crosswalk/replay, and does not fabricate earlier receipt
time. Single 24-hour lookahead does **not** prove every match was published ≥24
hours before start.

Docs:
- https://tabletennisdata.dev/docs/reference/matches
- https://tabletennisdata.dev/docs/reference/account-requests
- https://tabletennisdata.dev/docs/free-table-tennis-api
- https://tabletennisdata.dev/docs/identifiers
- https://tabletennisdata.dev/docs/player-keys
- https://tabletennisdata.dev/docs/changes
- https://tt-lossbeater.com/legal/terms-of-service

## Private archive, scope and output

Only three files in the exact claim path: reservation.json, manifest.json,
snapshot.json. Snapshot stores **source-native opaque TTD mk_/pk_ IDs (not
official IDs), league, documented scheduled/status/update/observed data and
late/duplicate flags**, no names, prices, provider-computed analysis, raw bodies
or credentials. Every row starts `official_identity_verified=false`.
Manifest stores counts, body hashes but not bodies, clock boundaries, completed
pages and stop state, attempted call count, exact snapshot SHA256. Both files
are independently validated before the exact new-file-only private CAS.
The existing claim remains if the finish push fails; there is no repeat,
force or rebase. The private state branch may advance by these research files
only after a separately approved run. Canonical and web files stay untouched.
The ordinary public workflow logs contain only step status/time through
`scripts/quiet.sh`; no public artifacts or counts with raw identities.

### Comparison still required

The pilot is **not** proof of schedule coverage or identity correctness. No
authorized official completeness baseline for the three leagues was available
for this local exercise. Compare private snapshots with complete independent
official cards in the same precise UTC window, with explicit individually
verified one-to-one player ID crosswalks, exact UTC and both identities
(unique direct/reversed pair); hold namesakes/ambiguous identity, late or
duplicate/changed-player IDs. Crosswalk establishment may require separately
authorized source/player records; never match names alone or invent IDs.
Repeated capture plus outcome reference is necessary for real lead-time,
reschedule and coverage percentages. Report every absent fixture and
difference; require each league independently before considering live use.
The previously delivered offline synthetic harness demonstrates the exact
matcher, ambiguous identity and reschedule checks; this capture patch never
runs that matcher or publishes a prediction. Coverage = NOT_MEASURED.

## Local verification / risk / rollback

Safe dry-plan: `python3 ttbt_ttd_fixture_pilot.py` (or `plan`). No network,
state or secrets. Actual workflow uses `reserve`, `collect`, `verify` and
the private CAS script; those are runtime-guarded. Local tests inject a fake
HTTP opener into the existing actual Client and use only LOCAL bare Git
remotes, exercising complete and partial archive CAS, immutable mutual
exclusion, exact 6-call cap, 401/403/429, credential echo, bad pagination and
scope, preserved private token separation, changed remote and tampering.
Existing specialist tests also retested. No real API/network/workflow calls,
no GitHub branch/push, no actual TDB/private archive writes. Expected actual
reliability and ≥24h availability remain unknown.

Risk: owner validation of dedicated free key, provider pagination consistency
and all-league coverage metadata may be unavailable, in which cases this
pilot intentionally stops. Possible incomplete result still consumes the
pre-reserved worst-case cap; no retries. Rollback: leave the separate gate
off or turn it off before any new run; revert the new files if needed.
Do not delete an existing durable reservation, archived evidence, or replay
a spent UTC-day claim to obtain more calls. No production code is changed.
