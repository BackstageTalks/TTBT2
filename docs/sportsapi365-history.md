# SportsAPI365 private historical table-tennis archive

This is **not the existing coverage probe**, nor a forecast, price, settlement,
canonical TDB importer or production data source. It is manual-only and disabled
unless `TTBT_SPORTSAPI365_HISTORY_ENABLED=on`, with explicit dispatch permission
and hard-stop confirmation. The default dry-run sends no provider requests and
does not read or write private state. Default request mode permits at most one
request per distinct configured key per UTC day. Followups must be explicitly
enabled; never dispatch this research while any other task is spending the same
subscription's quota. The owner confirmed 50/day hard stop/no paid overage for
these subscriptions, but the collector cannot see consumption in other repos or
prove the provider reset time. An optional fresh dashboard balance for each
selected alias is an additional lower bound, not a way to increase a limit.

## Documented endpoint and scope

* [Competition Matches](https://sportsapi365.com/docs/rapid/table-tennis/results-match-lists/table-tennis-results-match-lists-unique-tournament-tournamentid-events)
  documents the RapidAPI tournament-specific route, inclusive UTC dates,
  `status=finished`, `limit=100`, response `events` (not `items`), nested
  `tournament.uniqueTournament`, and `hasMore`.
* [Find Competitions](https://sportsapi365.com/docs/rapid/table-tennis/tournaments-draws/table-tennis-tournaments-draws-tournaments):
  TT Elite Series, Poland, ID 57948020.
* [Live Match Discovery](https://sportsapi365.com/docs/rapid/table-tennis/live-scores-point-by-point-odds/table-tennis-live-scores-point-by-point-odds-extend-api-events-live):
  Czech Liga Pro, Czech Republic, ID 87328107 (documented capture).
* [Live Match Score](https://sportsapi365.com/docs/direct/table-tennis/live-scores-point-by-point-odds/table-tennis-live-scores-point-by-point-odds-extend-api-event-live-score-get-id):
  TT Cup, Czech Republic, ID 35549173 (17 Nov 2026 documented capture;
  the rotating example can change).
* Setka Cup is **not verified**. Do not equate Russian Liga Pro with Czech Liga
  Pro or Setka Cup; verify exact provider tournament name, national category and
  ID through a separately approved, quota-accounted catalog lookup before adding it.

Choose a fixed start/end UTC range of up to 366 entirely historical days.
Collection works one UTC day at a time from page 1 and uses the existing
immutable pages on restart. For recent gaps prioritize 2026 then 2025, and
only then older years, using separate explicit historical windows.

## Hard stop, recovery, provenance

The nine aliases are explicitly mapped in the workflow; no keys or raw
response bodies in logs or in the archive. Duplicate credential values fail
closed. Daily claims contain alias and a one-way credential identity **only
in the verified private data repository**, preventing same-day alias changes
from creating extra capacity. There is a per-key 50-attempt cap and 450
aggregate per dispatch; lower confirmed dashboard and response header
balances apply. An unsuccessful, interrupted or canceled request still leaves
its immutable reservation; a same-day incomplete reservation blocks all
further credentials, including another window. No automatic retry or
rotation on refusal, malformed body, transport failure or ambiguity. A valid
200 with remaining=0 can move to another explicitly configured key; missing
or invalid quota headers stop the run and prevent same-day continuation.
If the UTC date changes or the remaining time before midnight is too short,
stop without another provider request. A new UTC day can resume an unresolved
page, but never repeats a successfully archived page.

Each request reserves its specific page and quota before network I/O by a
non-forced push and exact remote readback of its immutable reservation in
`research/sportsapi365-history/v1/reservations/<UTC-run-day>/<league>/<UTC-match-day>/page-NNN.json`.
Each validated page is persisted separately at
`research/sportsapi365-history/v1/pages/<league>/<UTC-match-day>/page-NNN.json`.
A page is both its manifest and its normalized rows: request scope, receipt
and normalized-row digests, raw response SHA-256 (raw body not retained),
reported remaining quota, pagination, aggregate rejection counts and
quarantined IDs. No GitHub public artifact/upload. A conditional private
branch check, non-forced push, and exact readback fail closed if another
workflow changes the branch; no rebase, retry, or force push. The dedicated
workflow concurrency serializes collectors without occupying the ordinary
prediction group. A crash between reservation and response burns the claim.

Rows contain source-native match ID, league/tournament and UTC start, native
participant IDs, documented full names (or explicit source abbreviated names
flagged as such), provider update timestamp if actually supplied, completed
best-of-five set tally and legal point pairs, and `canonical_ready=false`.
No fabricated BetRadar ID, no odds, no model changes. Deduplication compares
native IDs plus time/participant/tournament/result signature across all
archived pages. Consumers must exclude the union of `quarantined_ids` across
all pages; a conflicting prior record is not a trusted canonical observation.
Pagination verifies exact length and hasMore against total and totalPages (when supplied); a premature terminal page or inconsistent count cannot be marked complete. Pagination stops on a changed total or any duplicate/conflicting/already quarantined native ID on **any** page, including a terminal first page; the affected day is
marked unproven, not silently counted complete. Pagination completion is not full data coverage: invalid cards, full-name availability and source-update availability have separate counts. A wrong-league/malformed
nonempty page cannot serve as empty-day evidence.

The 450 aggregate is an accounting ceiling, **not demonstrated throughput**.
This conservative first version makes two commits and up to six remote Git
operations per successful page (plus private-repo visibility checks). The
ordinary settlement writer may advance the state and cause a safe stop. Time
the first separately approved pilot before claiming daily capacity. If needed,
a follow-up can reserve bounded immutable page batches up front (charge every
reservation), then checkpoint validated pages in fewer writes, retaining the
same crash and refusal guards. Do not silently relax the daily hard stop.

No live validation, quota consumption, control-plane activation or canonical
import has occurred. Run offline tests and request independent review;
the first live one-request-per-key pilot requires separate owner approval.
