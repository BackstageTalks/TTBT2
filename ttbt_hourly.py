"""One explicitly selected bookmaker board per reserved hourly slot for frozen TT Elite forecasts."""
import os
import re
from pathlib import Path
import ttbt_tipsport
import ttbt_fortuna
from ttbt_keys import BOOKMAKERS, FOLDER, board
from ttbt_pulse_daily import timestamp,TZ
from ttbt_rich import NAME,quotes,load
from ttbt_issue_guard import prepare
from ttbt_settle_display import CURRENT,ready,upcoming
from ttbt_elite_live import load_quarantine
from ttbt_settle_checked import failure_code


def board_reason(manifest):
    """Fixed public classes; never format provider body, headers or exception text."""
    status = manifest['status']
    if status == 'stopped_http':
        last = (manifest['attempts'] or [{}])[-1].get('http_status')
        return {401:'HTTP_401',403:'HTTP_403',429:'HTTP_429'}.get(last, 'HTTP_OTHER')
    return {
        'stopped_transport_or_storage':'PULSE_IO',
        'stopped_invalid_response':'PULSE_RESPONSE',
        'stopped_day_boundary':'DAY_BOUNDARY',
        'stopped_rate_budget':'RATE_BUDGET',
    }.get(status, 'BOARD_UNAVAILABLE')


class ReadDiagnostic:
    """The reserve is not actual spend. Missing reports stay unknown on crashes."""
    def __init__(self):
        self.stage = 'RESERVATION'
        self.book = None
        self.attempts = 0
        self.reason = None

    def begin_board(self, book):
        self.stage = 'PULSE_BOARD' if book=='nike' else 'BOOK_COLLECTOR'
        self.attempts = None

    def spend(self, count):
        self.attempts = count if type(count) is int and 0<=count<=2 else None

    def recorded_spend(self, temp):
        try:
            row = (temp/'spent').read_text()
            match = re.fullmatch(re.escape(self.book)+r' ([012])\n', row)
            return int(match[1]) if match else None
        except (OSError,ValueError,TypeError):
            return None

    def marked_attempts(self, temp):
        # The capture writes a durable marker before dispatch. It proves an
        # attempt was reserved for dispatch, not that the provider received it.
        if self.book not in FOLDER:
            return 0
        try:
            count = sum(1 for root in (temp,temp/'again')
                        for _ in root.glob(FOLDER[self.book]+'*/attempt-1.json'))
            return count if count<=2 else None
        except OSError:
            return None

    def report(self, exc):
        try:
            reason = self.reason
            if reason is None:
                # The exact capture preflight messages map to constants only.
                # No exception text is ever copied to the public descriptor.
                if self.stage in ('PULSE_BOARD','BOOK_COLLECTOR') and isinstance(exc,ValueError):
                    if str(exc)=='exactly one Pulse key is required; no request sent':
                        reason = 'KEY_MISSING'
                    elif str(exc) in ('PULSE_M is misconfigured; no request sent',
                                      'PULSE_BT is misconfigured; no request sent',
                                      'PULSE_B is misconfigured; no request sent'):
                        reason = 'KEY_FORMAT'
                reason = reason or failure_code(exc)
            temp = Path('capture')
            attempts = self.attempts
            if attempts is None:
                attempts = self.recorded_spend(temp)
            marked = self.marked_attempts(temp)
            attempts = 'unknown' if attempts is None else str(attempts)
            marked = 'unknown' if marked is None else str(marked)
            os.write(3, f'tt_read_error stage={self.stage} reason={reason} attempts={attempts} attempt_markers={marked}\n'.encode('ascii'))
        except Exception:
            # Telemetry must not hide or change the original read error.
            pass


def read(diagnostic):
    now = timestamp().astimezone(TZ)
    slot,book = os.environ['SLOT'],os.environ['BOOK']
    if book not in BOOKMAKERS:
        raise ValueError('unknown bookmaker')
    diagnostic.book = book
    claim = Path('state/claims')/slot
    if not re.fullmatch(re.escape(str(now.date()))+r'-h\d{4}',slot) or claim.read_text().strip()!=os.environ['GITHUB_RUN_ID']:
        raise ValueError('missing or expired reservation')
    elite = Path('state/elite')
    # Schedule first: a stale one would waste the request.
    diagnostic.stage = 'TARGETS'
    winners = elite/NAME/'winners.json'
    targets = upcoming(load(elite/NAME/'forecasts.json'),load(elite/'official.json'),timestamp(),
                       winners=load(winners) if winners.exists() else ())
    blocked = load_quarantine(elite)
    targets = {uid:target for uid,target in targets.items() if target[0] not in blocked}
    print('Qualifying forecasts ahead',len(targets),'tournaments',len({t for t,_ in targets.values()}))
    if not targets:
        diagnostic.stage = 'ZERO_SPEND'
        with Path('capture/spent').open('x') as spent:
            spent.write(f'{book} 0\n')
        raise SystemExit(0)
    diagnostic.stage = 'OFFICIAL_REFRESH'
    targets,confirmed,refused = ready(elite,targets,timestamp)
    if refused:
        Path('capture/schedule-reused').write_text(failure_code(refused))
    diagnostic.stage = 'ISSUE_PROOF'
    checked = timestamp()
    fresh = prepare(elite,Path('capture'),checked,checked-CURRENT,scope=set(targets),locks=confirmed,book=book)
    if not set(targets) & fresh:
        diagnostic.stage = 'ZERO_SPEND'
        with Path('capture/spent').open('x') as spent:
            spent.write(f'{book} 0\n')
        raise SystemExit(0)
    diagnostic.begin_board(book)
    if book in ('tipsport','fortuna'):
        collector = ttbt_tipsport if book=='tipsport' else ttbt_fortuna
        if not collector.collect(elite,Path('capture'),os.environ,scope=fresh):
            diagnostic.reason = 'BOARD_UNAVAILABLE'
            raise ValueError('board unavailable')
        raise SystemExit(0)
    manifest,path,spent = board(Path('capture'),os.environ,'nike')
    diagnostic.spend(spent)
    print(manifest['status'],[a.get('http_status') for a in manifest['attempts']])
    if manifest['status']!='complete':
        diagnostic.reason = board_reason(manifest)
        raise ValueError('board unavailable')
    diagnostic.stage = 'QUOTE_PROJECTION'
    quotes(elite,timestamp(),receipt=load(path),scope=fresh)


def main():
    diagnostic = ReadDiagnostic()
    try:
        read(diagnostic)
    except Exception as exc:
        diagnostic.report(exc)
        raise


if __name__=='__main__':
    main()
