import tempfile
import unittest
from pathlib import Path
import test_nike
from ttbt_rich import NAME,save,load,quotes
from ttbt_rich_import import merge,scores


class Rich(unittest.TestCase):
    def test_reverse_prices(self):
        f = test_nike.Nike()
        f.setUp()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/NAME).mkdir()
            path = root/NAME/'forecasts.json'
            p = next(iter(f.p.values()))
            p['quotes'] = []
            save(path,f.p)
            save(root/NAME/'score.json',{})
            save(root/'official.json',f.cards)
            for _ in range(2):
                quotes(root,f.now,receipt=f.data)
            q = next(iter(load(path).values()))['quotes']
            self.assertEqual(len(q),1)
            self.assertEqual(q[0]['odds'],[2.1,1.8])
            self.assertEqual(q[0]['bookmaker'],'Niké SK')
            fixture = ['123','','',p['start'],'Beta K.','Alpha J.',1.9,2.2,'','url','Fortuna SK',p['issued']]
            quotes(root,f.now,fixtures=[fixture])
            self.assertEqual(next(iter(load(path).values()))['quotes'][1]['odds'],[2.2,1.9])

    def test_import(self):
        r = ['x','2026-07-01T10:00:00+00:00','a','b',3,2,'TT Elite Series','final',
             'official-elite:1','official-elite:2','2026-12-01T00:00:00+00:00']
        self.assertEqual(scores(r,None,None),[])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            save(root/'official.json',{'x':r})
            save(root/'archive.json',{})
            added,_ = merge({}, {},root)
            self.assertEqual(merge({},added,root)[0],added)
            r[8:10] = r[8:10][::-1]
            r[4:6] = [2,3]
            self.assertFalse(merge({'x':r},{},root)[0])
            r[4:6] = [3,0]
            with self.assertRaises(ValueError):
                merge({'x':r},{},root)
