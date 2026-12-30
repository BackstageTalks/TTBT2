import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from ttbt_budget import allowed, save
from ttbt_setka import LEAGUES, HOUR, archive, page, parse_time, project, run

NOW = parse_time('2040-01-31T22:58:00+00:00')
BOOK, LEAGUE = LEAGUES['setka']


def history(count=30):
    return [dict(league='Setka Cup', scheduled_utc=(NOW-i*HOUR).isoformat(),
                 source_final_at_utc='', home_name='Zivra X.', away_name='Nuvro Q.',
                 source_home_id='a', source_away_id='b', sets_home='3', sets_away='1')
            for i in range(1, count+1)]


def board(**changes):
    selections = [dict(isActive=True, canonicalOutcome=s, odds=str(1 + i/100))
                  for i,s in enumerate(('HOME','AWAY'), 1)]
    market = dict(isActive=True, canonicalMarket='MATCH_RESULT', period='FULL_TIME',
                  selections=selections)
    return dict(home='Živra X.', away='Nuvro Q.', eventId='ufo:mtch:test-1',
                sport='table_tennis', league=LEAGUE, live=False, markets=[market],
                startTime=(NOW+timedelta(minutes=3)).isoformat(), updatedAt=NOW.isoformat()) | changes


def apply(data, row, games=None, final=False, now=NOW, book=BOOK):
    project(data, history() if games is None else games, book, row['league'], [row],
            final, now, lambda:now)
    return page(data, now)['rows']


class Setka(unittest.TestCase):
    def test_exact_name_collision_and_same_player(self):
        games = history()
        self.assertFalse(apply({}, board(), games+[games[0] | dict(source_home_id='c')]))
        self.assertFalse(apply({}, board(away='Zivra X.')))
        self.assertFalse(apply({}, board(home='Zivra Xa')))
        self.assertFalse(apply({}, board(), history(29)))

    def test_known_at_issue(self):
        games = history()
        self.assertEqual(len(archive(games, NOW)[1]), 30)
        self.assertFalse(apply({}, board(), games[:-1]+[games[-1] | dict(
            scheduled_utc=(NOW-HOUR+timedelta(seconds=1)).isoformat())]))
        games[0]['source_final_at_utc'] = (NOW+HOUR).isoformat()
        self.assertFalse(apply({}, board(), games))

    def test_midnight_and_reversed_final_by_book_and_event(self):
        d = {}
        row = board()
        pick, = apply(d,row)
        self.assertGreaterEqual(pick['probability'], .72)
        self.assertFalse(pick['top'])
        self.assertEqual(pick['event_id'], row['eventId'])
        at = NOW+HOUR
        result = board(home=row['away'], away=row['home'], score=dict(home='1', away='3'),
                       updatedAt=at.isoformat(), settlement=dict(state='final', final=True,
                       inPlay=False, finalAt=at.isoformat()))
        self.assertIsNone(apply(d,result | dict(eventId='ufo:mtch:other'),final=True,now=at)[0]['score'])
        self.assertIsNone(apply(d,result | dict(settlement={}),final=True,now=at)[0]['score'])
        self.assertEqual(apply(d,result,final=True,now=at)[0]['score'], [3,1])
        self.assertEqual(len(d['finals']), 2)

    def test_move_cancel_and_no_reissue(self):
        for changed in (board(startTime=(NOW+HOUR).isoformat()), board(cancelled=True)):
            data = {}
            self.assertTrue(apply(data,board()))
            self.assertFalse(apply(data,changed))
            self.assertFalse(apply(data,board()))

    def test_cutoffs_and_market(self):
        self.assertFalse(apply({},board(startTime=(NOW+timedelta(minutes=2)).isoformat())))
        self.assertFalse(apply({},board(markets=[])))
        for key in ('setka-ua','setka-md'):
            book, league = LEAGUES[key]
            row = board(league=league,eventId='123')
            for minutes in (5,6):
                row['startTime'] = (NOW+timedelta(minutes=minutes)).isoformat()
                self.assertEqual(bool(apply({},row,book=book)), minutes>5)

    def test_exhausted_shared_counter(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            slot = '2040-01-31-h1000'
            (root/slot).touch()
            save(root,slot,'fortuna',499)
            self.assertFalse(allowed(root,'2040-01-31-h1200','fortuna'))
            self.assertTrue(allowed(root,'2040-02-01-h1200','fortuna'))

    @patch('ttbt_setka.fetch')
    def test_off(self, fetch):
        for flag in ('', 'ON','true',' on'):
            run({'TTBT_SETKA':flag})
        run({})
        fetch.assert_not_called()

    def test_reserved_request_retry_and_month_boundary(self):
        from unittest.mock import Mock
        from ttbt_keys import KEYS
        from ttbt_setka import fetch
        import json
        env = dict(SLOT='2040-01-31-h2358', BOOK=BOOK, READ_BOOK='setka',
                   GITHUB_RUN_ID='synthetic', **{KEYS[BOOK]:'fixture'})
        opener = Mock()
        opener.open.side_effect = TimeoutError
        with patch('ttbt_setka.Path') as path:
            claim = path.return_value.__truediv__.return_value
            claim.read_text.return_value = 'synthetic'
            claim.with_suffix.return_value.read_text.return_value = json.dumps(
                dict(book=BOOK, slot=env['SLOT'], calls=2))
            with self.assertRaisesRegex(ValueError, 'expired'):
                fetch(env, opener, Mock(), Mock(side_effect=[NOW, NOW+HOUR]))
            self.assertEqual(opener.open.call_count, 1)
            opener.reset_mock()
            with self.assertRaises(TimeoutError):
                fetch(env, opener, Mock(), lambda:NOW)
            self.assertEqual(opener.open.call_count, 2)
            self.assertIn('Setka%20Cup', opener.open.call_args.args[0].full_url)
