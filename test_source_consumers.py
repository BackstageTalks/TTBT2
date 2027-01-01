import datetime as dt
import unittest
from unittest.mock import patch
from pathlib import Path
import ttbt_source_consumers as C
import ttbt_source_queue as Q

AT=dt.datetime(2027,1,1,10,tzinfo=C.UTC)
def proof(source="mov",observed=AT,reset=None,remaining=None):
    cap,_,alias=C.CAPS[source]
    return dict(schema="tt-source-consumer-proof-v1",accounts={source:dict(alias=alias,fingerprint=C.fingerprint("key"),
        account_sha256="a"*64,remaining=cap if remaining is None else remaining,limit=cap,observed=observed.isoformat(),
        reset=(reset or (AT+dt.timedelta(days=1))).isoformat(),free_no_overage=True,
        all_billable_caps_verified=True,legacy_usage_reconciled=True,no_other_consumers=True)})
class Reservation(unittest.TestCase):
    def test_reservation_never_requires_provider_secret(self):
        _,r=C.reserve({},proof(),"mov",None,["2027-01-01"],AT,"1",0)
        self.assertEqual(r["fingerprint"],C.fingerprint("key"))
    def test_existing_used_and_pessimistic_claim(self):
        old,r=C.reserve({},proof(),"mov","key",["2026-12-31","2027-01-01"],AT,"1",9)
        self.assertEqual((r["before"],r["after"]),(9,11))
        with self.assertRaises(ValueError):
            C.reserve(old,proof(),"mov","key",["2027-01-01"],AT,"2",9)
        new,n=C.reserve(old,proof(),"mov","key",["2027-01-01"],AT+dt.timedelta(minutes=31),"2",9)
        self.assertEqual(n["after"],12)
    def test_limits_and_account_binding(self):
        for source in C.CAPS:
            limit,cap,_=C.CAPS[source]
            with self.assertRaises(ValueError):
                C.reserve({},proof(source),source,"bad",["2027-01-01"],AT,"1",0)
            with self.assertRaises(ValueError):
                C.reserve({},proof(source),source,"key",["2027-01-01"],AT,"1",cap)
            p=proof(source,remaining=limit-cap)
            with self.assertRaises(ValueError):
                C.reserve({},p,source,"key",["2027-01-01"],AT,"1",0)
    def test_freshness_and_no_guessed_reset(self):
        with self.assertRaises(ValueError):
            C.reserve({},proof(observed=AT-dt.timedelta(minutes=4)),"mov","key",["2027-01-01"],AT,"1",0)
        old,_=C.reserve({},proof(),"mov","key",["2027-01-01"],AT,"1",0)
        with self.assertRaises(ValueError):
            C.reserve(old,proof(reset=AT+dt.timedelta(days=2)),"mov","key",["2027-01-02"],AT+dt.timedelta(minutes=31),"2",0)
    def test_default_off_lease_and_failed_readback(self):
        self.assertIsNone(C.permit(Path("state"),"ttd","key","2027-01-01",{}))
        with self.assertRaises(ValueError):
            C.permit(Path("nonexistent"),"ttd","key","2027-01-01",{C.FLAG:"on","GITHUB_RUN_ID":"1"})
        old,r=C.reserve({},proof(),"mov","key",["2027-01-01"],AT,"1",0)
        with patch.object(Path,"is_file",return_value=True),patch.object(C,"load",side_effect=[r,old]):
            with self.assertRaises(ValueError):
                C.permit(Path("state"),"mov","key","2027-01-01",{C.FLAG:"on","GITHUB_RUN_ID":"1","GITHUB_RUN_ATTEMPT":"1"},lambda:AT)
    def test_no_second_attempt_same_run(self):
        old,_=C.reserve({},proof(),"mov","key",["2027-01-01"],AT,"1",0)
        with self.assertRaises(ValueError):
            C.reserve(old,proof(),"mov","key",["2026-12-31"],AT+dt.timedelta(minutes=31),"1",0)
class Queue(unittest.TestCase):
    def test_native_binding_exact_reversed(self):
        st="2027-01-01T10:00:00+00:00"
        p=dict(league="TT Cup",start=st,ids=["1","2"],fixture="10",score=None)
        row=[10,st,"x","y","TT Cup Czech Republic","notstarted",[],[],[2,1]]
        obj=Q.build({"fortuna:a":p},[],{}, {},{},[row],AT)
        self.assertFalse(obj["complete"])
        self.assertEqual(obj["picks"][0]["bindings"]["apish"]["sides"],[1,0])
        self.assertEqual(Q.build({"fortuna:a":p},[],{},{},{},[row,row],AT)["picks"][0]["bindings"],{})
        self.assertEqual(Q.build({"fortuna:a":dict(p,fixture=None)},[],{},{},{},[row],AT)["picks"][0]["bindings"],{})
    def test_elite_no_fake_native_bindings(self):
        st="2027-01-01T09:00:00+00:00"; uid="official-elite:1:2"
        p=dict(start=st,ids=["a","b"])
        c=[uid,st,"x","y",3,1,"TT Elite Series","final","a","b",st,"url"]
        obj=Q.build({},[{"picks":{uid:p}}],{}, {uid:c},{},[],AT)
        self.assertEqual(obj["picks"][0]["score"],[3,1])
        self.assertEqual(obj["picks"][0]["bindings"],{})
        self.assertFalse(obj["complete"])
if __name__=="__main__":
    unittest.main()
