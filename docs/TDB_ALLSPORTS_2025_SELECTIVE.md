# AllSports 2025 selective source stage

This is a provider-free **noncanonical** staging job, separate from the existing Elite
API.SH stage and the 2026 AllSports native-ID map. No workflow triggers change, no
provider request, no odds, no mutation to the active historical archive, Elo, player
registry, selection, ledger or web. The new job is manual, default OFF.

The active three-league archive manifest contains only 2026 records. Source-native
IDs already proved for missing 2026 archive IDs do not authorize a 2025 crosswalk.
The source input scope is the existing CZ category daily files from March 22 through
December 31, 2025 and UA from March 23 through December 31, 2025. AllSports whole-day
facts are compared against the existing BetDone 2025 rows, and only the active 2026
archive's verified year scope is checked. There is no claim of net canonical adds,
or any external league-completeness denominator. Other source archives may overlap.

Every staged record has a distinct native event, two distinct legal native
participant IDs, exact UTC day, legal best-of-five sets and complete points. Duplicate
native IDs, simultaneous appearances, exact matching ambiguity, time/vector
conflicts and partial/initial-only name matches are held. One-to-one, full normalized
name + exact UTC + oriented complete vector matches are labelled identity
**candidates**, not canonical mappings. Separated source facts without a compatible
BetDone pair remain source-only candidates. No global name matching, no replacement of
existing scores, names or IDs. Source-only facts are not proof that the actual event
did not appear elsewhere.

Independent real dry sample (Czech, 2025-08-24, already-held archive, no provider
calls): 164 legal source finals, 131 label/time/score matches under permissive
matching; this stricter full name gate accepted 3 candidate links, 4 source-only
candidates, held 157. Do not equate previous aggregate 49,163 matched labelled rows
with proven full/native identity mappings. A full workflow dry run will produce
the actual stricter counts. 17/17 targeted offline tests, plus this actual one-day
code path, YAML and Bash syntax checks.

## Approval and execution

1. Review exact code SHA, then owner approves dry aggregate; enable only
   `TTBT_ALLSPORTS_2025_STAGE_ENABLED` and dispatch the manual workflow once on exact
   main SHA with owner phrase `OWNER_APPROVED_TDB_ALLSPORTS_2025_SOURCE_STAGE` and
   `perform=false`. It reads the verified private state, validates gzip data, active
   archive digest/scope and BetDone manifest, records deterministic SHA256 of every
   actual source input, produces aggregate-only output.
2. Review exact aggregate and `inputs_sha256`. Only owner-authorized matching digest,
   exact current code SHA and `perform=true` will materialize
   `research/tdb-allsports-2025-selective/v1/{matches.json.gz,manifest.json}` in
   private state.
3. CAS requires the remote state still equals fetched base; only exact two staged
   paths may be committed, never force-push/rebase. Remote both-path checksum readback.
   Identical replay adds zero (byte-identical artefact/report only); existing different
   stage aborts. Do not delete/replace an existing stage.
4. After verification return flag OFF. A separate canonical reconciliation and
   untouched holdout/shadow test with native player identity continuity and
   independently reviewed model inputs is needed before any production history
   extension. The source-stage output is not read by active model code.
