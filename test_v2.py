import unittest
import tempfile,json
from pathlib import Path
from unittest.mock import patch
import ttbt_v2
from datetime import timedelta
from test_elite_live import CUT, card
from ttbt_v2 import shadow
from ttbt_independent import score


class V2(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        model = Path(tmp.name,"synthetic.json")
        model.write_text(json.dumps(dict(fields=ttbt_v2.FIELDS,weights=[.01]*len(ttbt_v2.FIELDS))))
        p = patch.object(ttbt_v2,"MODEL",model)
        p.start()
        self.addCleanup(p.stop)

    def test_paired(self):
        rows = {}
        now = CUT-timedelta(minutes=1)
        for i in range(2,17):
            r = card(i)
            r[1] = f"2026-12-18T{i:02}:00:00+00:00"
            r[4:6] = [3,1]
            r[7] = "final"
            rows[r[0]] = r
        game = card(1)
        rows[game[0]] = game
        batch = shadow(rows,{},now)
        p = batch[game[0]]["v2_a"]
        self.assertTrue(0<p<1)
        self.assertFalse(shadow(rows,batch,now))
        game[8:10] = game[8:10][::-1]
        self.assertAlmostEqual(1-p,shadow(rows,{},now)[game[0]]["v2_a"])
        game[8:10] = game[8:10][::-1]
        r[10] = CUT.isoformat()
        self.assertFalse(shadow(rows,{},now))
        game[4:6] = [3,2]
        game[7] = "final"
        game[10] = (CUT+timedelta(hours=1)).isoformat()
        for t,n in [(CUT,0),(CUT+timedelta(hours=2),1)]:
            summary = score(rows,batch,t,True)["metrics"]
            self.assertEqual(summary["v2_a"]["n"],n)
            self.assertEqual(summary["blend_a"]["n"],n)
