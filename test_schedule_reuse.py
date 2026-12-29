"""The official website is asked rarely, and one refusal does not stop the price read. Offline, invented rows."""
import json
import tempfile
import unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
import ttbt_settle_display as display

NOW = datetime(2026,12,29,17,tzinfo=timezone.utc)


class Reuse(unittest.TestCase):
    def run_ready(self,ages,effect=None):
        """`ages`: minutes since the official row of each tournament was read."""
        with tempfile.TemporaryDirectory() as t:
            elite,cards,targets = Path(t),{},{}
            for key,age in ages.items():
                uid = f'official-elite:{key}:1'
                cards[uid] = [uid,'','','','','','','scheduled','a','b',(NOW-timedelta(minutes=age)).isoformat(),'']
                targets[uid] = (key,NOW.date())
            path = elite/'official.json'
            path.write_text(json.dumps(cards))
            asked = []
            def collect(_,old):
                asked.append(sorted(k for k,_ in old.values()))
                if effect:
                    raise effect
                for uid in old:
                    cards[uid][10] = NOW.isoformat()
                path.write_text(json.dumps(cards))
            with patch.object(display,'collect',collect):
                kept,error = display.ready(elite,targets,lambda:NOW)
            return asked,sorted(k for k,_ in kept.values()),error

    def test_recent_pages_are_not_asked_again(self):
        self.assertEqual(self.run_ready({'1':0,'2':75}),([],['1','2'],None))
        self.assertEqual(self.run_ready({'1':10,'2':76,'3':300}),([['2','3']],['1','2','3'],None))

    def test_refusal_keeps_only_rows_inside_two_hours(self):
        for effect in (HTTPError('https://x',403,'',{},None),TimeoutError(),ValueError('missing tournament listing')):
            asked,kept,error = self.run_ready({'1':10,'2':120,'3':121},effect)
            self.assertEqual((asked,kept),([['2','3']],['1','2']))
            self.assertIs(error,effect)

    def test_refusal_without_a_current_row_stops(self):
        with self.assertRaises(HTTPError):
            self.run_ready({'1':121},HTTPError('https://x',429,'',{},None))

    def test_conflicting_page_always_stops(self):
        with self.assertRaisesRegex(ValueError,'result changed'):
            self.run_ready({'1':10,'2':100},ValueError('official result changed'))

    def test_row_from_the_future_is_not_current(self):
        self.assertEqual(self.run_ready({'1':-5})[0],[['1']])


if __name__=='__main__':
    unittest.main()
