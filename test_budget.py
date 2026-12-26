import tempfile
import unittest
from pathlib import Path
from ttbt_budget import allowed,record,spent


class Budget(unittest.TestCase):
    def test_counts(self):
        with tempfile.TemporaryDirectory() as t:
            c = Path(t)
            for n in ('2026-12-22-1','2026-12-23-1','2026-12-23-h0917','2026-11-30-1','2026-12-22-1.unused'):
                (c/n).write_text('1')
            self.assertEqual(spent(c,'2026-12'),6+6+6)
            (c/'2026-12-23-1.calls').write_text('{"calls":1}')
            self.assertEqual(spent(c,'2026-12'),6+1+6)

    def test_actual_spend_includes_retries(self):
        with tempfile.TemporaryDirectory() as t:
            c,log = Path(t),Path(t)/'spent'
            slot = '2027-01-10-h0200'
            (c/slot).write_text('1')
            self.assertFalse(record(c,slot,log))
            self.assertEqual(spent(c,'2027-01'),6)    # unknown: may be an older, larger run
            log.write_text('tipsport 1\n')
            self.assertTrue(record(c,slot,log))
            self.assertEqual(spent(c,'2027-01'),1)

    def test_the_month_is_the_only_stop(self):
        with tempfile.TemporaryDirectory() as t:
            c = Path(t)
            (c/'2027-01-01-0').write_text('1')
            (c/'2027-01-01-0.calls').write_text('{"calls":29998}')
            self.assertTrue(allowed(c,'2027-01-10-1'))
            (c/'2027-01-10-h0200').write_text('1')
            self.assertFalse(allowed(c,'2027-01-10-h0400'))
            self.assertTrue(allowed(c,'2027-02-01-0'))


if __name__=='__main__':
    unittest.main()
