"""Invented players only; no provider data and no requests."""
import contextlib
import datetime as dt
import gzip
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import ttbt_leagues as L
from ttbt_display import project
from ttbt_table import build as _build  # the page builder must keep importing the new rows

UTC = dt.timezone.utc
NOW = dt.datetime(2030, 5, 10, 12, 0, tzinfo=UTC)
RULE = dict(probability=.65, price=1.5, games=5, weights=dict(czech=[1, 0, 0, 0, 0], ttcup=[1, 0, 0, 0, 0]))
WIN = (3, 0), [(11, 5), (11, 6), (11, 7)]


def games(strong='1', weak='2', n=8, day=NOW-dt.timedelta(days=3)):
    names = {strong: 'Testak A.', weak: 'Vzorny B.'}
    return [(day+dt.timedelta(hours=i), (strong, weak), (names[strong], names[weak]), *WIN) for i in range(n)]


def event(n=1, home='Testak A.', away='Vzorny B.', prices=(1.6, 2.2), start=NOW+dt.timedelta(minutes=40), **more):
    eid = f'ufo:mtch:1aa-0{n}'
    pick = lambda side, name, odd, i: dict(canonicalOutcome=side, rawName=name, odds=odd, isActive=True, suspended=False, selectionId=f'ufo:opt:1aa-0{n}-0{i}')
    return dict(dict(eventId=eid, league='Czech Liga Pro - muži', sport='table_tennis', live=False, home=home, away=away, startTime=start.isoformat(),
                     updatedAt=(NOW-dt.timedelta(minutes=1)).isoformat(),
                     markets=[dict(canonicalMarket='MATCH_RESULT', period='FULL_TIME', isActive=True, suspended=False, line=None, marketId=f'ufo:mkt:1aa-0{n}',
                                   selections=[pick('HOME', home, prices[0], 0), pick('AWAY', away, prices[1], 1)])]), **more)


def offer(rows, ledger=None, now=NOW, history=None):
    ledger = {} if ledger is None else ledger
    history = history or games()
    players = L.Players(history)
    L.issue(ledger, 'czech', rows, NOW, L.rate(history, players, NOW), players, RULE, clock=lambda: now)
    return ledger


class Offer(unittest.TestCase):
    def test_favourite_with_price_is_issued_from_either_side(self):
        for row, side in ((event(), 0), (event(home='Vzorny B.', away='Testak A.', prices=(2.2, 1.6)), 1)):
            pick, = offer([row]).values()
            self.assertEqual((pick['side'], pick['price'], pick['league'], pick['score']), (side, 1.6, 'Czech Liga Pro', None))
            self.assertGreaterEqual(pick['probability'], .65)

    def test_every_condition_is_needed(self):
        soon = NOW+dt.timedelta(minutes=2)
        for row in (event(prices=(1.45, 2.6)), event(prices=(2.2, 1.6)), event(prices=(1.9, 1.9)), event(prices=(3, 3.1)), event(start=soon), event(start=NOW-dt.timedelta(minutes=5)),
                    event(start=NOW+dt.timedelta(hours=25)), event(live=True), event(league='Setka Cup - muži'), event(home='Neznamy C.'), event(eventId='7'),
                    event(updatedAt=(NOW-dt.timedelta(hours=7)).isoformat()), event(markets=[])):
            self.assertEqual(offer([row]), {})
        self.assertEqual(offer([event(), event()]), {})       # one ID twice
        self.assertEqual(offer([event()], history=games(n=4)), {})

    def test_two_players_with_one_name_give_no_pick(self):
        other = [(g[0]+dt.timedelta(minutes=5), ('9', '2'), ('Testak A.', 'Vzorny B.'), *WIN) for g in games()]
        self.assertEqual(offer([event()], history=games()+other), {})
        self.assertFalse(L.same(L.tokens('Testak A.'), L.tokens('Testak B.')))
        self.assertTrue(L.same(L.tokens('Adam Testák'), L.tokens('Testak A.')))

    def test_an_issued_pick_never_changes(self):
        ledger = offer([event()])
        before = json.dumps(ledger)
        moved = event(2, prices=(1.7, 2.1), start=NOW+dt.timedelta(minutes=70))
        offer([event(prices=(1.8, 2)), moved], ledger)
        offer([event(prices=(1.8, 2), start=NOW+dt.timedelta(hours=2))], ledger)      # the same event moved
        self.assertEqual(json.dumps(ledger), before)
        self.assertEqual(len(offer([event(3, start=NOW+dt.timedelta(hours=5))], ledger)), 2)      # they meet again later

    def test_daily_limit(self):
        with patch.object(L, 'DAY_LIMIT', 1):
            ledger = offer([event()])
            self.assertEqual(len(offer([event(2, start=NOW+dt.timedelta(hours=3))], ledger)), 1)

    def test_a_result_counts_an_hour_after_the_start(self):
        fresh = games(n=5, day=NOW-dt.timedelta(minutes=59, hours=4))
        form = L.rate(fresh, L.Players(fresh), NOW)
        self.assertEqual(form.games['1'], 4)


