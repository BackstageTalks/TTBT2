# Private TT Matchstat service / return detail research

Local proposed patch against TTBT2 main
`923c4f61631f4a21b1403a188debe19acc6e9b1e`. No provider requests, pushes,
workflow dispatches, canonical TDB writes or model changes have happened.
Actual detail coverage: **NOT_MEASURED**.

## Scope and fail-closed entitlement

The new workflow is manual only, default OFF, and requires a distinct
`TTBT_SPORTSAPI365_DETAILS_ENABLED=on`, explicit dispatch confirmation,
`TTBT_SPORTSAPI365_DETAILS_OWNER_APPROVED_SHA` equal to the exact main commit,
first attempt on this repository's main, configured private data repo and
one explicit alias. Never map a TennisApi, Pulse or other API key into this
scope. No fallback or key rotation in the pilot.

**The live proof resolver intentionally returns provider_account_proof_unavailable.**
RapidAPI's official consumer guidance exposes usage in the Developer Dashboard
or response headers *after a request*. No documented authenticated quota-free
consumer account-proof endpoint was identified for this RapidAPI listing.
Do not guess or reverse engineer a dashboard endpoint, assume pricing-page
claims bind a specific credential, or use an initial paid-risk data request as
proof. A separate owner-approved verified provider-specific account proof
adapter is necessary before live use. Until then even the enabled flag, exact
approval and valid key cannot contact provider, load the private state or write
a reservation.

