import tempfile
import unittest
from datetime import datetime,timezone
from pathlib import Path
from unittest.mock import patch
import ttbt_run
from ttbt_keys import chosen,turn
from ttbt_settle_display import SOURCE,upcoming


class Turns(unittest.TestCase):
    def test_bratislava_hour_decides(self):
        at = lambda month,hour:turn(datetime(2026,month,23,hour,1,tzinfo=timezone.utc))
        self.assertEqual([at(12,9),at(12,10),at(12,11)],['nike','tipsport','nike'])    # 10:01, 11:01, 12:01
        self.assertEqual(at(7,8),'nike')    # 10:01 in summer

    def test_cron_names_the_bookmaker(self):
        odd = datetime(2026,12,24,10,30,tzinfo=timezone.utc)    # 11:30, the turn of Tipsport
        self.assertEqual([chosen(n,odd) for n in ('nike','tipsport','fortuna','auto','')],['nike','tipsport','fortuna','tipsport','tipsport'])
        with self.assertRaises(ValueError):
            chosen('unknown',odd)

    def test_winner_prediction_is_a_target_whatever_v3_says(self):
        now,start = datetime(2026,12,23,9,tzinfo=timezone.utc),'2026-12-23T11:00:00+00:00'
        i = 'official-elite:7:1'
        f = {i:dict(start=start,ids=['a','b'],match_a=.55)}
        c = {i:[i,start,'A','B',None,None,None,'scheduled','a','b','',SOURCE+'7']}
        self.assertFalse(upcoming(f,c,now))
        self.assertEqual(list(upcoming(f,c,now,winners={i:{}})),[i])

    def test_full_run_leaves_explicit_other_books_to_own_script(self):
        now = datetime(2026,12,23,10,tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as t, patch.object(ttbt_run,'timestamp',lambda:now), \
                patch.object(ttbt_run,'board') as board, patch.dict('os.environ',PULSE_PRO='x'), \
                patch.object(ttbt_run.ttbt_nike,'evaluate',lambda root:{}):
            root,temp = Path(t)/'state',Path(t)/'capture'
            (root/'claims').mkdir(parents=True), (root/'elite').mkdir(), temp.mkdir()
            (root/'claims'/'2026-12-23-1').write_text('1')
            ttbt_run.run(root,temp,'2026-12-23-1','tipsport')
            fortuna_temp=Path(t)/'fortuna'
            fortuna_temp.mkdir()
            ttbt_run.run(root,fortuna_temp,'2026-12-23-1','fortuna')
            board.assert_not_called()
            self.assertFalse((temp/'unhealthy').exists())
            board.return_value = (dict(status='stopped_http',attempts=[]),None,1)
            ttbt_run.run(root,Path(t),'2026-12-23-1','nike')
            self.assertEqual([c.args[2] for c in board.call_args_list],['nike'])


if __name__=='__main__':
    unittest.main()
