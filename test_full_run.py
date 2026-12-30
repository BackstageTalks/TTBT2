import unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from ttbt_full_run import decide

NOW = datetime(2026,12,30,7,15,tzinfo=timezone.utc)    # 8:15 in Bratislava, the slot began at 6:00


def run(minutes,status='completed'):
    at = (NOW-timedelta(minutes=minutes)).isoformat().replace('+00:00','Z')
    return dict(created_at=at,updated_at=at,status=status)


class FullRun(unittest.TestCase):
    def test_first_read_of_the_slot_starts_the_full_run(self):
        self.assertEqual(decide([],NOW),(True,False))
        self.assertEqual(decide([run(136)],NOW),(True,False))    # 5:59 belongs to the slot before

    def test_failed_full_run_no_longer_blocks_prices(self):
        self.assertEqual(decide([run(60)],NOW),(False,True))
        self.assertEqual(decide([run(119)],NOW),(False,True))
        self.assertEqual(decide([run(120)],NOW),(True,True))
        self.assertEqual(decide([run(130),run(10)],NOW),(False,True))    # the last failure counts

    def test_running_one_is_not_started_twice(self):
        for status in ('queued','in_progress','pending'):
            self.assertEqual(decide([run(130),run(1,status)],NOW),(False,True))

    def test_workflow_asks_before_starting(self):
        text = Path('.github/workflows/hourly.yml').read_text()
        self.assertLess(text.index('ttbt_full_run.py'),text.index('gh workflow run daily.yml'))
        self.assertLess(text.index('gh workflow run daily.yml'),text.index('--reserve'))


if __name__=='__main__':
    unittest.main()
