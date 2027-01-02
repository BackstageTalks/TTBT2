# Sportmicro Direct – isolated TT Elite proof (manual-only, default OFF)

Purpose: determine whether an independent provider can supply missing legal set-point vectors on one historical day. This is **not** a source deployment, quota migration, collection job, DB importer, or override of current sports providers. The offline evaluator still has no HTTP client or credentials. A separate guarded manual-only workflow now uses SMI only after an explicit reviewed-main SHA approval, fresh account evidence and a one-time durable private attempt reservation. No cron or production activation.

## Exact scope and source prerequisites

- Only TT Elite Series, Poland, UTC 2026-10-18 (Sportmicro league ID 11528 from the owner's previously observed catalog).
- Pinned private official enriched archive file hash `e8e924e698670de22b0e75677be236145e839e5a5defd65107ac8b249c8e4c6d` (SHA-256); Git blob `ad92c3950e361c8e0dde8ad8c6278672259f0d88`. It contains 51,886 official finals, including the target 301, of which 247 lack set-point vectors (54 anchors).
- Pinned `docs/tdb-gap-inventory-20270101.json` Git blob `cbf33f1b34bd8138e9fa0c1c91decbbe5336106e`. Read this exact version from Git, not a mutable regenerated queue.
- Sportmicro direct trial is distinct from RapidAPI accounts/keys. Their [trial guide](https://sportmicro.com/help/articles/free-trial) states 7 days, 300 requests/day, no card, no automatic charge/renewal, all sports. The [quota guide](https://sportmicro.com/help/articles/daily-limits) says Sports API stops at 429 at quota unless pay-as-you-go is enabled; 00:00 UTC reset; multiple keys share subscription quota. Verify actual account trial entitlement, remaining >=8, UTC reset not imminent, pay-as-you-go OFF, no monetary balance usage, and an exclusive one-time reservation (including attempted reads, including failures) **before any request**. Do not use the old RapidAPI subscription or any other key.
- [Account creation](https://sportmicro.com/auth/sign-up) requires owner approval and email confirmation. The owner subsequently registered a Direct Free trial and added SMI in TTBT2; observed dashboard showed trial through Jan 9, no payment method, no balance or spending, 300/day. The exact current remaining and PAYG OFF state still require a fresh dashboard confirmation before dispatch.
- [Match endpoint](https://docs.sportmicro.com/docs/table-tennis/matches) documents 50/response max, native IDs, official UTC start, score period counters, and one request per 10s; [filter guide](https://sportmicro.com/help/articles/find-leagues-teams-and-matches) documents league/date filters and offset pages. Target-day historical entitlement/coverage and exact source independence still need live proof.
- Provider help mentions saving replies, but permanent raw match retention and model training after a trial are unconfirmed. Verify written rights before production import/retention. This evaluator only emits counts. Do not store raw trial data in Git, display it, train on it, or import it. No provider payload, identities, or secrets in logs/reports.

## Guarded one-time authorized capture

Only after the prerequisites and separate exact approval, use a dedicated direct key stored in secrets. Send one fixed GET per offset 0, 50, 100, ..., up to 350:

`https://table-tennis.sportmicro.com/matches?league_id=eq.11528&start_time=gte.2026-10-18&start_time=lt.2026-10-19&offset=0&limit=50`

Wait >=10s between requests. Stop after first <50-row page, any 401/403/429, error, unexpected schema or date/league mismatch, UTC rollover, quota/entitlement drift, or attempt 8 (whichever comes first). No retries, redirects, fallback keys, further pages, or collection on any other date. Even eight full pages is incomplete. Never use an existing production quota. This is implemented by the new one-off `sportmicro-elite-live-pilot.yml` workflow, but remains undispatched and requires separate exact merge/review and owner dispatch approval.

No raw capture is written; the workflow keeps pages in process memory only. Temporary evaluation requires owner confirmation that trial allows this test. Schema is intentionally narrow: `{"provider":"sportmicro-direct","day":"2026-10-18","pages":[{"offset":0,"http_status":200,"rows":[...]},...]}`. No credentials or headers in this file. The offline validator independently rejects malformed/out-of-scope/incomplete pages.

## Comparison

`python sportmicro_elite_probe.py --archive /private/history-enriched.json.gz --inventory docs/tdb-gap-inventory-20270101.json --capture /private/authorized-capture.json`

Checks exact immutable archive and gap queue, provider league/date/native IDs, finished status including explicit Ended reason, and legal oriented Bo5 point vectors reconciling to declared final. Reciprocal exact UTC and normalized full names (no time fuzz, accent stripping, transliteration, initials, or similarity); reverse both IDs and all score vectors together. Numeric IDs from different namespaces are not the same identity. Gap candidates are separately marked anchored only when both provider/official player mappings are one-to-one and supported by at least one exact existing complete point-vector match. Conflicts, duplicate provider IDs, ambiguous same-time pairings, invalid points, missing identity, unmatched providers and held gaps are separately counted or rejected. No identity is persisted or presumed canonical.

This proof compares 247 known missing vectors; 99% for 2026 Elite requires 1,960 genuinely new legal vectors statewide across all gap dates, not a one-day percentage. A complete day alone does not justify adding a provider, purchase, or broader collection.

Tests: `python -m unittest -v test_sportmicro_elite_probe`. No live calls, deployment, source quotas, model or canonical DB changes.

## Operational dispatch (new manual-only workflow)

- Before dispatch, verify SMI is linked to this account's Free trial, actual quota remaining >=8, PAYG OFF, zero balance/no payment method, no concurrent SMI use anywhere (including TBT), and provider allows temporary read-only comparison. Fresh UI proof input is <=2 minutes old when reserving (leaving 3 minutes for CAS/readback), <=5 minutes old when starting capture; not an automated account proof adapter. Stale proof before claim stops without burning the one-time reservation. If proof cannot be obtained, do not dispatch.
- Exact approved main SHA, phrase `OWNER_APPROVED_SMI_FREE_ELITE_20261018_8`, `confirm_free=true`, `confirm_temporary=true` and fresh UTC balance inputs are required. GitHub first attempt main only. The runner checks pinned private archive and pinned inventory before reserving and again before requesting.
- All eight attempts are permanently reserved before network I/O in the exact private path `research/sportmicro-elite/v1/reservations/2026-10-18.json`, using verified private repo CAS and exact remote readback. This is reservation metadata only, not canonical TDB. A crash, rejected run or refusal never opens a rerun. No changes to secrets, forecast/settlement, website or model.
- SMI is exposed only to the final runner step, not the Git token step. Direct Bearer header, fixed host and fixed filter, redirects/proxies disabled, request interval >=10.1s, eight attempts or short page, bounded body, exact UTC and league, duplicate ID stop, no retry. No raw data or provider keys in Git, artifacts or log. Log output is restricted to deterministic aggregate counts and safe status/attempt numbers.
- Local offline 28/28 tests (18 evaluator + 10 live gate/capture tests) passed. Live provider entitlement, parser compatibility and full-day yield are still not measured. CI, review and exact merge/dispatch approval are required before any provider request.
