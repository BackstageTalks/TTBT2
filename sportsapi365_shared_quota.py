"""Shared typed request-window quota ledger for Matchstat TT history and detail research."""
import datetime as dt
import hashlib
import re
from pathlib import Path
import sportsapi365_history as h

SHARED = h.PREFIX/"shared-quota/v1"
DETAIL = h.PREFIX/"detail-pilot/v1/reservations" # old independent #27 claims, never silently migrate
DETAIL_EVIDENCE = SHARED/"detail-evidence"
FREE = "x-ratelimit-rapid-free-plans-hard-limit-"
FREE_VARIANT = "x-rate-limit-rapid-free-plans-hard-limit-"
UTC=h.UTC


def require(ok,reason):
    if not ok: raise h.Stop(reason)


def ts(value):
    try:
        x=dt.datetime.fromisoformat(value.replace("Z","+00:00"))
        if x.utcoffset() is None: raise ValueError()
        return x.astimezone(UTC)
    except (ValueError,TypeError,AttributeError,OverflowError):
        raise h.Stop("invalid_provider_time") from None


def fp(key):
    return hashlib.sha256(("ttbt-365-history-v1\0"+key).encode()).hexdigest()


def legacy_allowed(root):
    """Old history/coverage/detail paths cannot spend quota after shared reservation.

    No day reset bypass. A detail collector must use this guard or implement
    this same ledger before any activation; old detail reservations also bar bulk.
    """
    root=Path(root)
    marker=root/SHARED/"claims"
    return root.is_dir() and not root.is_symlink() and not marker.exists() and not marker.is_symlink() and not (root/DETAIL).exists() and not (root/DETAIL).is_symlink()


def header(headers,name):
    values=headers.get_all(name,[]) if hasattr(headers,"get_all") else [
        v for k,v in headers.items() if isinstance(k,str) and k.casefold()==name]
    require(len(values)==1 and isinstance(values[0],str) and re.fullmatch(r"[0-9]{1,10}",values[0]),"missing_quota_header")
    return int(values[0])


def gateway_header(headers,suffix):
    """Both known gateway spellings, only if unambiguous and consistent."""
    present=[]
    for prefix in (FREE,FREE_VARIANT):
        name=prefix+suffix
        values=headers.get_all(name,[]) if hasattr(headers,"get_all") else [
            v for k,v in headers.items() if isinstance(k,str) and k.casefold()==name]
        if values:
            require(len(values)==1,"ambiguous_gateway_quota_header")
            present.append(header(headers,name))
    require(present and len(set(present))==1,"missing_or_conflicting_gateway_header")
    return present[0]


def account_proof(p, alias, key, at):
    require(alias in h.KEYS and isinstance(key,str) and bool(key) and type(p) is dict and p.get("schema")=="verified-provider-proof-v1"
            and p.get("host")==h.HOST and p.get("alias")==alias and p.get("credential_identity")==fp(key),
            "provider_binding_unproven")
    for field in ("provider_account_verified","free_no_overage","hard_request_stop",
                  "no_bandwidth_overage","plan_no_other_billable_quota","shared_usage_verified"):
        require(p.get(field) is True,"free_entitlement_unproven")
    binding=p.get("account_binding_sha256")
    require(isinstance(binding,str) and bool(re.fullmatch("[a-f0-9]{64}",binding)),"provider_binding_unproven")
    observed,reset,gateway=map(ts,(p.get("observed_utc"),p.get("request_reset_utc"),p.get("gateway_free_reset_utc")))
    require(observed<=at and at-observed<=dt.timedelta(minutes=3)
            and at+dt.timedelta(seconds=60)<min(reset,gateway)
            and reset-observed<=dt.timedelta(days=1,minutes=2),"stale_provider_proof")
    limit,left,mcap,mleft=[p.get(k) for k in ("request_limit","request_remaining","gateway_free_limit","gateway_free_remaining")]
    require(all(type(v)is int for v in (limit,left,mcap,mleft)) and limit==h.CAP and 0<left<=limit
            and 0<mleft<=mcap,"free_balance_unproven")
    return dict(alias=alias,identity=fp(key),binding=binding,observed=observed,reset=reset,
                gateway_free_reset=gateway,remaining=left,gateway_free_limit=mcap,gateway_free_remaining=mleft)


def provider_headers(hd,at,proof,remaining,gateway):
    cap,left,seconds=(header(hd,"x-ratelimit-requests-"+s) for s in ("limit","remaining","reset"))
    mcap,mleft,mseconds=(gateway_header(hd,s) for s in ("limit","remaining","reset"))
    require(cap==h.CAP and 0<=left<remaining and 0<seconds<=86400 and mcap==proof["gateway_free_limit"]
            and 0<=mleft<gateway and mseconds>0,"unexpected_quota_header")
    require(abs((at+dt.timedelta(seconds=seconds)-proof["reset"]).total_seconds())<=120
            and abs((at+dt.timedelta(seconds=mseconds)-proof["gateway_free_reset"]).total_seconds())<=120
            and at<min(proof["reset"],proof["gateway_free_reset"]),"provider_window_changed")
    return {"remaining":left,"gateway_free_remaining":mleft,"observed_utc":at.isoformat(),
            "limit":cap,"gateway_free_limit":mcap,"reset_seconds":seconds,"gateway_free_reset_seconds":mseconds}


