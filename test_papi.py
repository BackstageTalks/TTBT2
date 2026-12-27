import copy
import fcntl
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import ttbt_papi as papi

CARD = ['official-elite:1','2042-12-09T13:40:00+00:00','Fivon Felnaro','Kryvon Karvexo',3,1,'TT Elite Series','final','a','b']
SETS = [[14,16],[11,6],[11,4],[12,10]]


def row(**change):
    fixture = dict(fixtureId='id1',sportId=25,tournamentId=36377,tournamentName='TT Elite Series',statusId=2,
                   participant1Id=1,participant2Id=2,participant1Name='Felnaro, Fivon',
                   participant2Name='Karvexo, Kryvon',startTime='2042-12-09T13:40:00.000Z',
                   trueStartTime='2042-12-09T13:42:47.000Z')
    fixture.update(change)
    price = dict(at='2042-12-09T13:06:19+00:00',book='bet365',family='Winner',fixture='id1',line=0.0,marketId='251',
                 outcomeIds=[251,252],price=[2.62,1.46])
    return dict(source_fixture=fixture,result=dict(result=[3,1],sets=copy.deepcopy(SETS)),validation='valid',
                active_pairs=[price],exact_tdb_control=dict(tdb_id=CARD[0],orientation_swapped=False))


def stage(*rows):
    return dict(schema=1,stage_only=True,source='s',source_hashes={'raw':'h'},archive_commit='c',pinned_tdb_state='t',
                rows=list(rows))


def merge(data,layer={},card=CARD,points=SETS,sha='x',more={}):
    return papi.merge(layer,data,sha,{**({CARD[0]:card} if card else {}),**more},{CARD[0]:points})


