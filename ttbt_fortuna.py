"""Fortuna TT Elite board for one explicitly selected reserved slot. One request.

Winner prices join the frozen forecasts like those of Niké and Tipsport. Sets, points and
handicaps are archived for ttbt_offer_totals.py, which scores them privately.
"""
import os
from collections import Counter
from datetime import timedelta
from pathlib import Path
from ttbt_keys import board
from ttbt_ledger import load,normalize,parse_time,publish
from ttbt_elite_live import link
from ttbt_pulse_daily import timestamp,TZ
from ttbt_issue_guard import MARKER
from ttbt_rich import NAME, fresh_frozen_forecasts, quotes


def collect(elite,temp,env,opener=None,scope=None,locks_only=False):
    manifest,path,_ = board(temp,env,'fortuna',opener)
    print('Fortuna',manifest['status'],[a.get('http_status') for a in manifest['attempts']])
    if manifest['status']!='complete':
        return False
    now = timestamp()
    _,fixtures,audit = normalize([path],'elite',now)
    print(audit['counts'])
    if audit['inputs'] and audit['inputs'][0].get('has_more') is True:
        # One reserved board is still the cap; do not silently claim full coverage.
        (temp/'fortuna-partial-board').touch()
        print('::warning::Fortuna board is paginated; only the first page was read')
    # Fail before appending quotes when the board has a conflicting identity.
    if audit['counts']['quarantined_conflicting_ids']:
        return False
    # Native IDs can differ even when two rows link to the same official match.
    # Count all linked rows (including unpriced rows) before accepting any price.
    links = link(load(elite/'official.json'),fixtures,now)
    counts = Counter(ref['official_event'] for ref in links.values())
    ambiguous = {uid for uid,count in counts.items() if count>1}
    accepted = [f for f in fixtures if f[6] and f[7] and f[0] in links
                and links[f[0]]['official_event'] not in ambiguous
                and (scope is None or links[f[0]]['official_event'] in scope)]
    try:
        from ttbt_quote_gaps import trace
        trace(elite, 'Fortuna', load(path)['body']['events'], now, load(elite/'official.json'),
              fixtures, links, scope, {links[f[0]]['official_event'] for f in accepted})
    except Exception:
        try:
            if Path('capture').is_dir():
                Path('capture/quote-trace-failed').touch()
        except OSError:
            pass
    try:
        from ttbt_counts import observe
        observe('Fortuna', load(path)['body']['events'], now, load(elite/'official.json'),
                fixtures, links, scope, len(accepted), sum(bool(f[6] and f[7]) for f in fixtures), root=elite)
    except Exception:
        pass
    quotes(elite,timestamp(),fixtures=accepted,book='Fortuna SK',scope=scope)
    if ambiguous:
        print('::warning::Fortuna ambiguous official matches excluded',len(ambiguous))
        (temp/'fortuna-ambiguous-link').touch()
        # The legacy private archive rereads the unfiltered receipt and would
        # reintroduce the duplicate identity in its totals market mapping.
        # Keep the independent verified winner prices, but skip that archive.
        (temp/'fortuna-archive-degraded').touch()
        return True
    if locks_only:
        return True
    # other_issued=5 uses up the old five-a-day ledger: picks come only from ttbt_top5.py.
    try:
        # The private totals archive must not take a match the official page no longer has.
        publish(elite,[path],now,(),'elite',5,board_only=True,scope=scope)
    except (OSError,ValueError,TypeError,KeyError) as error:
        # The legacy private totals archive is independent of valid winner prices.
        # Report it as degraded without blocking the current-run issuance proof.
        (temp/'fortuna-archive-degraded').touch()
        print('::warning::Fortuna private market archive unavailable',type(error).__name__)
    return True


def daily_slot(root,temp,env,now):
    # The daily workflow has frozen forecasts and pushed the claim before this
    # script. Refuse an independent/unreserved provider call or stale proof.
    slot = env['SLOT']
    local = now.astimezone(TZ)
    expected = f'{local.date()}-{local.hour//6}'
    if env['BOOK']!='fortuna' or slot!=expected or (root/'claims'/slot).read_text().strip()!=env['GITHUB_RUN_ID']:
        raise ValueError('missing or expired Fortuna reservation')
    proof = load(temp/MARKER)
    began,refresh_started = map(parse_time,(proof['began'],proof['refresh_started']))
    if proof.get('book') not in (None,'fortuna') or not proof['prior'] or not refresh_started<=began<=now or now-began>timedelta(minutes=12):
        raise ValueError('missing or expired issuance proof')
    elite = root/'elite'
    forecasts,cards = load(elite/NAME/'forecasts.json'),load(elite/'official.json')
    fresh = fresh_frozen_forecasts(cards,forecasts,now,observed_since=refresh_started,book=proof.get('book'))
    if not fresh.intersection(proof['prior']):
        # A long reservation/preflight may leave no safely priceable fixture.
        # Preserve the claim, record zero actual spend and do not call Pulse.
        with (temp/'spent').open('x') as spent:
            spent.write('fortuna 0\n')
        return True
    return collect(elite,temp,env,scope=fresh & set(proof['prior']))


if __name__=='__main__':
    raise SystemExit(0 if daily_slot(Path('state'),Path('capture'),os.environ,timestamp()) else 1)
