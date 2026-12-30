import unittest
from unittest.mock import patch
from ttbt_counts import observe
from ttbt import parse_time


class Counts(unittest.TestCase):
    def test_scope_and_duplicates(self):
        stamp = '2000-01-01T10:00:00+00:00'
        fixtures = [[i, '', '', stamp, 'Alpha', 'Beta'] for i in range(3)]
        links = {i: dict(official_event=i//2) for i in range(3)}
        with patch('builtins.print') as log:
            counts = observe('Test', [dict(startTime=stamp)]*3, parse_time(stamp), {},
                    fixtures, links, set(), 0, 3)
            log.assert_not_called()
            self.assertEqual(counts, dict(cards=3, started=3, future=0,
                priced=3, paired=0, outside_scope=1, ambiguous=2))

    def test_bad_card_is_isolated(self):
        self.assertIsNone(observe('Test', [{}], None, {}, [], {}, None, 0, 0))

    def test_bounded_private_hours(self):
        import json
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from datetime import timedelta
        with TemporaryDirectory() as d:
            root = Path(d)
            t = parse_time('2000-01-01T10:00:00Z')
            for book in ['Niké SK','Tipsport','Fortuna','Fortuna']:
                observe(book, [dict(startTime=t.isoformat(),name='Secret')], t,
                        {}, [], {}, None, 0, 0, root=root)
            path = root/'coverage.json'
            data = json.loads(path.read_text())
            self.assertNotIn('Secret', path.read_text())
            bucket = data['2000-01-01T10']
            self.assertEqual(set(bucket),{'nike','tipsport','fortuna'})
            self.assertEqual(bucket['fortuna']['cards'],2)
            observe('Tipsport', [], t+timedelta(days=7), {}, [], {}, None, 0, 0, root=root)
            self.assertEqual(list(json.loads(path.read_text())),['2000-01-08T10'])
