import unittest
from datetime import timedelta
from test_elite_live import card, CUT
from ttbt_independent import prospective,score


class Independent(unittest.TestCase):
    def test_as_of_and_exactly_once(self):
        rows = {}
        for i in range(2,17):
            r=card(i)
            r[1]=f"2026-12-18T{i:02}:00:00+00:00"
            r[4:6]=[3,1]
            r[7]="final"
            rows[r[0]]=r
        r=card(1)
        now=CUT-timedelta(minutes=1)
        rows[r[0]]=r
        batch=prospective(rows,{},now)
        self.assertEqual(len(batch),1)
        self.assertFalse(prospective(rows,batch,now))
        self.assertFalse(prospective(rows,{},CUT))
        self.assertEqual(score(rows,batch,CUT)["counts"]["pending"],1)
        r[4:6]=[3,2]
        r[7]="final"
        r[10]=(CUT+timedelta(hours=1)).isoformat()
        self.assertEqual(score(rows,batch,CUT)["counts"]["pending"],1)
        later=CUT+timedelta(hours=2)
        self.assertEqual(score(rows,batch,later)["metrics"]["match_a"]["accuracy"],1)
        r[8]="official-elite:999"
        self.assertEqual(score(rows,batch,later)["counts"]["excluded_identity_or_time"],1)
