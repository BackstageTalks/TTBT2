import unittest
from ttbt_top_v3 import summary


class Top(unittest.TestCase):
    def test_rounding_stakes_and_no_replacement(self):
        days = {1:[(.9,'a',1.25,1),(.8,'b',2,0)]+[(.6,str(i),2,1) for i in range(8)],
                2:[(.8,'c',2,1)]}
        self.assertEqual(summary(days,2025,5)['per_active'],.5)
        self.assertEqual(summary(days,2025,20)['roi'],-.375)
        self.assertEqual(summary(days,2025,10,1.5)['zero_active'],2)
