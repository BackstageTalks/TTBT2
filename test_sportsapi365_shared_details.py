import copy
import datetime as dt
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch,Mock
from contextlib import redirect_stdout
import sportsapi365_history as h
import sportsapi365_shared_quota as q
import sportsapi365_details_pilot as d
import sportsapi365_details_stats as s
import test_sportsapi365_bulk as bulk

NOW=bulk.NOW
ALIAS=bulk.ALIAS
KEY=bulk.KEY
ROOT=bulk.STATE
POINTS=[[11,9],[12,10],[11,7]]
DAY=dt.date(2026,10,17)
MID=12345
def candidate(mid=MID):
    return dict(provider_id=mid,canonical_id="official-elite-archive:"+str(mid),
                provider_tournament_id=57948020,day=str(DAY),exact_match=True,
                points=copy.deepcopy(POINTS),source_row_sha256="b"*64,source_page_sha256="c"*64)
def body(points=POINTS):
    def accuracy(key,w,t):
        return {"key":key,"homeValue":w[0],"awayValue":w[1],"homeTotal":t[0],"awayTotal":t[1],
                "homePercentage":round(100*w[0]/t[0],1),"awayPercentage":round(100*w[1]/t[1],1)}
    def group(period,z):
        return {"period":period,"groups":[{"statisticsItems":[accuracy(s.SERVE,z[:2],z[2:4]),
                  accuracy(s.RETURN,z[4:6],z[6:])]}]}
    sets=[];out=[]
    for period,(a,b) in zip(s.PERIODS,points):
        n=a+b;st=[n//2,n-n//2]
        sw0=max(0,a-st[1]);rw0=a-sw0;sw1=st[1]-rw0;rw1=st[0]-sw0
        row=[sw0,sw1,*st,rw0,rw1,*st[::-1]]
        sets.append(row);out.append(group(period,row))
    out.append(group("ALL",list(map(sum,zip(*sets)))))
    return {"statistics":out,"inconsistencies":[],"unusableFields":[],"recalculated":[]}
def proof(**kw):
    return q.account_proof(bulk.evidence(**kw),ALIAS,KEY,NOW)

class SharedDetails(unittest.TestCase):
    def test_exact_scope_default_off(self):
        env=bulk.env(TTBT_MATCHSTAT_DETAILS_SHARED_ENABLED="on",OWNER_APPROVAL=d.APPROVAL,
                     MATCHSTAT_MANIFEST_SHA256="d"*64)
        self.assertEqual(d.scope(env)[:2],(ALIAS,KEY))
        for kw in (dict(TTBT_MATCHSTAT_DETAILS_SHARED_ENABLED="off"),dict(TTBT_SPORTSAPI365_DETAILS_ENABLED="on"),
                   dict(APPROVED_MAIN_SHA="a"*39),dict(OWNER_APPROVAL="bad"),dict(MATCHSTAT_MANIFEST_SHA256="x")):
            with self.assertRaises(h.Stop):d.scope(dict(env,**kw))
    def test_dry_entrypoint(self):
        with patch.object(d,"transport") as f,redirect_stdout(io.StringIO()) as out:
            self.assertEqual(d.main(["--max-calls","30"]),0)
            f.assert_not_called()
            self.assertEqual(json.loads(out.getvalue())["provider_calls"],0)
    def test_source_row_binding_exact(self):
        row=dict(match_id=MID,tournament_id=57948020,status="finished",points=POINTS,canonical_ready=False,home_id=1,away_id=2)
        artifact={"rows":[row]}
        c=candidate();c.update(source_row_sha256=h.digest(row),source_page_sha256=h.digest(artifact))
        inv=Mock(pages={("elite",DAY,1):artifact},quarantine=set())
        with patch.object(h,"Inventory",return_value=inv):
            self.assertEqual(d.verified_source_pool(ROOT,[c],NOW.date()),[c])
            for bad in (dict(c,source_row_sha256="a"*64),dict(c,points=[[11,8],[12,10],[11,7]])):
                with self.assertRaises(h.Stop):d.verified_source_pool(ROOT,[bad],NOW.date())
        inv.quarantine={MID}
        with patch.object(h,"Inventory",return_value=inv):
            with self.assertRaises(h.Stop):d.verified_source_pool(ROOT,[c],NOW.date())
    def test_one_detail_three_writes_and_valid_values(self):
        writer=Mock()
        def fetch(mid,key):
            self.assertEqual(mid,MID);self.assertEqual(key,KEY)
            self.assertEqual(writer.write.call_count,1)
            self.assertIn("claims",str(writer.write.call_args.args[0]))
            return body(),"a"*64,bulk.headers()
        with patch.object(Path,"exists",return_value=False),patch.object(Path,"glob",return_value=[]):
            result=d.collect(ROOT,writer,[candidate()],ALIAS,KEY,proof(),bulk.RUN,1,clock=lambda:NOW,fetch=fetch)
        self.assertEqual(result["attempted"],1)
        self.assertEqual(result["counts"]["new_independent_set_counts"],6)
        paths=[x.args[0] for x in writer.write.call_args_list]
        self.assertIn("claims",str(paths[0]));self.assertEqual(paths[1],q.detail_path(MID));self.assertIn("results",str(paths[2]))
        evidence=writer.write.call_args_list[1].args[1]
        self.assertEqual(len(evidence["set_counts"]),3);self.assertFalse(evidence["canonical_ready"])
        self.assertEqual(writer.write.call_args_list[2].args[1]["artifact_sha256"],h.digest(evidence))
    def test_incomplete_or_flagged_statistics_never_accepted(self):
        bad=body();bad["inconsistencies"]=[{"hidden":"not stored"}]
        writer=Mock()
        with patch.object(Path,"exists",return_value=False),patch.object(Path,"glob",return_value=[]):
            result=d.collect(ROOT,writer,[candidate()],ALIAS,KEY,proof(),bulk.RUN,1,clock=lambda:NOW,
                             fetch=lambda *a:(bad,"a"*64,bulk.headers()))
        self.assertEqual(result["counts"],{"rejected_provider_flagged_inconsistency":1})
        evidence=writer.write.call_args_list[1].args[1]
        self.assertEqual(evidence["set_counts"],[]);self.assertNotIn("hidden",json.dumps(evidence))
    def test_failed_claim_or_quota_no_second_request(self):
        writer=Mock();writer.write.side_effect=h.Stop("private_state_advanced");f=Mock()
        with patch.object(Path,"exists",return_value=False),patch.object(Path,"glob",return_value=[]):
            with self.assertRaises(h.Stop):d.collect(ROOT,writer,[candidate()],ALIAS,KEY,proof(),bulk.RUN,1,clock=lambda:NOW,fetch=f)
        f.assert_not_called()
        writer=Mock();f=Mock(return_value=(body(),"a"*64,{}))
        with patch.object(Path,"exists",return_value=False),patch.object(Path,"glob",return_value=[]):
            with self.assertRaises(h.Stop):d.collect(ROOT,writer,[candidate(),candidate(MID+1)],ALIAS,KEY,proof(),bulk.RUN,2,clock=lambda:NOW,fetch=f)
        self.assertEqual(f.call_count,1);self.assertEqual(writer.write.call_count,1)
    def prior_detail(self,c= None,left=46,gateway=997,run="111",ordinal=1):
        c=c or candidate()
        leaf=Path(run)/f"{ordinal:03}.json"
        path=ROOT/q.SHARED/"claims"/leaf
        claim=dict(schema="matchstat-shared-quota-v1",kind="detail",alias=ALIAS,credential_identity=q.fp(KEY),
                   account_binding_sha256="b"*64,request_reset_utc=bulk.evidence()["request_reset_utc"],
                   gateway_free_reset_utc=bulk.evidence()["gateway_free_reset_utc"],provider_id=c["provider_id"],
                   candidate_sha256=s.sha(c))
        evidence=d.detail_evidence(c,claim,body(),"a"*64)
        result=dict(schema="matchstat-shared-quota-v1",kind="detail",receipt_sha256=h.digest(claim),
                    raw_body_sha256="a"*64,artifact_sha256=h.digest(evidence),
                    quota=dict(limit=50,remaining=left,gateway_free_limit=1000,gateway_free_remaining=gateway,
                               observed_utc=(NOW-dt.timedelta(seconds=1)).isoformat()))
        return path,{path.relative_to(ROOT):claim,q.SHARED/"results"/leaf:result,q.detail_path(c["provider_id"]):evidence}
    def test_page_and_detail_share_hard50(self):
        paths,obj=bulk.Bulk().prior_claims(25,left=30,gateway=40)
        for i in range(25):
            path,more=self.prior_detail(candidate(MID+i),left=30,gateway=40,ordinal=i+1)
            paths.append(path);obj.update(more)
        writer=Mock()
        with patch.object(Path,"exists",return_value=False),patch.object(Path,"glob",return_value=paths),patch.object(Path,"is_file",return_value=True),patch.object(Path,"is_symlink",return_value=False),patch.object(h,"file_obj",side_effect=lambda root,path:obj[path]):
            ledger=q.Ledger(ROOT,writer,proof(request_remaining=50),bulk.RUN,lambda:NOW)
            self.assertEqual(ledger.remaining,0);self.assertEqual(ledger.gateway,40)
            self.assertEqual(len(ledger.detail_claimed),25)
            with self.assertRaises(h.Stop):ledger.reserve("ttcup",bulk.DAY,1)
            with self.assertRaises(h.Stop):ledger.reserve_detail(98765,"a"*64)
        writer.write.assert_not_called()
    def test_page_then_detail_and_detail_then_page_same_window(self):
        paths,obj=bulk.Bulk().prior_claims(1,left=2,gateway=10)
        det,more=self.prior_detail(left=1,gateway=9);paths.append(det);obj.update(more)
        writer=Mock()
        with patch.object(Path,"exists",return_value=False),patch.object(Path,"glob",return_value=paths),patch.object(Path,"is_file",return_value=True),patch.object(Path,"is_symlink",return_value=False),patch.object(h,"file_obj",side_effect=lambda root,path:obj[path]):
            ledger=q.Ledger(ROOT,writer,proof(request_remaining=50),bulk.RUN,lambda:NOW)
            self.assertEqual((ledger.remaining,ledger.gateway),(1,9))
            with self.assertRaises(h.Stop):ledger.reserve_detail(MID,"a"*64)
            leaf,claim=ledger.reserve("ttcup",bulk.DAY,2)
            with self.assertRaises(h.Stop):ledger.reserve_detail(MID+1,"a"*64)
            ledger.observe(leaf,claim,bulk.headers(0,8),"a"*64)
            self.assertEqual(ledger.remaining,0)
    def test_detail_evidence_missing_or_mutated_blocks_history(self):
        path,obj=self.prior_detail()
        for missing in (True,False):
            if not missing:obj[q.detail_path(MID)]["set_counts"]=[]
            with patch.object(Path,"exists",return_value=False),patch.object(Path,"glob",return_value=[path]),patch.object(Path,"is_file",lambda p: not missing or "/results/" in str(p)),patch.object(Path,"is_symlink",return_value=False),patch.object(h,"file_obj",side_effect=lambda root,path:obj[path]):
                with self.assertRaisesRegex(h.Stop,"shared_detail_unconfirmed"):
                    q.Ledger(ROOT,Mock(),proof(),bulk.RUN,lambda:NOW)
    def test_pending_detail_blocks_all_and_failed_artifact_not_released(self):
        path,obj=self.prior_detail();writer=Mock()
        with patch.object(Path,"exists",return_value=False),patch.object(Path,"glob",return_value=[path]),patch.object(Path,"is_file",return_value=False),patch.object(h,"file_obj",side_effect=lambda root,path:obj[path]):
            with self.assertRaisesRegex(h.Stop,"shared_pending_reservation"):q.Ledger(ROOT,writer,proof(),bulk.RUN,lambda:NOW)
        writer=Mock();writer.write.side_effect=[None,h.Stop("private_state_advanced")]
        with patch.object(Path,"exists",return_value=False),patch.object(Path,"glob",return_value=[]):
            ledger=q.Ledger(ROOT,writer,proof(),bulk.RUN,lambda:NOW)
            leaf,claim=ledger.reserve_detail(MID,s.sha(candidate()))
            with self.assertRaises(h.Stop):ledger.observe_detail(leaf,claim,bulk.headers(),"a"*64,d.detail_evidence(candidate(),claim,body(),"a"*64))
            with self.assertRaises(h.Stop):ledger.reserve("ttcup",bulk.DAY,1)
    def test_global_feasibility_cap_not_per_run_or_alias(self):
        paths=[];obj={}
        for i in range(30):
            path,more=self.prior_detail(candidate(MID+i),left=20,gateway=100,ordinal=i+1)
            paths.append(path);obj.update(more)
        f=Mock();writer=Mock()
        with patch.object(Path,"exists",return_value=False),patch.object(Path,"glob",return_value=paths),patch.object(Path,"is_file",return_value=True),patch.object(Path,"is_symlink",return_value=False),patch.object(h,"file_obj",side_effect=lambda root,path:obj[path]):
            result=d.collect(ROOT,writer,[candidate(MID+30)],ALIAS,KEY,proof(request_remaining=50),bulk.RUN,30,clock=lambda:NOW,fetch=f)
        self.assertEqual(result["state"],"pilot_cap_complete");self.assertEqual(result["attempted"],0)
        f.assert_not_called();writer.write.assert_not_called()
    def test_legacy_old_pending_claim_blocks(self):
        day=dt.date(2026,12,31);rel=h.receipt_path(day,"elite",DAY,1)
        claim=dict(schema=h.SCHEMA,utc_day=str(day),league="elite",day=str(DAY),page=1)
        with patch.object(Path,"glob",return_value=[ROOT/rel]),patch.object(Path,"is_file",return_value=False),patch.object(h,"file_obj",return_value=claim):
            with self.assertRaisesRegex(h.Stop,"legacy_history_claim_unreconciled"):q.verify_legacy_history(ROOT)
    def test_workflow_same_concurrency_and_no_old_flag(self):
        wf=Path(".github/workflows/sportsapi365-details-pilot.yml").read_text()
        self.assertIn("group: ttbt-sportsapi365-history",wf)
        self.assertIn("vars.TTBT_MATCHSTAT_DETAILS_SHARED_ENABLED == 'on'",wf)
        self.assertIn("vars.TTBT_SPORTSAPI365_DETAILS_ENABLED != 'on'",wf)
        self.assertIn("inputs.approved_main_sha == github.sha",wf)
        self.assertIn(d.APPROVAL,wf)

if __name__=="__main__":unittest.main()
