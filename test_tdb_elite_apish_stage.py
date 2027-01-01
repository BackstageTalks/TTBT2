import copy
import gzip
import json
import hashlib
import unittest
from unittest.mock import patch
from pathlib import Path
import zlib
import ttbt_stage_elite_apish as m

def row(i=1,day="2026-01-01",p=None,ids=None):
    return [i,day+"T10:00:00+00:00","Example One","Example Two","TT Elite Series Poland","finished",
            [3,0],[[11,8],[12,10],[11,7]] if p is None else p,[101,102] if ids is None else ids]
def fixture(rows,expected):
    decoded=json.dumps(rows).encode();raw=gzip.compress(decoded,mtime=0)
    return raw,dict(day="2026-01-01",git_blob=m.blob(raw),crc32=zlib.crc32(decoded),raw_rows=len(rows),path="elite/apish/days/2026-01-01.json.gz",expected=expected)
class Stage(unittest.TestCase):
    def test_strict_points_ids_and_utc(self):
        rows=[row(),row(2,ids=[None,None]),row(3,p=[]),row(4,ids=[None,None],p=[]),row(5,day="2026-01-02")]
        raw,src=fixture(rows,dict(finals=4,legalNative=1,legalMissingIds=1,missingPointsNative=1,missingBoth=1))
        out,counts,seen=m.source_rows(raw,src)
        self.assertEqual(len(out),1);self.assertEqual(out[0]["source_player_ids"],["101","102"])
        self.assertFalse(out[0]["canonical_ready"]);self.assertEqual(len(seen),4)
    def test_duplicate_or_illegal_scope_fails_closed(self):
        raw,src=fixture([row(),row()],dict(finals=2,legalNative=2,legalMissingIds=0,missingPointsNative=0,missingBoth=0))
        with self.assertRaises(m.Stop):m.source_rows(raw,src)
        bad=row();bad[4]="Other Elite Series Poland"
        raw,src=fixture([bad],{})
        with self.assertRaises(m.Stop):m.source_rows(raw,src)
    def test_blob_crc_expected_counts(self):
        raw,src=fixture([row()],dict(finals=1,legalNative=1,legalMissingIds=0,missingPointsNative=0,missingBoth=0))
        for bad in (dict(src,git_blob="x"),dict(src,crc32=0),dict(src,raw_rows=2),dict(src,expected=dict(src["expected"],legalNative=0))):
            with self.assertRaises(m.Stop):m.source_rows(raw,bad)
    def test_exact_early_scope_manifest(self):
        obj=json.loads(m.MANIFEST.read_text())
        self.assertEqual(obj["expected"]["eligible"],50331);self.assertEqual(len(obj["sources"]),166)
        self.assertEqual((obj["sources"][0]["day"],obj["sources"][-1]["day"]),("2026-01-01","2026-06-15"))
        self.assertEqual(sum(r["expected"]["legalNative"] for r in obj["sources"]),50331)
        self.assertEqual(sum(r["expected"]["finals"] for r in obj["sources"]),50419)
        self.assertFalse(obj["canonical_write"])
    def test_manifest_digest_actual_approved_raw_and_canonical(self):
        raw=m.MANIFEST.read_bytes(); obj=json.loads(raw); p=m.manifest_provenance(raw,obj)
        self.assertEqual(p['manifest_sha256'],'2b6b99a592bc3186a62845fc38fa29980fd669e59f9a74e5bfa0f640c912f8b6')
        self.assertEqual(p['manifest_raw_bytes'],len(raw))
        self.assertEqual(p['manifest_canonical_sha256'],m.sha(m.canonical(obj)))
        self.assertEqual(p['manifest_canonical_bytes'],len(m.canonical(obj)))
        self.assertNotEqual(p['manifest_sha256'],p['manifest_canonical_sha256'])
        with self.assertRaisesRegex(m.Stop,'manifest_raw_object_mismatch'):
            m.manifest_provenance(raw,{**obj,'schema':'different'})
    def test_approval_scope(self):
        env=dict(GITHUB_REPOSITORY="BackstageTalks/TTBT2",GITHUB_REF="refs/heads/main",GITHUB_EVENT_NAME="workflow_dispatch",
            GITHUB_RUN_ATTEMPT="1",SPORT_SPLIT_ENABLED="on",DATA_REPO="BackstageTalks/TTBT",TTBT_ELITE_APISH_STAGE_ENABLED="on",
            OWNER_APPROVAL=m.APPROVAL,APPROVED_MAIN_SHA="a"*40,GITHUB_SHA="a"*40,APPROVED_MANIFEST_SHA256="b"*64)
        m.guard(env,"b"*64)
        for kw in (dict(TTBT_ELITE_APISH_STAGE_ENABLED="off"),dict(OWNER_APPROVAL="bad"),dict(APPROVED_MAIN_SHA="a"*39),dict(APPROVED_MANIFEST_SHA256="c"*64)):
            with self.assertRaises(m.Stop):m.guard(dict(env,**kw),"b"*64)
    def test_no_overlap_early_official_blocks(self):
        enr=gzip.compress(json.dumps({"cards":{}}).encode())
        official=json.dumps({"official-id":row()}).encode()
        with patch.object(m,"safe_read",side_effect=[enr,official,json.dumps({"cards":{}}).encode()]):
            with self.assertRaisesRegex(m.Stop,"existing_official_date_overlap"):m.no_overlap(Path("state"),{"enriched_gzip_sha256":m.sha(enr)})
    def test_wrong_points_no_fill(self):
        for p in ([[11,10],[11,8],[11,7]],[[11,8],[11,8],[11,8],[11,8]],[[11,8],[11,8],[8,11]]):
            self.assertFalse(m.legal([3,0],p))
    def test_workflow_private_two_files_no_api(self):
        wf=Path(".github/workflows/tdb-elite-apish-stage.yml").read_text()
        self.assertIn("vars.TTBT_ELITE_APISH_STAGE_ENABLED == 'on'",wf)
        self.assertIn("inputs.approved_main_sha == github.sha",wf)
        self.assertIn("git add -- \"$folder/matches.json.gz\" \"$folder/manifest.json\"",wf)
        self.assertNotIn("RAPIDAPI_KEY",wf)

if __name__=="__main__":unittest.main()