class Settlement(unittest.TestCase):
    def setUp(self):
        self.ledger = offer([event()])
        self.pick, = self.ledger.values()
        self.start = L.parse_time(self.pick['start'])

    def settle(self, *found, hours=3):
        return L.settle(self.ledger, dict(czech=[(self.start+dt.timedelta(minutes=m), ids, ('x', 'y'), *WIN) for m, ids in found], ttcup=[]), self.start+dt.timedelta(hours=hours))

    def test_final_in_both_orders(self):
        self.assertEqual((self.settle((10, ('2', '1'))), self.pick['score']), (1, [0, 3]))
        self.assertEqual(self.settle((10, ('1', '2'))), 0)       # stored once

    def test_other_players_or_two_close_matches_stay_open(self):
        self.assertEqual(self.settle((0, ('1', '3'))), 0)
        self.assertEqual(self.settle((61, ('1', '2'))), 0)
        self.assertEqual(self.settle((-10, ('1', '2')), (10, ('1', '2'))), 0)
        self.assertIsNone(self.pick['score'])

    def test_one_result_settles_one_meeting(self):
        offer([event(2, start=self.start+dt.timedelta(minutes=70))], self.ledger)
        first, second = self.ledger.values()
        self.assertEqual((self.settle((20, ('1', '2'))), first['score'], second['score']), (1, [3, 0], None))
        self.assertEqual((self.settle((20, ('1', '2'))), second['score']), (0, None))
        self.assertEqual((self.settle((20, ('1', '2')), (75, ('2', '1'))), second['score']), (1, [0, 3]))

    def test_no_result_after_three_days_is_void(self):
        self.settle(hours=71)
        self.assertNotIn('excluded', self.pick)
        self.settle(hours=73)
        self.assertTrue(self.pick['excluded'])


