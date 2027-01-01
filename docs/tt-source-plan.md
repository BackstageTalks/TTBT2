# TT source orchestration — offline proposal only

Owner plan 1 January 2027: prepare, no merge, enable, provider calls, dispatch or canonical write. This module is a read-only planner, not a production runner. Even with its dry-run flag on it cannot contact any provider. Flag defaults off. No cron, production configuration or existing workflow is changed.

## Allocation proposal for owner review

| REcodeX purpose | Fixed alias | Max physical calls/provider window |
| --- | --- | --- |
| Elite live contingency | RAPIDAPI_KEY | 50 |
| Czech Liga Pro + TT Cup (same CZ1369 category) live contingency | RAPIDAPI_KEY_B | 50 |
| Setka (UA1713) live contingency | RAPIDAPI_KEY_BT | 50 |
| History exclusive | RAPIDAPI_KEY_D, RAPIDAPI_KEY_HBTBT, RAPIDAPI_KEY_K, RAPIDAPI_KEY_L, RAPIDAPI_KEY_M, RAPIDAPI_KEY_TTTBT | 50 each |

Exactly three live and six historical aliases, no role borrowing or alternate alias on error. Matchstat TT: nine aliases, history/detail only, combined 50 per verified independent provider account/window—not 50 for each job. 150/300/450 calls are theoretical ceilings, not verified account capacity. Provider approval is owner-attested; actual binding, free hard-stop, independent principal, bandwidth and other billed limits must still be demonstrated for each alias. No UTC rollover refill; account reset evidence is required. Never infer separate quota from different secret values. Gateway shared cap, durable remote claim/readback and exact provider header proof are required at execution (#47/#48 guard contract). The pure capacity helper is only a conservative local account calculation; it is not itself a distributed lock, gateway guard, or executable quota proof.

## Live results queue

1. Read complete immutable issued-pick snapshot; discard already settled/excluded and future/too young picks. Include actual immutable event evidence; missing or ambiguous identity never becomes a final.
2. MOV primary only for eligible picks, 30 min between reads of a UTC day; group across all leagues, UTC midnight needs both possible result days. Use completed relevant day read receipts: no routine blind poll. One day read for a full set of open picks; 48/day nominal = 1,488/31d before midnight overlap, history and existing calls; 4,500 current code monthly local cap, provider free 5,000. No duplicate call merely because another pick joins the same day. Existing MOV normal settlement runs from hourly/daily/settle, not every 30 minutes now.
3. At 75 minutes after start, only unresolved after authenticated MOV attempts → API.SH day-list fallback. Read once/day per slot, not per pick. No fallback on auth/quota/transport/pending or disputed response; fail visibly. API.SH existing code also refreshes historical leagues during issuance; its live fallback must share actual monthly pre-reservations across all existing consumers before activation.
4. Only unresolved after both completed source attempts → exact unresolved REcodeX category/day, Czech Liga Pro + TT Cup combined. No repeat/failure-triggered alternate key. TTD/official results remain an independent control, no new control requests in this draft. Contradictions or ambiguity held. Existing official Elite settlement is unchanged. Current league ledger for Czech/Cup is leagues/ledger.json; Elite ledger and future Setka fixture identities need a separate exact native adapter before live execution. Current MOV lacks native kickoff and uses a unique name/time match; the new adapter must not imply source-native proof from this heuristic. Require per-league live source acceptance measurement (>=98% finished coverage, >=99.5% winner agreement, >=90% by 1 hour).
5. Existing active schedule settle.yml and hourly.yml share ttbt-fortuna-daily concurrency; settlement-watch.yml at UTC 23:47/02:47 dispatches only if ordinary clock didn't cover. New 30min orchestration must be integrated into these paths under one durable source/day/window claim rather than mixed with existing MOV, API.SH, TTD calls. Existing MOV usage file is local before request then persisted later, not durable pre-claim. Do not start a parallel live runner or use planned actions as dispatch instructions. No zero picks = no data request; overdue/unresolved alerts only, no automatic void from lack of evidence.

## Historical non-overlap

- REcodeX #47 owner decision deferred. Existing exact SHA intentionally unchanged. Nine-key pilot is separately gated; after all account proof and review, history role only six keys; pilot's live-assigned aliases must not create routine historical traffic. A new approved reviewed allocation-aware revision is needed before executing any #47 historical path. No new pilot/merge here.
- Matchstat #48 TT Cup 2022 missing days only; first coordinate one CZ1369 2022-10-07 AllSports check with Claude before choosing division. #27 detail first bounded 30 feasibility only after shared account/receipt guards. #48/#27 must reconcile common quota lane before mixed activation. #49 MOV history does not use REcodeX accounts; share MOV monthly capacity with live before enabling.
- Claude AllSports 2024/25 evening queue unchanged (do not duplicate); #47 proposed 2023 pilot dates only if absent from inventory; #48 Cup 2022 only. Historical planner must dynamically exclude already archived or actively claimed dates across provider branches. Exact day index and immutable canonical linkage not delivered here.

## Dry entry point

`TTBT_SOURCE_PLAN_ENABLED=on python ttbt_source_plan.py --snapshot private-normalized.json --now 2027-01-01T10:00:00+00:00`

Input normalized JSON {picks:[{id,league,start,score,excluded}],receipts:[{id,league,source,observed,status}]}. Receipts use source mov/apish/recodex/control and status final/unresolved/failed/pending/conflict. A verified adapter expands a complete day/category response into only its applicable event receipts. Never generate unresolved receipts for incomplete coverage. Output is aggregate action candidates, not dispatch; no identities or keys output (alias labels only). Disabled invocation doesn't read input. Real scheduler must first validate a complete immutable queue snapshot + source coverage, ensure global per-source/day slot claims (including new events), reject unresolved local/remote claims before any call, ensure shared gateway/window proof, and integrate source-specific identity normalization. All calls, canonical DB writes, activation and live cron changes are blocked pending this work and owner review.

Tests: `python -m unittest test_source_plan`. Synthetic policy fixtures only, no actual provider/runner/ledger integration or quotas verified.
