# Czech/Cup result supplement — default OFF, deployment HOLD

This is the single reviewable continuation of #50 plus exact #60 receipts. The
existing MoviOdds league result path and normal API.SH day collection retain their
schedule and paid-call limits. No extra API.SH call occurs in the supplement.
TT Elite remains solely in its official/TTD path; no additional MOV day or
REcodeX result call is made for Elite. The 3 live + 6 history split remains
reserved; this Czech/Cup adapter uses only the Czech live alias. No unused key is
borrowed. No source result has been fetched in preparing this patch.

When the existing default-OFF TTBT_SOURCE_RUNNER_ENABLED flag is approved,
ordinary MOV saves the exact completed v2 marker alongside its result/count.
Ordinary fresh API.SH league fetches save only fully decoded observations with an
exact present pending Czech/Cup native row after +75 minutes, before older cached
rows are merged. Both are private, content-addressed, append-only files tagged with
actual run and observation start/end. No file mtime, later timestamp, inferred
absence, invalid/finished row, or unverified historic claim can authorize the
fallback. Both proofs are bound to the exact issued target; if the next complete
MOV read still sees it open and a qualifying APISH observation followed the
original completed MOV read, REcodeX may request its one category/day. An
ambiguous identity, event/ordered player mismatch, missing receipt, failed
reservation, duplicate attempt, or simultaneous/consumed meeting is held.

A legal finished card from REcodeX is first written as an immutable private
candidate. Only its exact native event ID, ordered participant IDs, league, UTC
start, legal set scores, and unique current open issued row permit the separate
compare-and-set settlement, removing ambiguity before applying only score,
settled, result_start and source provenance fields. No old settled score or issued
field changes. The state commit is non-force and not rebased on a ledger conflict.
Changing an existing open pick's identity does not create a new paid retry.
A complete final receipt is content-checksummed and pins the whole issuance
record as well as native identity. If the later ledger write is interrupted, the
next ordinary supplement can replay the already persisted candidate with exact
original MOV/API.SH observations and the same latest-ledger CAS, even with no
new MOV marker. No transport is needed; changed/reissued/terminal/invalid or
competing receipts never settle. The original source observation time is kept
separate from the later recovery settlement time.
The later ordinary board projection reads the settled row. Report first-final
arrival <=60 minutes separately from eventual ledger settlement; +75 minute
fallback cannot improve the former.

**HOLD:** code review and exact owner activation still required. Offline tests do
not establish API account independence, gateway billing/entitlement, bandwidth
caps, or exclusive use of the Czech REcodeX live alias across repos/jobs. Before
any GET, the durable claim checks the latest local capacity and target state and
uses a non-rebased Git append; a concurrent loser stops without transport. The
existing shared budget/headers are not relaxed, but real enrollment and shared
gateway scope proof remain unresolved. No additional producer or competing
ledger/runner is introduced. If these conditions cannot be proved, do not enable.
Rollback: leave TTBT_SOURCE_RUNNER_ENABLED OFF. No cron, production variable,
provider call, or canonical data write performed during preparation.
