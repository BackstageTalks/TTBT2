# REcodeX history: isolated research collector (HOLD until explicit approval)

Category 1369, exact UTC days, 1 Jan–21 Mar 2025 only. Read existing Czech Liga Pro and TT Cup BetDone files and exclude entire days represented by either league or by an existing AllSports/REcodeX day file. BetDone partial days remain outside this pilot. Strict native category ID 1369, native event ID and player IDs, exact UTC, legal best-of-five full point vectors, score counts, conflicting/repeated native IDs held. Successful response only creates source-separated private gzip with canonical_ready=false; no model, feed or TDB import.

Manual, off by default. A dispatch additionally requires explicit owner phrase OWNER_APPROVED_RECODEX_HISTORY and an exact owner-approved 40-character main SHA, equal to both github.sha and the checked-out commit. The phrase is a confirmation input, not a substitute for recorded owner approval. No provider request unless the owner independently approves entitlement and exact repository alias, private proof has been prepared under separate approval, and TTBT_RECODEX_HISTORY_ENABLED=on. The browser's default application evidence alone does not bind any repository alias. Existing approved RapidAPI aliases do not automatically inherit REcodeX entitlement. One explicitly selected alias per run; no rotation, fallback, retry or paid plan.

Private proof research/recodex-history/v1/entitlement.json (do not create this in a public repo or include real proof in logs), required fields:
- provider string tabletennisapi.p.rapidapi.com
- alias one of explicitly supported repository aliases
- principal stable independently verified application ID (unique provider account subject, not a local label)
- credential_sha256 SHA256 of exact bound credential, computed securely from authorised secret; never print or publish
- plan Basic, free_hard_limit_verified true, limit 50
- remaining integer 0..50, checked_at/expires_at UTC ISO instants based on actual request-specific provider headers or exact authenticated account data; no UTC-midnight assumption.
Initial/new-window proof must be fresh within 10 minutes, by verified account/binding, not a self-asserted workflow input. For prior provider window, fresh reset proof with checked_at at or after prior expiry required. Prior pending hold blocks until new verified provider window, does not refund unused reservation.

Reservation for the single selected alias and dates is written to private branch and independently ancestry-verified before any request. A concurrent private writer that rejects the push causes safe stop; no stale rebase. Each response must prove cap50, nonincreasing remaining, positive reset seconds consistent with verified expiry within120 seconds. On 401/403/429 or any ambiguity stop the batch, retain pending and record only aggregate status; do not retry failed dates or change alias. Incomplete batch successful observations stay private; unspent quota remains conservatively reserved. No logs contain raw payload, keys, IDs or proof.

Use same GitHub writer lock as AllSports historical collection to avoid concurrent access. Before dispatch, coordinate with Claude's AllSports schedule; AllSports existing planner does not yet exclude REcodeX archive dates, so its future requested ranges must explicitly omit already collected REcodeX days. These two API entitlements and ledgers remain separate. No AllSports collection or quota changes in this draft. Review and owner consent needed for merge/activation/private proof preparation/live pilot. Start with one date, not fifty.