class PapiTest(unittest.TestCase):
    def setUp(self):
        # Invented market catalogue. No private market report, fixtures or real prices are read.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        catalogue = Path(tmp.name, "catalogue.json")
        rows = [dict(marketId=251,marketName="Winner",marketType="moneyline",period="result",
                    handicap=0.0,sportId=25,playerProp=False,outcomes=[{"outcomeId":251},{"outcomeId":252}]),
                dict(marketId=25145,marketName="Total Points",marketType="totals-points",period="result",
                    handicap=75.5,sportId=25,playerProp=False,outcomes=[{"outcomeId":25145},{"outcomeId":25146}])]
        catalogue.write_text(json.dumps(rows))
        for key,value in (("CATALOGUE",catalogue),("CATALOGUE_SHA",hashlib.sha256(catalogue.read_bytes()).hexdigest())):
            patcher = mock.patch.object(papi,key,value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def refused(self,data,**kw):
        with self.assertRaises((ValueError,KeyError)):
            merge(data,**kw)

    def test_import_is_idempotent_and_leaves_its_input_alone(self):
        layer,added = merge(stage(row()))
        self.assertEqual((added,layer['links']),(dict(results=1,quotes=1,links=1),{'papi:id1':dict(id=CARD[0],swapped=False,stage='x')}))
        self.assertEqual(layer['results']['papi:id1']['ids'],['papi:1','papi:2'])
        before = copy.deepcopy(layer)
        again,added = merge(stage(row()),layer)
        self.assertEqual((again,sum(added.values()),layer),(before,0,before))
        later,added = merge(stage(row()),layer,sha='y')    # the first stage stays the origin of the row
        self.assertEqual((sum(added.values()),later['results'],set(later['sources'])),(0,before['results'],{'x','y'}))
        changed = row()
        changed['active_pairs'][0]['price'] = [2.68,1.46]
        self.refused(stage(changed),layer=layer)
        self.assertEqual(layer,before)

    def test_equal_lines_keep_one_quote_even_on_legacy_replay(self):
        layer,_ = merge(stage(row()))
        k,q = layer['quotes'].popitem()
        layer['quotes'][k.replace('|0|','|0.0|')] = q
        r = row()
        r['active_pairs'][0]['line'] = 0
        self.assertEqual(merge(stage(r),layer)[0],layer)
        r['active_pairs'][0]['price'] = [2.8,1.4]
        self.refused(stage(r),layer=layer)

    def test_another_time_or_line_is_another_price(self):
        r = row()
        r['active_pairs'] += [dict(r['active_pairs'][0],at='2042-12-09T13:07:00+00:00',price=[2.58,1.47]),
                              dict(r['active_pairs'][0],family='Total Points',marketId='25145',line=75.5,outcomeIds=[25145,25146]),
                              dict(r['active_pairs'][0])]
        layer,added = merge(stage(r))
        self.assertEqual((len(layer['quotes']),added['quotes']),(3,3))    # the repeated price is counted once

    def test_bad_matches_are_refused(self):
        for change in (dict(statusId=1),dict(tournamentName='TT Cup'),dict(tournamentId=5),dict(participant2Id=1),
                       dict(participant1Name=' ')):
            self.refused(stage(row(**change)))
        for sets in (SETS[:3],SETS+[[11,2]],[[14,16],[11,6],[11,4],[12,9]],[[14,16],[11,6],[11,4],[10,8]],
                     [[14,16],[11,6],[11,4],[12.0,10]]):
            r = row()
            r['result']['sets'] = sets
            self.refused(stage(r))
        self.refused(stage(row(),row()))
        self.refused(dict(stage(row()),stage_only=False))

    def test_prices_after_the_start_or_malformed_are_refused(self):
        for change in (dict(at='2042-12-09T13:40:00+00:00'),dict(fixture='id2'),dict(price=[1.0,2]),dict(price=[1.5]),
                       dict(price=[float('nan'),2]),dict(outcomeIds=[251,251]),dict(family='Winner?'),dict(line=float('inf')),
                       dict(outcomeIds=[252,251]),dict(family='Total Points',line=42.5),dict(marketId='253'),dict(book=' '),
                       dict(price=[1.2,1.3]),dict(price=[2.75,1.8])):
            r = row()
            r['active_pairs'][0].update(change)
            self.refused(stage(r))
        # An earlier real start is the limit too.
        self.refused(stage(row(trueStartTime='2042-12-09T13:05:00.000Z')))
        self.refused(stage(row(trueStartTime=None)))

    def test_link_needs_names_start_result_and_set_scores(self):
        for card in (CARD[:2]+['Fivon Felnaro','Jan Nexaro']+CARD[4:],CARD[:4]+[1,3]+CARD[6:],
                     CARD[:1]+['2042-12-09T13:50:00+00:00']+CARD[2:],CARD[:7]+['scheduled']+CARD[8:],None,
                     CARD[:6]+['TT Cup']+CARD[7:],CARD[:2]+['F. Felnaro','K. Karvexo']+CARD[4:]):
            self.refused(stage(row()),card=card)
        for points in (SETS[::-1],None):
            self.refused(stage(row()),points=points)
        self.refused(stage(row(participant1Name='M., F.',participant2Name='K., K.')))
        self.refused(stage(row()),more={'official-elite:2':['official-elite:2',*CARD[1:]]})      # two official candidates
        self.refused(stage(row(),row(fixtureId='id2') | dict(active_pairs=[])))    # one official match, two source matches
        turned = CARD[:2]+CARD[3:1:-1]+[1,3]+CARD[6:]
        self.refused(stage(row()),card=turned,points=[s[::-1] for s in SETS])      # the stage claimed the other order
        r = row()
        r['exact_tdb_control']['orientation_swapped'] = True
        links = merge(stage(r),card=turned,points=[s[::-1] for s in SETS])[0]['links']
        self.assertTrue(links['papi:id1']['swapped'])

    def test_files_change_only_after_the_agreed_bytes_pass(self):
        with tempfile.TemporaryDirectory() as d:
            root,out = Path(d,'elite'),Path(d,'papi')
            root.mkdir()
            for name,data in (('official',{CARD[0]:CARD}),('points',{CARD[0]:[a+b for a,b in SETS]}),
                              ('margins',{CARD[0]:[a-b for a,b in SETS]})):
                (root/(name+'.json')).write_text(json.dumps(data))
            kept = {p.name:p.read_bytes() for p in root.iterdir()}
            path = Path(d,'stage.json')
            path.write_text(json.dumps(stage(row())))
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            with self.assertRaises(ValueError):
                papi.update(path,'0'*64,root,out)
            self.assertFalse(out.exists())
            with mock.patch.object(papi,'save',side_effect=OSError),self.assertRaises(OSError):
                papi.update(path,sha,root,out)
            self.assertFalse((out/'layer.json').exists())
            with (out/'layer.lock').open('w') as held:
                fcntl.flock(held,fcntl.LOCK_EX)
                with self.assertRaises(BlockingIOError):
                    papi.update(path,sha,root,out)
            self.assertEqual(papi.update(path,sha,root,out)['quotes'],1)
            stored = (out/'layer.json').read_bytes()
            self.assertEqual(sum(papi.update(path,sha,root,out).values()),0)
            self.assertEqual((out/'layer.json').read_bytes(),stored)
            source = json.loads(stored)['sources'][sha]
            self.assertEqual((source['archive_commit'],source['pinned_tdb_state'],source['source_hashes']),('c','t',{'raw':'h'}))
            self.assertEqual({p.name:p.read_bytes() for p in root.iterdir()},kept)


    def test_official_points_must_be_whole_and_possible(self):
        self.assertEqual(papi.set_points([30,17],[-2,5]),[[14,16],[11,6]])
        for totals,margins in (([35,19],[-2,4]),([2],[4]),([34],[-2,4]),([34.0],[-2]),(None,None)):
            self.assertIsNone(papi.set_points(totals,margins))


if __name__=='__main__':
    unittest.main()
