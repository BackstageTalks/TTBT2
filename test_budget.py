import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from ttbt_budget import LIMIT,allowed,record,spent


class Budget(unittest.TestCase):
    def test_claims_before_the_split_count_for_every_key(self):
        with tempfile.TemporaryDirectory() as t:
            c = Path(t)
            for n in ('2026-12-22-1','2026-12-23-1','2026-12-23-h0917','2026-11-30-1','2026-12-22-1.unused'):
                (c/n).write_text('1')
            self.assertEqual(spent(c,'2026-12','nike'),6+6+6)
            (c/'2026-12-23-1.calls').write_text('{"calls":1}')
            self.assertEqual([spent(c,'2026-12',b) for b in ('nike','fortuna','tipsport')],[13,13,13])

    def run_budget(self,*args):
        return subprocess.run([sys.executable,str(Path(__file__).with_name('ttbt_budget.py')),*map(str,args)],capture_output=True).returncode

    def test_reservation_then_actual_spend_of_one_key(self):
        with tempfile.TemporaryDirectory() as t:
            c,log = Path(t),Path(t).with_suffix('.log')
            slot = '2027-01-10-h1000'
            self.assertEqual(self.run_budget(c,slot,'tipsport'),0)
            self.assertFalse((c/(slot+'.calls')).exists())    # planning alone reserves nothing
            self.assertEqual(self.run_budget(c,slot,'tipsport','--reserve'),0)
            (c/slot).write_text('1')
            self.assertEqual([spent(c,'2027-01',b) for b in ('tipsport','nike')],[2,0])
            self.assertFalse(record(c,slot,'tipsport',log))
            self.assertEqual(spent(c,'2027-01','tipsport'),2)    # a crash keeps the reservation
            try:
                log.write_text('nike 1\n')
                self.assertFalse(record(c,slot,'tipsport',log))    # another bookmaker is never booked here
                log.write_text('tipsport 1\n')
                self.assertEqual(self.run_budget(c,slot,'tipsport','--record',log),0)
            finally:
                log.unlink()
            self.assertEqual([spent(c,'2027-01',b) for b in ('tipsport','nike')],[1,0])

    def test_each_key_stops_alone_at_500(self):
        with tempfile.TemporaryDirectory() as t:
            c = Path(t)
            (c/'2027-01-01-0').write_text('1')
            for calls,ok in ((LIMIT-2,True),(LIMIT-1,False)):
                (c/'2027-01-01-0.calls').write_text(json.dumps(dict(book='nike',calls=calls)))
                self.assertEqual(allowed(c,'2027-01-10-1','nike'),ok)
            self.assertEqual(self.run_budget(c,'2027-01-10-1','nike','--reserve'),3)
            self.assertFalse((c/'2027-01-10-1.calls').exists())
            self.assertTrue(allowed(c,'2027-01-10-1','fortuna'))
            self.assertTrue(allowed(c,'2027-02-01-0','nike'))
            self.assertNotEqual(self.run_budget(c,'2027-01-10-1','other'),0)
        self.assertEqual(LIMIT,500)


if __name__=='__main__':
    unittest.main()