class Lists(unittest.TestCase):
    def row(self, league='Czech Liga Pro Czech Republic', status='finished', sets=(3, 0), points=((11, 5), (11, 6), (11, 7))):
        return [1, NOW.isoformat(), 'Testak A.', 'Vzorny B.', league, status, list(sets), [list(p) for p in points], [1, 2]]

    def test_only_finished_men_of_the_two_leagues(self):
        out = L.from_list([self.row(), self.row('TT Cup'), self.row('Liga Pro Russia'), self.row('TT Cup Women'), self.row(status='inprogress'),
                           self.row(sets=(3, 1)), self.row(points=((11, 5), (11, 10), (11, 7)))])
        self.assertEqual({k: len(v) for k, v in out.items()}, dict(czech=1, ttcup=1))

    def read(self, now, used=0, answers=None, leagues=('Czech Liga Pro', 'TT Cup'), left=50):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state/'elite/apish/days').mkdir(parents=True)
            (state/'leagues').mkdir()
            usage = state/'elite/apish/state.json'
            usage.write_text(json.dumps(dict(used={now.strftime('%Y-%m'): used}, proof=dict(passed=True))))
            asked = []
            def one(day, key, opener, fresh=False):
                asked.append((day, fresh))
                if answers is not None:
                    raise answers
                return leagues, left
            with patch.object(L, 'day_list', one), patch.object(L, 'compact', lambda e: self.row(e)), patch.object(L, 'ARCHIVE_END', now.date()-dt.timedelta(days=4)):
                problem = L.refresh(state, 'secret', now, opener=object())
            return problem, asked, json.loads(usage.read_text())['used'][now.strftime('%Y-%m')], sorted(p.name for p in state.rglob('*.gz'))

    def test_missing_days_once_and_today_again(self):
        problem, asked, used, files = self.read(NOW)
        self.assertEqual((problem, asked, used), (None, [('2030-05-07', False), ('2030-05-08', False), ('2030-05-09', True), ('2030-05-10', True)], 4))
        self.assertEqual(files, ['2030-05-07.json.gz', '2030-05-08.json.gz', '2030-05-09.json.gz', 'open-2030-05-10.json.gz'])

    def test_yesterday_is_not_final_in_the_first_hours(self):
        _, asked, _, files = self.read(NOW.replace(hour=2))
        self.assertEqual([d for d, _ in asked], ['2030-05-07', '2030-05-08', '2030-05-09', '2030-05-10'])
        self.assertEqual(files, ['2030-05-07.json.gz', '2030-05-08.json.gz', 'open-2030-05-09.json.gz', 'open-2030-05-10.json.gz'])

    def test_a_day_without_one_league_is_final(self):
        problem, asked, _, files = self.read(NOW, leagues=('TT Cup',))
        self.assertEqual((problem, len(asked), files), (None, 4, ['2030-05-07.json.gz', '2030-05-08.json.gz', '2030-05-09.json.gz', 'open-2030-05-10.json.gz']))
        self.assertFalse(L.complete((3, 0), [(11, -5), (11, 6), (11, 7)]))

    def test_open_match_keeps_the_day_open_and_is_read_once_a_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state/'elite/apish/days').mkdir(parents=True)
            (state/'leagues').mkdir()
            (state/'elite/apish/state.json').write_text(json.dumps(dict(used={})))
            asked, rows = [], [self.row(), self.row('TT Cup'), self.row('TT Cup', status='notstarted', sets=(0, 0), points=())]
            def one(day, key, opener, fresh=False):
                asked.append(day)
                return rows, 500
            with patch.object(L, 'day_list', one), patch.object(L, 'compact', lambda e: e), patch.object(L, 'ARCHIVE_END', NOW.date()-dt.timedelta(days=2)):
                L.refresh(state, 'x', NOW, object())
                L.refresh(state, 'x', NOW+dt.timedelta(hours=1), object())
                self.assertEqual(asked, ['2030-05-09', '2030-05-10', '2030-05-10'])
                rows.pop()
                L.refresh(state, 'x', NOW+dt.timedelta(days=1), object())
                self.assertEqual(asked[3:], ['2030-05-09', '2030-05-10', '2030-05-11'])
            self.assertEqual(sorted(p.name for p in state.rglob('*.gz')), ['2030-05-09.json.gz', '2030-05-10.json.gz', 'open-2030-05-11.json.gz'])

    def test_provider_balance_is_kept_for_the_month(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state/'elite/apish/days').mkdir(parents=True)
            (state/'leagues').mkdir()
            usage = state/'elite/apish/state.json'
            usage.write_text(json.dumps(dict(used={}, left=20, left_month='2030-05')))
            with patch.object(L, 'day_list', side_effect=AssertionError('no request')), patch.object(L, 'ARCHIVE_END', NOW.date()-dt.timedelta(days=1)):
                self.assertEqual(L.refresh(state, 'x', NOW, object()), 'API.SH month limit')

    def test_provider_reserve_stops(self):
        self.assertEqual([self.read(NOW, left=20)[i] for i in (0, 2)], ['API.SH month limit', 1])

    def test_limit_and_error_stop_and_are_counted(self):
        self.assertEqual(self.read(NOW, used=L.MONTH)[:3], ('API.SH month limit', [], L.MONTH))
        problem, asked, used, files = self.read(NOW, answers=L.Stop('HTTP 401'))
        self.assertEqual((problem, len(asked), used, files), ('API.SH HTTP 401', 1, 1, []))