Sources:
- [RapidAPI keys and account-wide usage](https://docs.rapidapi.com/docs/keys-and-key-rotation):
  different app keys may share an account subscription. Never infer nine
  independent free subscriptions from nine key names.
- [RapidAPI subscription pricing and reset](https://docs.rapidapi.com/v2/docs/api-pricing):
  daily quota period starts at subscription time, not necessarily UTC midnight.
- [RapidAPI connecting / usage / bandwidth](https://docs.rapidapi.com/docs/connecting-to-an-api):
  authenticated dashboard or response headers; bandwidth quota can incur fees.
  The proof must cover no-paid-overage entitlement including bandwidth.
- [RapidAPI response headers](https://docs.rapidapi.com/docs/response-headers):
  daily limit/remaining/reset and monthly Rapid free-plan hard-limit headers.
- [SportsAPI365 Match Statistics](https://sportsapi365.com/docs/rapid/table-tennis/live-scores-point-by-point-odds/table-tennis-live-scores-point-by-point-odds-event-eventid-statistics):
  one request per event, documented response groups and quality flags.

The verified resolver must return fresh evidence from the provider binding
the exact authorized alias + underlying credential fingerprint + subscription
account (no key in output); true free hard request limit and no bandwidth
overage; account-wide actual usage on the UTC day including all existing
collector consumption; daily/monthly remaining, reset timestamps, immutable
proof receipts for any quota-consuming proof requests. The status/plan
must actually be verified, not a workflow-provided JSON or boolean. Current
tests use only synthetic authenticated-proof stand-ins, not real entitlement.

The cap is at most 30 attempts including proof calls. Proof calls must
already be included in authoritative daily usage; count them once.
Local ceilings are 50 per authorized alias and 450 aggregate across all aliases.
Both quota periods are honored independently. The selected credential remains
fixed for the whole run. Missing/duplicate/changed/nondecreasing/zero quota
or reset reach stops future attempts; HTTP 401/403/429 or any other error
stops immediately. No retries, redirects or raw bodies. A later real resolver
must know about other repositories/accounts sharing the same subscription.
An exact known free quota and hard no-overage proof remains a prerequisite.

## Shared private atomic accounting

The old historical archive's exact same-day reservations are validated by
its existing Inventory, including pending/crashed/unknown-quota blocks.
All three manual workflows share the existing `ttbt-sportsapi365-history`
concurrency group; the older historical and legacy coverage probe refuse
any reservation of this pilot on the same UTC day. The legacy probe now
checks the existing private state before its provider step, then retains
its original fresh report-saving checkout. None of these workflows is a
production forecast schedule. No old manual rerun pinned to a pre-guard
commit or external shared-subscription collection may run during a live
pilot; a verified provider account proof must include prior consumption.

New detail claims live only under
`research/sportsapi365-history/v1/detail-pilot/v1/reservations/<UTC-day>/`
on the existing verified private TTBT state. Reuse GitArchive's non-forced
CAS, private repo visibility guard, clean tree / current remote base, exact
remote content readback. The new writer permits only the detail subprefix.
Before each request: durable claim, exact readback, freshness check, UTC and
provider reset boundary. The claim reserves the attempt and remains if
canceled, killed, failed, or if result publication fails. No same-day rerun
(including another alias), and both older manual collectors remain blocked
for that day. A result receipt stores only aggregate validated/rejected
counts and remaining balances; no names, raw response body, prices, or
canonical-ready values. Ordinary settlement can advance the state and
stop this research safely.

## Candidate manifest and validation

The actual 397-candidate private manifest already exists separately in
the owner's private Library; not part of this patch. Only after separately
authorized private staging, store its exact bytes at
`research/sportsapi365-history/v1/detail-pilot/v1/candidate-manifest.json`,
verify approved SHA-256, canonical candidate digest and native/canonical
dedupe. No publicly committed real IDs. Provider-native event ID is the only
query parameter/path component; use exact fixed host and documented auth.

The offline candidate census has 397 distinct exact TDB joins from 469
historical source-native cards; 72 held. All matched on UTC, exact unique
normalized pair, orientation, final result and all existing point scores.
One fixed deterministic 3-day sample; default up to 29 detail calls plus
1 proof slot, or 30 only if no proof calls have been used. Real detail
coverage is not established by this crosswalk. The pure parser checks
ALL and every set, both sides' service/return numerator and denominator,
complementarity, exact score sums and provider integrity flags; incomplete
or inconsistent detail is not counted. Count only independent new
quantities relative to pinned history, not derived aggregates twice.

## Verification and rollback

Local tests use invented IDs and secrets, exact existing historical
contract, local bare Git CAS, synthetic provider proof and mocked HTTP.
No production workflow dispatch or live call. Proof missing and valid
flags still stop before any state read, durable claim or request.

Main verification command (targeted):
`python -B -m unittest -v test_sportsapi365_details_pilot test_sportsapi365_history`.
Default dry run:
`python -B sportsapi365_details_pilot.py --max-calls 30`.

Risk: a future incorrectly trusted proof adapter might make paid or
unaccounted requests; keep disabled until independent exact review and
owner approval. Same-day exclusion deliberately conservatively stops the
other two manual research collectors if a claim exists, even after a crash.
Rollback: leave the new flag OFF; no new workflow will spend or write.
If this proposed patch is later merged, revert code/workflow changes only
after confirming no same-day detail claims or requests remain to account
for; never delete private claims/results to reopen quota. No production
predictions, TDB, HDB or CDB changes.

## Preflight for selective details

Rebuild the approved private manifest with an explicit array named
`external_detail_provider_ids`. Include every prior manual detail request,
including the December browser probe. Do not copy IDs into public files.
An older manifest without this list fails validation. Recompute the file
digest and review the exact private inputs before use. Account for all
external calls separately in fresh quota evidence. The ID list prevents
repeat details and cannot prove remaining allowance. Previous days' claims
also exclude events even if the request outcome was lost.

For each eligible match, the four per-field counters record validated
home and away set values for service and return wins and totals.
They omit the redundant ALL period. These are counts against the
point-only baseline, not verified net additions against a richer database.
This pilot retains no training values. It cannot measure predictive lift.
Any later model study needs separate approval, prior-match-only features
and matched chronological holdouts with no same-match detail leakage.
