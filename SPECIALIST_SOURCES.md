# Specialist TT source archive (disabled by default)

This adds a manual, bounded, result-only research adapter for TTD, DSA and TTA. It
does not change TT daily/hourly jobs, production feeds, model, settlement, TDB
canonical results, odds or membership.

## Requirements

- Existing dedicated TT secrets: `TTD`, `DSA`, `TTA`; the workflow passes only the
  selected secret into a dedicated step. A secret from another repository is
  never read or substituted. Secret aliases existed in the earlier private TT
  survey; the current receiving repository must have its own authorized aliases.
- Existing private-state credentials and exact private `DATA_REPO=BackstageTalks/TTBT`.
- Keep `TTBT_SPECIALIST_RESEARCH_ENABLED` disabled/unset until owner review.
  Existing `SPORT_SPLIT_ENABLED=on` is also required, but is not changed here.
- Manual `workflow_dispatch` from main, one provider and one run per UTC day,
  after 12 UTC. Only yesterday can be requested (TTD trading day 06:00 UTC,
  DSA/TTA venue day). Confirm the correct dedicated key, current included
  free allowance, no competing external use/collector, and no paid overage.
  Supply dashboard's observed remaining calls and a hard run limit. No quota
  credit or repeated attempt is implied by early failure.
- Before any provider request, reserve the entire worst-case run cap via a
  non-force push to the private state branch and verify its exact readback.
  The immutable daily claim cannot be overwritten by another dispatch.
  Do not dispatch the earlier private research collectors on the same UTC day.

## Documented read-only endpoints

| Alias | Endpoint | Free-plan limits used here | Data retained |
|---|---|---|---|
| TTD | `account/requests`, `matches` (league scoped) | max 38 calls including account preflight; 100/day, preserve >=10; truncated history fails | final score, identity, scheduled UTC; set points only if actually and validly supplied |
| DSA | `table-tennis/results` | max 25; 50/day, 10/min, verify quota headers on each answer; no separate documented account preflight | valid final scores and full legal set point totals when available |
| TTA | `usage`, `matches` (league scoped) | max 25 including usage; 50/day; verify quota headers | final score and identity; game scores normally null on free key |

TTD: https://tabletennisdata.dev/docs/reference/account-requests and
https://tabletennisdata.dev/docs/reference/matches.
DSA: https://datasportapi.com/documentation/table-tennis/results and
https://datasportapi.com/documentation/plans-and-limits.
TTA: https://tabletennisapi.com/documentation/endpoints/matches,
https://tabletennisapi.com/documentation/endpoints/usage and
https://tabletennisapi.com/documentation/pagination.

The local HTTP client uses the fixed HTTPS host and endpoint, authenticates
only in headers, never follows redirects, never retries, never sends secrets
to the private-state credential steps, and stops on malformed/oversize
responses, quota limits, transport errors or inconsistent pagination.
DSA's first ordinary result page verifies its daily quota headers after
the operator-confirmed free headroom; no later request is made if headers
are missing or contradict the known free allowance.

## Private evidence and interpretation

Store only normalized in-scope source-native factual rows under
`research/specialist-sources/<alias>/<UTC day>/` on the existing private
state branch. The four leagues are Czech Liga Pro, Setka Cup, TT Cup and
TT Elite Series, men's singles. No raw out-of-scope data, provider-generated
analysis, account profile, quota history, credentials, or public artifact.
Each page has its SHA-256 response digest and received UTC, provider count,
accepted count, fixed rejection categories and normalized records. The
manifest records the SHA-256 of each retained page, attempted requests, and
completion or an explicit stop reason; private archive hashes, membership,
counts and duplicate identities are checked before write, and the exact
new private commit is fetched back after the non-force push.

TTA free generally omits set points. Missing or invalid set points are not
invented (invalid arrays are flagged, final score retained only if otherwise
valid). Dates, scheduled kickoff, identities, exact league names, oriented
official winner and legal final set scores are validated; actual start is
not inferred. Source IDs remain distinct. An archive marked complete means
the requested pagination completed, not that every source row was usable,
and not that missing matches constitute canonical data.

Before any canonical application, separately compare these staged rows
against TDB with exact provider IDs or uniquely matching full names, league,
scheduled UTC and orientation-correct finals. Quarantine contradictions;
never overwrite verified finals. An eventual import requires a separate
copy-only dry-run, checksum/replay-zero evidence, owner approval and
independent readback. Point sequences/odds and current fixtures are separate
future research; no provider claims are used as model inputs in this PR.