class Ledger:
    def __init__(self,root,writer,proof,run,clock=h.now):
        self.root,self.writer,self.proof,self.run,self.clock=Path(root),writer,proof,run,clock
        require(isinstance(run,str) and bool(re.fullmatch(r"[0-9]{1,30}",run)),"invalid_run_id")
        # No unaccounted separate detail path. Its draft stays OFF until common gate integrated.
        require(not (self.root/DETAIL).exists(),"detail_usage_unreconciled")
        self.remaining,self.gateway=proof["remaining"],proof["gateway_free_remaining"]
        self.latest=proof["observed"]
        self.ordinal=0
        self.detail_claimed=set()
        self.inflight=None
        n=0
        for path in sorted((self.root/SHARED/"claims").glob("*/*.json")):
            claim=h.file_obj(self.root,path.relative_to(self.root))
            require(claim.get("schema")=="matchstat-shared-quota-v1","shared_claim_corrupt")
            rel=path.relative_to(self.root/SHARED/"claims")
            expected=SHARED/"results"/rel
            require((self.root/expected).is_file(),"shared_pending_reservation")
            result=h.file_obj(self.root,expected)
            require(result.get("receipt_sha256")==h.digest(claim) and result.get("schema")=="matchstat-shared-quota-v1",
                    "shared_claim_corrupt")
            q=result.get("quota")
            require(isinstance(q,dict) and q.get("limit")==h.CAP and type(q.get("remaining")) is int
                    and 0<=q["remaining"]<h.CAP and type(q.get("gateway_free_limit")) is int
                    and type(q.get("gateway_free_remaining")) is int and 0<=q["gateway_free_remaining"]<q["gateway_free_limit"],
                    "shared_claim_corrupt")
            # A response receipt alone isn't proof that its source artifact was durably persisted.
            kind=claim.get("kind","history") # backwards-compatible existing #48 page claims
            require(kind in ("history","detail") and result.get("kind","history")==kind,"shared_claim_kind_invalid")
            if kind=="history":
                page=h.page_path(claim["league"],h.parse_day(claim["day"]),claim["page"])
                require((self.root/page).is_file(),"shared_page_unconfirmed")
                stored=h.file_obj(self.root,page)
                require(stored.get("raw_body_sha256")==result.get("raw_body_sha256"),"shared_page_unconfirmed")
            else:
                mid=claim.get("provider_id")
                require(type(mid)is int and 0<mid<10**12 and mid not in self.detail_claimed,"duplicate_or_invalid_detail_claim")
                require(isinstance(claim.get("candidate_sha256"),str) and re.fullmatch("[a-f0-9]{64}",claim["candidate_sha256"]),"detail_candidate_digest_invalid")
                evidence=detail_path(mid)
                require((self.root/evidence).is_file() and not (self.root/evidence).is_symlink(),"shared_detail_unconfirmed")
                stored=h.file_obj(self.root,evidence)
                require(stored.get("schema")=="matchstat-shared-detail-v1" and stored.get("provider_id")==mid
                        and stored.get("candidate_sha256")==claim["candidate_sha256"]
                        and stored.get("receipt_sha256")==h.digest(claim)
                        and stored.get("raw_body_sha256")==result.get("raw_body_sha256")
                        and result.get("artifact_sha256")==h.digest(stored)
                        and stored.get("canonical_ready") is False,"shared_detail_unconfirmed")
                self.detail_claimed.add(mid)
            alias,identity,binding=claim["alias"],claim["credential_identity"],claim["account_binding_sha256"]
            seen=ts(result["quota"]["observed_utc"])
            # This gateway cap may cover more than one subscription. Keep the
            # conservative lower bound across every claim in the same gateway window.
            gateway_reset=ts(claim["gateway_free_reset_utc"])
            if abs((gateway_reset-proof["gateway_free_reset"]).total_seconds())<=120:
                require(seen<=proof["observed"] and q["gateway_free_limit"]==proof["gateway_free_limit"],"proof_predates_or_conflicts_shared_usage")
                self.gateway=min(self.gateway,q["gateway_free_remaining"])
            elif self.clock()<gateway_reset or proof["observed"]<gateway_reset:
                raise h.Stop("gateway_window_unconfirmed")
            matching=binding==proof["binding"] or identity==proof["identity"] or alias==proof["alias"]
            if matching:
                require((alias,identity,binding)==(proof["alias"],proof["identity"],proof["binding"]),
                        "account_alias_binding_changed")
                reset=ts(claim["request_reset_utc"])
                if abs((reset-proof["reset"]).total_seconds())<=120:
                    require(seen<=proof["observed"],"proof_predates_shared_usage")
                    self.remaining=min(self.remaining,result["quota"]["remaining"])
                    n+=1
                elif self.clock()<reset or proof["observed"]<reset:
                    raise h.Stop("provider_window_unconfirmed")
        self.remaining=min(self.remaining,h.CAP-n)

    def reserve(self,league,day,page):
        return self._reserve({"kind":"history","league":league,"day":day.isoformat(),"page":page})

    def reserve_detail(self,mid,candidate_sha):
        require(type(mid)is int and 0<mid<10**12 and mid not in self.detail_claimed and
                isinstance(candidate_sha,str) and re.fullmatch("[a-f0-9]{64}",candidate_sha),"detail_already_claimed_or_invalid")
        leaf, claim=self._reserve({"kind":"detail","provider_id":mid,"candidate_sha256":candidate_sha})
        self.detail_claimed.add(mid)
        return leaf,claim

    def _reserve(self,fields):
        before=self.clock()
        require(self.inflight is None and 0<self.remaining<=h.CAP and self.gateway>0 and before>=self.latest
                and before-self.latest<=dt.timedelta(minutes=5)
                and before+dt.timedelta(seconds=60)<min(self.proof["reset"],self.proof["gateway_free_reset"]),"shared_budget_stop")
        self.ordinal+=1
        leaf=Path(self.run)/f"{self.ordinal:03}.json"
        p=self.proof
        claim={"schema":"matchstat-shared-quota-v1","alias":p["alias"],"credential_identity":p["identity"],
               "account_binding_sha256":p["binding"],"reserved_utc":before.isoformat(),
               "request_reset_utc":p["reset"].isoformat(),"gateway_free_reset_utc":p["gateway_free_reset"].isoformat(),
               "remaining_before":self.remaining,"gateway_free_remaining_before":self.gateway,**fields}
        self.writer.write(SHARED/"claims"/leaf,claim)
        self.inflight=(leaf,h.digest(claim))
        after=self.clock()
        require(after-before<=dt.timedelta(minutes=2) and
                after+dt.timedelta(seconds=60)<min(p["reset"],p["gateway_free_reset"]),"shared_reservation_expired")
        return leaf,claim

    def observe(self,leaf,claim,headers,raw_sha):
        require(claim.get("kind","history")=="history","shared_claim_kind_invalid")
        return self._observe(leaf,claim,headers,raw_sha)

    def observe_detail(self,leaf,claim,headers,raw_sha,evidence):
        require(claim.get("kind")=="detail" and isinstance(evidence,dict) and
                evidence.get("schema")=="matchstat-shared-detail-v1" and evidence.get("canonical_ready") is False and
                evidence.get("provider_id")==claim["provider_id"] and evidence.get("candidate_sha256")==claim["candidate_sha256"] and
                evidence.get("receipt_sha256")==h.digest(claim) and evidence.get("raw_body_sha256")==raw_sha,"detail_evidence_invalid")
        return self._observe(leaf,claim,headers,raw_sha,evidence)

    def _observe(self,leaf,claim,headers,raw_sha,evidence=None):
        require(self.inflight==(leaf,h.digest(claim)) and isinstance(raw_sha,str) and re.fullmatch("[a-f0-9]{64}",raw_sha),"shared_inflight_mismatch")
        at=self.clock()
        quota=provider_headers(headers,at,self.proof,self.remaining,self.gateway)
        result={"schema":"matchstat-shared-quota-v1","kind":claim.get("kind","history"),
                "receipt_sha256":h.digest(claim),"raw_body_sha256":raw_sha,"quota":quota}
        if evidence is not None:
            self.writer.write(detail_path(claim["provider_id"]),evidence)
            result["artifact_sha256"]=h.digest(evidence)
        self.writer.write(SHARED/"results"/leaf,result)
        self.inflight=None
        self.remaining,self.gateway,self.latest=quota["remaining"],quota["gateway_free_remaining"],at
        return quota["remaining"]