class Board(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        old = os.getcwd()
        self.addCleanup(os.chdir, old)
        os.chdir(tmp.name)
        os.mkdir('capture')
        self.env = dict(PULSE_B='secret', SLOT='2030-05-10-h1400')

    def answer(self, *replies):
        class Opener:
            urls = []
            def open(this, request, timeout):
                this.urls.append(request.full_url)
                reply = replies[len(this.urls)-1]
                if isinstance(reply, Exception):
                    raise reply
                out = io.BytesIO(json.dumps(reply).encode())
                out.headers, out.status = {}, 200
                return out
        return Opener()

    def test_one_request_and_one_repeat_after_an_outage(self):
        body = dict(total=1, events=[event()])
        opener = self.answer(HTTPError('u', 503, 'x', {}, None), body)
        rows, _ = L.board(self.env, 'czech', opener, lambda s: None, lambda: NOW)
        self.assertEqual((len(rows), len(opener.urls), Path('capture/spent').read_text()), (1, 2, 'fortuna 2\n'))
        self.assertIn('Czech%20Liga%20Pro', opener.urls[0])
        opener = self.answer(HTTPError('u', 401, 'x', {}, None))
        with self.assertRaises(HTTPError):
            L.board(self.env, 'ttcup', opener, lambda s: None, lambda: NOW)
        self.assertEqual(Path('capture/spent').read_text(), 'fortuna 1\n')

    def test_leagues_take_turns(self):
        self.assertEqual([L.turn(NOW+dt.timedelta(hours=i)) for i in range(3)], ['czech', 'ttcup', 'czech'])

    def test_no_price_request_without_fresh_results(self):
        state = Path('state')
        (state/'leagues').mkdir(parents=True)
        (state/'leagues/model.json').write_text(json.dumps(RULE))
        with patch.object(L, 'refresh', return_value='API.SH HTTP 500'), patch.object(L, 'history', return_value=dict(czech=[], ttcup=[])), \
                patch.object(L, 'board', side_effect=AssertionError('no request')), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(L.main(dict(self.env, ASH_L='x'), state), 1)
        self.assertEqual((Path('capture/spent').read_text(), (state/'leagues/ledger.json').read_text()), ('fortuna 0\n', '{}'))


class Page(unittest.TestCase):
    def test_rows_follow_the_elite_picks_without_private_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(L.rows(root), [])
            (root/'leagues').mkdir()
            (root/'leagues/ledger.json').write_text(json.dumps(offer([event()])))
            rows = L.rows(root)
        self.assertNotIn('ids', rows[0])
        elite = dict(start=NOW.isoformat(), players=['a', 'b'], rank=1, score=None, side=0, probability=.8, price=1.5, status='pending', quote=dict(observed='x', bookmaker='Niké SK'))
        items = project(dict(generated=NOW.isoformat(), leagues=rows, daily150={'5': {'items': [elite]}}), NOW.date())['items']
        self.assertEqual([(r['rank'], r.get('league')) for r in items], [(1, None), (2, 'Czech Liga Pro')])
        many = project(dict(generated=NOW.isoformat(), leagues=rows, daily150={'5': {'items': [dict(elite, rank=i) for i in range(1, 101)]}}), NOW.date())['items']
        self.assertEqual(len(many), 100)
        self.assertEqual(set(items[1]), {'league', 'start', 'players', 'side', 'probability', 'price', 'observed', 'book', 'score', 'rank', 'added'})



class Registry(unittest.TestCase):
    def config(self, mode):
        return dict(RULE, order=['setka', 'ttcup', 'czech'],
                    leagues={'setka': dict(RULE, weights=RULE['weights']['czech'], mode=mode)})

    def test_order_and_legacy(self):
        for model in (RULE, self.config('off'), dict(RULE, leagues={'setka': {}})):
            _, active, errors = L.registry(model, {})
            self.assertFalse(errors)
            self.assertEqual(list(active), model.get('order', ['czech', 'ttcup'])[-2:])
        self.assertIsNone(L.turn(NOW, L.registry({}, {})[1]))
        self.assertEqual([L.turn(NOW + i*L.HOUR, L.registry(RULE, {})[1]) for i in range(24)],
                         [L.turn(NOW + i*L.HOUR) for i in range(24)])
        self.assertEqual(list(L.registry(self.config('shadow'), {})[1]), ['setka', 'ttcup', 'czech'])

    def test_private_mode_survives_switch_and_settles(self):
        for mode in ('shadow', 'on'):
            catalog, active, _ = L.registry(self.config(mode), {})
            ledger, players, audit = {}, L.Players(games()), L.Counter()
            row = event(league=catalog['setka'][1])
            L.issue(ledger, 'setka', [row], NOW, L.rate(games(), players, NOW), players,
                    active['setka'], lambda: NOW, catalog=catalog, audit=audit)
            self.assertEqual(audit, dict(offered=1, issued=1))
            p, = ledger.values()
            catalog, active, _ = L.registry(self.config('off'), ledger)
            self.assertNotIn('setka', active)
            result = (L.parse_time(p['start']), tuple(p['ids']), p['players'], *WIN)
            ledger['unknown'] = dict(p, league='unknown')
            self.assertEqual(L.settle(ledger, {'setka': [result]}, NOW+2*L.HOUR, catalog), 1)
            del ledger['unknown']
            with tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)/'leagues'
                folder.mkdir()
                (folder/'ledger.json').write_text(json.dumps(ledger))
                self.assertEqual(len(L.rows(Path(tmp))), int(mode == 'on'))

    def test_removed_custom_league_recovers_from_cached_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            days = root/'elite/apish/days'
            days.mkdir(parents=True)
            data = Lists().row('Archive Men')
            L.pack(days/'2020-01-02.json.gz', [data])
            ledger = offer([event()])
            pick, = ledger.values()
            pick.update(league='Retired', api=data[4], start=data[1])
            catalog, active, _ = L.registry({}, ledger)
            self.assertFalse(active)
            with patch.object(L, 'read_archive', return_value={k: [] for k in catalog}):
                results = L.history(root, catalog)
            self.assertEqual(L.settle(ledger, results, NOW+L.HOUR, catalog), 1)

    def test_partial_day_retains_missing_fixture_until_late_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'elite/apish/days').mkdir(parents=True)
            (root/'elite/apish/state.json').write_text(json.dumps(dict(used={})))
            (root/'leagues').mkdir()
            path = root/'leagues/open-2030-05-09.json.gz'
            L.pack(path, [Lists().row(status='notstarted')])
            other = Lists().row('TT Cup')
            other[0] = 2
            with patch.object(L, 'ARCHIVE_END', NOW.date()-2*dt.timedelta(days=1)), patch.object(
                    L, 'compact', lambda r: r), patch.object(L, 'day_list', return_value=([other], 500)) as read:
                L.refresh(root, 'test', NOW, object())
                self.assertEqual(len(L.unpack(path)), 2)
                read.return_value = ([Lists().row()], 490)
                L.refresh(root, 'test', NOW+24*L.HOUR, object())
                self.assertFalse(path.exists())
                self.assertEqual(len(L.unpack(root/'elite/apish/days/2030-05-09.json.gz')), 2)

    def test_invalid_league_isolated(self):
        model = self.config('shadow')
        model['leagues']['setka']['weights'] = []
        _, active, errors = L.registry(model, {})
        self.assertTrue(errors)
        self.assertEqual(set(active), set(L.LEAGUES))
        rows = [Lists().row('TT Cup'), Lists().row('Setka Cup Ukraine', points=[('x', 1)]), []]
        self.assertEqual(len(L.from_list(rows, {**L.LEAGUES, **L.CANDIDATES})['ttcup']), 1)

    def test_shared_daily_limit_and_elite_capacity(self):
        players = L.Players(games())
        for code in L.LEAGUES:
            for capacity in (L.DAY_LIMIT, 6, 0):
                ledger = {str(i): dict(start=NOW.isoformat(), ids=['x', str(i)], league=L.LEAGUES[code][0])
                          for i in range(max(0, capacity-1))}
                audit = L.Counter()
                for n in (1, 2):
                    row = event(n, league=L.LEAGUES[code][1], start=NOW+n*L.HOUR)
                    L.issue(ledger, code, [row], NOW, L.rate(games(), players, NOW), players, RULE,
                            lambda: NOW, audit=audit, elite={L.betting_day(NOW): 100-capacity})
                self.assertEqual(len(ledger), capacity)
                self.assertEqual(audit['issued'], int(capacity > 0))
                self.assertEqual(audit['limit'], 2-int(capacity > 0))

    def test_config_outage_and_explicit_off_with_and_without_pending(self):
        off = dict(leagues={k: dict(mode='off') for k in L.LEAGUES})
        for config in (None, '', '{}', '{"leagues":{"czech":{}}}', json.dumps(dict(RULE, weights={})),
                       *[json.dumps(dict(RULE, weights={k: RULE['weights'][k]})) for k in L.LEAGUES],
                       json.dumps(off)):
            for pending in (False, True):
                with self.subTest(config=config, pending=pending), tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    (root/'capture').mkdir()
                    folder = root/'leagues'
                    folder.mkdir()
                    if config is not None:
                        (folder/'model.json').write_text(config)
                    if pending:
                        (folder/'ledger.json').write_text(json.dumps(offer([event()])))
                    results = {'czech': games(n=1, day=NOW+dt.timedelta(minutes=40)), 'ttcup': games()}
                    failed = config != json.dumps(off)
                    with patch.object(L, 'timestamp', return_value=NOW+2*L.HOUR), patch.object(
                            L, 'refresh', return_value=None), patch.object(L, 'history', return_value=results), patch.object(
                            L, 'board', return_value=([], NOW)) as board, contextlib.redirect_stdout(io.StringIO()), contextlib.chdir(root):
                        self.assertEqual(L.main({}, root), int(failed))
                    run = json.loads((folder/'runs.jsonl').read_text())
                    self.assertEqual(bool(run['errors']), failed)
                    if pending:
                        pick, = L.load(folder/'ledger.json').values()
                        self.assertEqual(pick['score'], [3, 0])
                    if not failed or config in (None, '', '{}'):
                        board.assert_not_called()


