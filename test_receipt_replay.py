import copy
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import ttbt_settle_display as display
import ttbt_winners as winners
from test_winners import NOW, data, freeze


class HistoricalReceiptReplay(unittest.TestCase):
    def setup_rows(self):
        f,c = data([.8]*7)
        p = freeze({},f,c,NOW)
        for i,entry in p.items():
            entry['books']=[{'book':'Niké SK','price':1.4}]
            c[i][7]='final'
            c[i][4:6]=[3,1] if i!='m1' else [1,3]
            c[i][10]=(NOW+timedelta(hours=5)).isoformat()
        def q(minutes):
            return dict(provider='Pulse',bookmaker='Niké SK',odds=[1.4,3.0],observed=(NOW+timedelta(minutes=minutes)).isoformat())
        f['m0']['quotes']=[q(-20),q(10),q(-2)]
        f['m1']['quotes']=[q(10)]
        f['m2']['quotes']=[q(-20),q(11)]  # after now, same saved price
        f['m3']['quotes']=[dict(q(10),observed=p['m3']['start'])]
        f['m4']['quotes']=[q(10)]
        f['m4']['ids']=f['m4']['ids'][::-1]
        f['m5']['quotes']=[q(10)]
        f['m5']['start']=(NOW+timedelta(hours=4)).isoformat()
        f['not-m6']=f.pop('m6')
        return f,c,p

    def test_receipt_only_and_identity(self):
        f,c,p=self.setup_rows()
        before=copy.deepcopy(p)
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            folder=root/winners.NAME
            folder.mkdir()
            path=folder/'winners.json'
            path.write_text(json.dumps(p))
            src=folder/'forecasts.json'
            src.write_text(json.dumps(f))
            original_forecasts=src.read_bytes()
            now=NOW+timedelta(minutes=10)
            self.assertEqual(winners.replay_receipts(root,now),2)
            result=json.loads(path.read_text())
            self.assertEqual(set(i for i,v in result.items() if 'receipt' in v),{'m0','m1'})
            self.assertEqual(result['m0']['receipt']['observed'],(NOW-timedelta(minutes=2)).isoformat())
            self.assertEqual(result['m1']['receipt']['observed'],now.isoformat())
            self.assertEqual({i:{k:v for k,v in row.items() if k!='receipt'} for i,row in result.items()},before)
            content=path.read_bytes()
            self.assertEqual(winners.replay_receipts(root,now),0)
            self.assertEqual(path.read_bytes(),content)
            self.assertEqual(src.read_bytes(),original_forecasts)
            src.unlink()
            self.assertEqual(winners.replay_receipts(root,now),0)
            self.assertEqual(path.read_bytes(),content)

    def test_existing_receipt_immutable_and_malformed_quotes_ignored(self):
        f,c,p = self.setup_rows()
        now = NOW+timedelta(minutes=10)
        a = p['m0']
        existing = dict(book='Fortuna SK',price=1.5,observed=NOW.isoformat())
        a['receipt'] = existing
        before=copy.deepcopy(a)
        self.assertFalse(winners.receipt(a,f['m0']['quotes'],now))
        self.assertEqual(a,before)
        self.assertFalse(winners.receipt(p['m1'],[None,{},dict(f['m1']['quotes'][0],odds=[float('nan'),3])],now))
        self.assertNotIn('receipt',p['m1'])

    def test_settlement_entrypoint_persists_receipt_and_renders(self):
        f,c,p=self.setup_rows()
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'state'
            elite=root/'elite'
            folder=elite/winners.NAME
            folder.mkdir(parents=True)
            (folder/'daily150.json').write_text('[]')
            (elite/'official.json').write_text(json.dumps(c))
            path=folder/'winners.json'
            path.write_text(json.dumps(p))
            (folder/'forecasts.json').write_text(json.dumps(f))
            now=NOW+timedelta(minutes=10)
            def render(root,dest,stamp,only_if_changed):
                self.assertIn('receipt',json.loads(path.read_text())['m0'])
                self.assertTrue(only_if_changed)
            with patch.object(display,'timestamp',return_value=now),patch.object(display,'collect') as collect,patch.object(display.api,'enabled',return_value=False),patch.object(display.api,'conflicts',return_value=0),patch.object(display,'render',side_effect=render) as rendered:
                display.refresh(root)
                collect.assert_not_called()
                rendered.assert_called_once()
            self.assertIn('receipt',json.loads(path.read_text())['m1'])

    def test_workflows_stage_exact_winners_path(self):
        text="if test -f elite/elite-rich-v3-01/winners.json; then git add elite/elite-rich-v3-01/winners.json; fi"
        for name in ('hourly','settle'):
            self.assertEqual((Path(__file__).parent/'.github/workflows'/f'{name}.yml').read_text().count(text),1)


if __name__=='__main__':
    unittest.main()
