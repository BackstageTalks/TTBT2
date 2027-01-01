import copy,gzip,json,os,unittest
from pathlib import Path
from unittest.mock import patch
import ttbt_active_points as m

def fixture():
    cards={}
    for i in ("e1","e2"):
        cards[i]=[i,"2026-07-01T10:00:00+00:00","A","B",3,0,"TT Elite Series","final",
                  "official-elite:1","official-elite:"+("2" if i=="e1" else "3"),"2026-07-01T11:00:00+00:00"]
    score=[[11,8],[12,10],[11,7]]
    base={"source":"official-elite","cards":cards,"scores":{"e1":score}}
    out=copy.deepcopy(base);out["scores"]["e2"]=score
    return base,out
def raw(x):return json.dumps(x,sort_keys=True).encode()
def call(base,out,active=None):
    a=raw(base);b=raw(out);src=gzip.compress(b,mtime=0)
    return m._validate(a if active is None else active,src,m.sha(a),m.sha(src),m.sha(b),(2,1,2,1,3))
class StageTests(unittest.TestCase):
    def test_exact_null_only_and_replay(self):
        a,b=fixture();out,rep=call(a,b)
        self.assertEqual(out,raw(b));self.assertEqual(rep["added"],1)
        self.assertEqual(call(a,b,out)[1]["added"],0)
        self.assertEqual(a["scores"].keys(),{"e1"})
    def test_changed_active_rejected(self):
        a,b=fixture()
        with self.assertRaisesRegex(m.Stop,"active_base_pin_mismatch"):call(a,b,raw(a)+b"\n")
    def test_changed_existing_points_rejected(self):
        a,b=fixture();b["scores"]["e1"]=[[11,9],[12,10],[11,7]]
        with self.assertRaisesRegex(m.Stop,"existing_points_changed"):call(a,b)
    def test_changed_identity_or_ft_rejected(self):
        a,b=fixture();b["cards"]["e2"][8]="official-elite:4"
        with self.assertRaisesRegex(m.Stop,"card_identity_or_ft_changed"):call(a,b)
    def test_duplicate_identity_rejected(self):
        a,b=fixture();b["cards"]["e2"][9]="official-elite:2"
        with self.assertRaisesRegex(m.Stop,"duplicate_card_identity"):call(a,b)
    def test_illegal_points_and_duplicate_json_rejected(self):
        a,b=fixture();b["scores"]["e2"]=[[11,10],[12,10],[11,7]]
        with self.assertRaisesRegex(m.Stop,"invalid_points"):call(a,b)
        with self.assertRaisesRegex(m.Stop,"duplicate_json_key"):m.parse(b'{"source":"official-elite","source":"official-elite","cards":{},"scores":{}}')
    def test_source_and_output_pins(self):
        a,b=fixture();ar,br=raw(a),raw(b);src=gzip.compress(br,mtime=0)
        with self.assertRaisesRegex(m.Stop,"source_pin_mismatch"):m._validate(ar,src,m.sha(ar),"bad",m.sha(br),(2,1,2,1,3))
        with self.assertRaisesRegex(m.Stop,"output_pin_mismatch"):m._validate(ar,src,m.sha(ar),m.sha(src),"bad",(2,1,2,1,3))
    def test_default_off_and_exact_guard(self):
        with patch.object(Path,"read_bytes",side_effect=AssertionError("OFF cannot read")):self.assertEqual(m.main([]),0)
        env={"GITHUB_REPOSITORY":"BackstageTalks/TTBT2","GITHUB_REF":"refs/heads/main","GITHUB_EVENT_NAME":"workflow_dispatch",
             "GITHUB_RUN_ATTEMPT":"1","SPORT_SPLIT_ENABLED":"on","DATA_REPO":"BackstageTalks/TTBT","TTBT_ELITE_ACTIVE_POINTS_ENABLED":"on",
             "OWNER_APPROVAL":m.APPROVAL,"APPROVED_SOURCE_SHA256":m.SOURCE_SHA,"APPROVED_MAIN_SHA":"a"*40,"GITHUB_SHA":"a"*40}
        m.guard(env)
        with patch.dict(os.environ,dict(env,DATA_REPO="BackstageTalks/OtherPrivate"),clear=True),patch.object(Path,"read_bytes",side_effect=AssertionError("wrong repo cannot read")):
            self.assertEqual(m.main(["--preflight"]),2)
        with patch.dict(os.environ,env,clear=True),patch.object(Path,"read_bytes",side_effect=AssertionError("preflight cannot read")):
            self.assertEqual(m.main(["--preflight"]),0)
        for k in ("TTBT_ELITE_ACTIVE_POINTS_ENABLED","OWNER_APPROVAL","APPROVED_SOURCE_SHA256","APPROVED_MAIN_SHA","DATA_REPO"):
            with self.assertRaises(m.Stop):m.guard(dict(env,**{k:"wrong"}))
    def test_exact_private_single_path_workflow(self):
        s=Path(".github/workflows/elite-active-points.yml").read_text()
        self.assertIn("group: ttbt-fortuna-daily",s);self.assertIn("git add -- \"$target\"",s)
        self.assertIn("git diff --cached --name-only",s);self.assertIn("inputs.approved_main_sha == github.sha",s)
        self.assertLess(s.index('[[ "$DATA_REPO" == BackstageTalks/TTBT ]]'),s.index("SPORT_DATA_TOKEN:"))
        self.assertLess(s.index("ttbt_active_points.py --preflight"),s.index("bash scripts/read-state.sh"))
        self.assertNotIn("RAPIDAPI_KEY",s);self.assertNotIn("schedule:",s);self.assertNotIn("--force",s)
if __name__=="__main__":unittest.main()