class ModelOnly(unittest.TestCase):
    def setUp(self):
        self.model = Registry().config('shadow')
        self.model.pop('order')
        self.rule = self.model['leagues']['setka']
        self.rule['model_only'] = True
        self.catalog, self.active, _ = L.registry(self.model, {})
        self.row = Lists().row(self.catalog['setka'][2], status='notstarted', sets=(0, 0), points=())
        self.row[1] = (NOW+L.HOUR).isoformat()

    def predict(self, records, rows, clock=NOW):
        return L.forecast_study(records, 'setka', self.active['setka'], self.catalog,
                                games(), rows, NOW, lambda: clock)

    def test_exact_identity_cutoff_and_hour_lag(self):
        records = {}
        self.predict(records, [self.row, self.row])
        self.predict(records, [self.row[:8]])
        self.predict(records, [self.row], NOW+L.HOUR)
        self.assertFalse(records)
        self.predict(records, [self.row])
        frozen = json.dumps(records)
        self.predict(records, [self.row], NOW+L.HOUR/2)
        self.assertEqual(frozen, json.dumps(records))
        pick = records['1']
        self.assertNotIn('price', pick)
        self.assertEqual(len(pick['features']), 5)
        self.assertEqual(len(pick['weights_version']), 64)
        self.assertEqual(pick['probability'], round(L.probability(self.rule['weights'], pick['features']), 6))
        self.active['setka']['weights']['setka'] = [0]*5
        fresh = {}
        self.predict(fresh, [self.row])
        self.assertNotEqual(fresh['1']['weights_version'], pick['weights_version'])
        self.predict(records, [self.row])
        self.assertEqual(json.dumps(records), frozen)
        final = Lists().row(self.row[4])
        final[1] = self.row[1]
        with patch.object(L, 'study_day', return_value=[final]):
            L.resolve_study(None, records, NOW+L.HOUR)
            self.assertIsNone(pick['score'])
            final[8] = [2, 3]
            L.resolve_study(None, records, NOW+2*L.HOUR)
            self.assertIsNone(pick['score'])
            final[8] = [2, 1]
            final[1] = NOW.isoformat()
            L.resolve_study(None, records, NOW+2*L.HOUR)
            self.assertIsNone(pick['score'])
            final[1] = self.row[1]
            L.resolve_study(None, records, NOW+2*L.HOUR)
            self.assertEqual(pick['score'], [0, 3])

    def test_model_only_cannot_be_public(self):
        self.rule['mode'] = 'on'
        _, active, errors = L.registry(self.model, {})
        self.assertTrue(errors)
        self.assertNotIn('setka', active)

    def test_existing_turn_budget_and_public_rows_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = os.getcwd()
            try:
                os.chdir(tmp)
                Path('capture').mkdir()
                root = Path('state')
                folder = root/'leagues'
                folder.mkdir(parents=True)
                (folder/'model.json').write_text(json.dumps(self.model))
                L.pack(folder/f'open-{NOW.date()}.json.gz', [self.row])
                with patch.object(L, 'timestamp', return_value=NOW), patch.object(
                        L, 'history', return_value={k: games(day=NOW-7*L.HOUR) for k in self.catalog}), patch.object(
                        L, 'refresh', return_value=None) as refresh, patch.object(
                        L, 'board', return_value=([], NOW)) as board, contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(L.main({}, root), 0)
                    refresh.assert_called_once()
                    self.assertEqual(set(refresh.call_args.kwargs['catalog']), set(L.LEAGUES))
                    board.assert_called_once()
                    self.assertEqual(board.call_args.args[1], L.turn(NOW))
                    self.assertTrue(L.load(folder/'model-shadow.json'))
                    self.assertEqual(L.rows(root), [])
                    (folder/'model.json').write_text('{}')
                    self.assertEqual(L.main({}, root), 1)
                    refresh.assert_called_once()
                    board.assert_called_once()
                    self.assertEqual(L.rows(root), [])
            finally:
                os.chdir(old)


if __name__ == '__main__':
    unittest.main()
