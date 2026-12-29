"""Exercise the same current-run proof and public projection as the TT clock."""
from datetime import timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ttbt_display import project
from ttbt_issue_guard import prepare, issue
from ttbt_overview import page
from ttbt_rich import NAME, save
from ttbt_table import build
from ttbt_top5 import RESTORE_SWITCH, RESTORED, V5_SHADOW, betting_day
from ttbt_winners import add_low


class RestoredIssuance(unittest.TestCase):
    def new_day(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        self.root = self.state / 'elite'
        self.folder = self.root / NAME
        self.folder.mkdir(parents=True)
        save(self.state / 'history.json', {})
        save(self.root / 'history.json', {})
        save(self.folder / 'history.json', {'cards': {}})
        self.now = RESTORE_SWITCH + timedelta(minutes=5)
        self.shadow = self.folder / 'rule-v5-shadow.json'
        self.cards, self.forecasts, self.chances, self.prices = {}, {}, {}, {}

    def add(self, uid, v3, v5, price, **fields):
        start = (self.now + timedelta(hours=1)).isoformat()
        ids = ['a'+uid, 'b'+uid]
        self.cards[uid] = [uid,start,*ids,None,None,'','scheduled',*ids,self.now.isoformat()]
        self.forecasts[uid] = dict(start=start, players=ids, ids=ids, match_a=v3,
                                   issued=self.now.isoformat(), quotes=[], **fields)
        self.chances[uid] = v5
        self.prices[uid] = price

    def read(self, name):
        return json.loads((self.folder / name).read_text())

    def run_clock(self):
        save(self.root / 'official.json', self.cards)
        save(self.folder / 'forecasts.json', self.forecasts)
        prepare(self.root, self.state, self.now, self.now)
        for uid, p in self.forecasts.items():
            p['quotes'].append(dict(provider='Pulse', bookmaker='Niké SK',
                                    source='https://www.nike.sk/tipovanie/zapas/123',
                                    observed=self.now.isoformat(), odds=[self.prices[uid],2.7]))
        save(self.folder / 'forecasts.json', self.forecasts)
        def rate(root, rows, now):
            return {i:self.chances[i] for i in rows}
        with patch('ttbt_elite_v5.predict', side_effect=rate):
            issue(self.root, self.state, self.now)
        return project(build(self.state, self.now), betting_day(self.now))

    def test_only_below_floor_can_bypass_regular_locks_limit_and_link_check(self):
        # No shared opponents. Neither ordinary LOCKS nor restored TOP qualify.
        self.new_day()
        for i in range(12):
            self.add(str(i), .61, .82, 1.50 if i%2 else 1.60)
        self.add('low', .61, .82, 1.49)
        board = self.run_clock()
        self.assertFalse(board['items'])
        self.assertEqual(len(self.read('rule-140.json')[0]['picks']), 13)
        self.assertEqual(len(self.read(self.shadow.name)[0]['picks']), 12)
        self.assertEqual(list(self.read('winners.json')), ['low'])
        self.assertEqual([p['rank'] for p in board['winners'][board['day']]], [1])

    def test_low_uses_original_side_price_and_preserves_issued(self):
        self.new_day()
        for uid in ('in','out','missing','issued'):
            self.add(uid, .61, .18, 1.6)
        low = {i:dict(p, side=1, probability=.82, price=1.45, model='elite-v5-01')
               for i,p in self.forecasts.items()}
        low['in'].update(price=1.55, quote={'odds':[2.7,1.40]})
        low['out']['quote'] = {'odds':[2.7,1.50]}
        prior = {'issued':dict(frozen=self.now.isoformat(), rank=1)}
        issued = prior['issued'].copy()
        result = add_low(prior, low, {}, self.cards, self.now)
        self.assertEqual(result['issued'], issued)
        self.assertEqual(set(result), {'in','issued'})
        self.assertEqual(result['in']['rank'], 2)

    def test_regular_locks_still_take_ten_linked_matches_at_top_prices(self):
        self.new_day()
        for i in range(12):
            self.add(str(i), .61, .82, 1.60)
        with patch('ttbt_winners.unlinked', return_value=set()):
            board = self.run_clock()
        winners = board['winners'][board['day']]
        self.assertEqual([p['rank'] for p in winners], list(range(1,11)))
        self.assertFalse(any(p.get('low') for p in self.read('winners.json').values()))

    def test_damaged_shadow_never_blocks_issuance_or_gets_overwritten(self):
        for invalid in ('{', '{}', '[{}]'):
            with self.subTest(invalid=invalid):
                self.new_day()
                self.add('top', .80, .81, 1.60)
                self.add('low', .61, .82, 1.45)
                self.shadow.write_text(invalid)
                board = self.run_clock()
                self.assertEqual(self.shadow.read_text(), invalid)
                self.assertEqual(len(board['items']), 1)
                self.assertEqual(len(board['winners'][board['day']]), 1)
                scores = self.read('rule-score.json')['rules']
                self.assertIn(RESTORED['name'], scores)
                self.assertNotIn(V5_SHADOW['name'], scores)
                data = dict(generated=self.now.isoformat(),fixtures=0,models={},picks={})
                self.assertIn('porovnanie V5 je nedostupné', page(data,scores,{}))

    def test_shadow_write_failure_keeps_public_board(self):
        self.new_day()
        self.add('top', .80, .81, 1.60)
        self.add('low', .61, .82, 1.45)
        self.shadow.write_text('[]')
        def write(path, data):
            if path == self.shadow:
                raise OSError('synthetic write failure')
            save(path, data)
        with patch('ttbt_top5.save', side_effect=write):
            board = self.run_clock()
        self.assertEqual(self.shadow.read_text(), '[]')
        self.assertEqual(len(board['items']), 1)
        self.assertEqual(len(board['winners'][board['day']]), 1)
        self.assertNotIn(V5_SHADOW['name'], self.read('rule-score.json')['rules'])

    def test_invalid_probabilities_and_wrong_model_are_isolated(self):
        self.new_day()
        self.add('top', .80, None, 1.60)
        self.add('other', .89, .78, 1.60, model='elite-v5-01')
        for i,p in enumerate((True, 1.05, -.2, None, '0.95')):
            self.add(str(i), p, .58, 1.60)
        board = self.run_clock()
        self.assertEqual([p['probability'] for p in board['items']], [.80])
        self.assertEqual(list(self.read(self.shadow.name)[0]['picks']), ['other'])


if __name__ == '__main__':
    unittest.main()
