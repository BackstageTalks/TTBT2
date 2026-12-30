import json
import tempfile
import unittest
from unittest.mock import patch
import ttbt_ledger
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
import ttbt_fortuna
from test_elite_live import card,ELITE
from test_pulsescore import fixture,SEEN,CUT
from ttbt_ledger import load
from ttbt_rich import NAME,save
from ttbt_top5 import freeze

NOW = CUT-timedelta(minutes=1)    # a pick needs more than five minutes to the start


class Fortuna(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = Path(tmp.name)
        ttbt_ledger.write_once(p/"czech-top.json",{"train_2024":{str(k):{"points":73,"sets":4,"over_3_5":.5} for k in range(5,9)}})
        patcher = patch.object(ttbt_ledger,"REPORTS",p)
        patcher.start()
        self.addCleanup(patcher.stop)

    def collect(self,events,status='complete'):
        """Fortuna is the only bookmaker here: its price alone has to make the pick."""
        c = card(1)
        with tempfile.TemporaryDirectory() as tmp:
            elite = Path(tmp)/'elite'
            (elite/NAME).mkdir(parents=True)
            cards = {c[0]:c}
            for i in range(2,18):
                row = card(i)
                row[1],row[4:6],row[7] = f'2026-12-18T{i:02}:00:00+00:00',[3,1],'final'
                cards[row[0]] = row
            save(elite/'official.json',cards)
            save(elite/'history.json',{})
            save(elite/NAME/'score.json',{})
            save(elite/NAME/'forecasts.json',{c[0]:dict(start=c[1],ids=c[8:10],players=c[2:4],match_a=.75,issued=SEEN,quotes=[])})
            path = Path(tmp)/'board.json'
            path.write_text(json.dumps(dict(observed_utc=SEEN,body=dict(events=events,total=len(events)))))
            with patch.object(ttbt_fortuna,'board',return_value=(dict(status=status,attempts=[]),path,1)), \
                    patch.object(ttbt_fortuna,'timestamp',return_value=NOW):
                done = ttbt_fortuna.collect(elite,Path(tmp),{})
            issues = [load(p) for p in elite.glob('issues/*/*.json')]
            return done,freeze([],load(elite/NAME/'forecasts.json'),{c[0]:c},NOW,daily=True),issues

    def test_coverage_failure_keeps_read_and_issue(self):
        with patch("ttbt_counts.persist", side_effect=OSError) as write:
            self.test_one_bookmaker_is_enough()
            write.assert_called_once()

    def test_one_bookmaker_is_enough(self):
        game = fixture()
        game.update(league=ELITE,home='Alpha J.',away='Beta K.')
        away,home = game['markets'][0]['selections']
        away.update(rawName='Beta K.',odds='2.40')
        home.update(rawName='Alpha J.',odds='1.55')
        done,batches,issues = self.collect([game])
        pick = next(iter(batches[0]['picks'].values()))
        self.assertEqual((done,pick['quote']['bookmaker'],pick['price']),(True,'Fortuna SK',1.55))
        self.assertEqual((len(issues),len(issues[0]['board']),issues[0]['top']),(1,1,[]))

    def test_empty_and_failed_boards(self):
        done,batches,_ = self.collect([])
        self.assertEqual((done,batches),(True,[]))
        done,batches,issues = self.collect([],'stopped_http')
        self.assertEqual((done,batches,issues),(False,[],[]))


if __name__=='__main__':
    unittest.main()