def detail_path(mid):
    require(type(mid)is int and 0<mid<10**12,"invalid_native_detail_id")
    return DETAIL_EVIDENCE/(str(mid)+".json")


def verify_legacy_history(root):
    """Old page reservations (including crashes yesterday) cannot be skipped at UTC midnight."""
    root=Path(root)
    for path in (root/h.PREFIX/"reservations").glob("*/*/*/page-*.json"):
        claim=h.file_obj(root,path.relative_to(root))
        league, day, page = claim["league"], h.parse_day(claim["day"]), claim["page"]
        expected=h.receipt_path(h.parse_day(claim["utc_day"]),league,day,page)
        require(path.relative_to(root)==expected and claim.get("schema")==h.SCHEMA,"legacy_history_claim_unreconciled")
        artifact=h.page_path(league,day,page)
        require((root/artifact).is_file() and not (root/artifact).is_symlink(),"legacy_history_claim_unreconciled")
        stored=h.file_obj(root,artifact)
        require(stored.get("receipt_path")==str(expected) and stored.get("receipt_sha256")==h.digest(claim)
                and stored.get("raw_body_sha256") and stored.get("remaining") is not None,"legacy_history_claim_unreconciled")

def main():
    import sys
    try:
        return int(len(sys.argv)!=2 or not legacy_allowed(Path(sys.argv[1])))
    except (OSError,ValueError):
        return 1


if __name__=="__main__":
    raise SystemExit(main())
