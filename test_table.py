import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from ttbt_markets import totals
from ttbt_table import profile


class Markets(unittest.TestCase):
    def test_sets(self):
        opts=[dict(rawName=str(n),isActive=True,suspended=False,odds=2.7,selectionId=f"ufo:opt:m-{n}") for n in (3,4,5)]
        market=dict(rawName="Presný počet setov",isActive=True,suspended=False,period="FULL_TIME",
                    marketId="ufo:mkt:test",selections=opts)
        self.assertEqual(totals(dict(markets=[market]))[0]["kind"],"sets")
        self.assertFalse(totals(dict(markets=[market,market])))
        opts[1]["suspended"]=True
        self.assertFalse(totals(dict(markets=[market])))

    def test_points(self):
        opts=[dict(canonicalOutcome=k,line=74.5,isActive=True,suspended=False,odds=1.85,
                   selectionId=f"ufo:opt:m-{i}") for i,k in enumerate(("UNDER","OVER"))]
        market=dict(canonicalMarket="OVER_UNDER",line=74.5,moreInfo={"marketType":"Počet bodov v zápase"},
                    isActive=True,suspended=False,period="FULL_TIME",marketId="ufo:mkt:test",selections=opts)
        self.assertEqual(totals(dict(markets=[market]))[0]["kind"],"points")
        opts[1]["line"]=75.5
        self.assertFalse(totals(dict(markets=[market])))

    def test_profile(self):
        with TemporaryDirectory() as d:
            self.assertIsNone(profile("N","id",Path(d),{})["image"])
            self.assertIsNone(profile("N","id",Path(d),{"id":{"image":"../bad.png"}})["image"])
