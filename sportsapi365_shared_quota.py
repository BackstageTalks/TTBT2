"""One-way exclusion and immutable request-window quota ledger for Matchstat TT research."""
import datetime as dt
import hashlib
import re
from pathlib import Path
import sportsapi365_history as h

SHARED = h.PREFIX/"shared-quota/v1"
DETAIL = h.PREFIX/"detail-pilot/v1/reservations"
FREE = "x-rate-limit-rapid-free-plans-hard-limit-"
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
    return root.is_dir() and not root.is_symlink() and not marker.exists() and not marker.is_symlink()


def header(headers,name):
    values=headers.get_all(name,[]) if hasattr(headers,"get_all") else [
        v for k,v in headers.items() if isinstance(k,str) and k.casefold()==name]
    require(len(values)==1 and isinstance(values[0],str) and re.fullmatch(r"[0-9]{1,10}",values[0]),"missing_quota_header")
    return int(values[0])


def account_proof(p, alias, key, at):
    require(type(p) is dict and p.get("schema")=="verified-provider-proof-v1"
            and p.get("host")==h.HOST and p.get("alias")==alias and p.get("credential_identity")==fp(key),
            "provider_binding_unproven")
    for field in ("provider_account_verified","free_no_overage","hard_request_stop",
                  "no_bandwidth_overage","shared_usage_verified"):
        require(p.get(field) is True,"free_entitlement_unproven")
    binding=p.get("account_binding_sha256")
    require(isinstance(binding,str) and bool(re.fullmatch("[a-f0-9]{64}",binding)),"provider_binding_unproven")
    observed,reset,monthly=map(ts,(p.get("observed_utc"),p.get("request_reset_utc"),p.get("monthly_reset_utc")))
    require(observed<=at and at-observed<=dt.timedelta(minutes=3)
            and at+dt.timedelta(seconds=60)<min(reset,monthly)
            and reset-observed<=dt.timedelta(days=1,minutes=2),"stale_provider_proof")
    limit,left,mcap,mleft=[p.get(k) for k in ("request_limit","request_remaining","monthly_limit","monthly_remaining")]
    require(all(type(v)is int for v in (limit,left,mcap,mleft)) and limit==h.CAP and 0<left<=limit
            and 0<mleft<=mcap,"free_balance_unproven")
    return dict(alias=alias,identity=fp(key),binding=binding,observed=observed,reset=reset,
                monthly_reset=monthly,remaining=left,monthly_limit=mcap,monthly_remaining=mleft)


def provider_headers(hd,at,proof,remaining,monthly):
    cap,left,seconds=(header(hd,"x-ratelimit-requests-"+s) for s in ("limit","remaining","reset"))
    mcap,mleft,mseconds=(header(hd,FREE+s) for s in ("limit","remaining","reset"))
    require(cap==h.CAP and 0<=left<remaining and 0<seconds<=86400 and mcap==proof["monthly_limit"]
            and 0<=mleft<monthly and mseconds>0,"unexpected_quota_header")
    require(abs((at+dt.timedelta(seconds=seconds)-proof["reset"]).total_seconds())<=120
            and abs((at+dt.timedelta(seconds=mseconds)-proof["monthly_reset"]).total_seconds())<=120
            and at<min(proof["reset"],proof["monthly_reset"]),"provider_window_changed")
    return {"remaining":left,"monthly_remaining":mleft,"observed_utc":at.isoformat(),
            "limit":cap,"monthly_limit":mcap,"reset_seconds":seconds,"monthly_reset_seconds":mseconds}


class Ledger:
    def __init__(self,root,writer,proof,run,clock=h.now):
        self.root,self.writer,self.proof,self.run,self.clock=Path(root),writer,proof,run,clock
        require(isinstance(run,str) and bool(re.fullmatch(r"[0-9]{1,30}",run)),"invalid_run_id")
        # No unaccounted separate detail path. Its draft stays OFF until common gate integrated.
        require(not (self.root/DETAIL).exists(),"detail_usage_unreconciled")
        self.remaining,self.monthly=proof["remaining"],proof["monthly_remaining"]
        self.latest=proof["observed"]
        self.ordinal=0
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
                    and 0<=q["remaining"]<h.CAP and type(q.get("monthly_limit")) is int
                    and type(q.get("monthly_remaining")) is int and 0<=q["monthly_remaining"]<q["monthly_limit"],
                    "shared_claim_corrupt")
            # A response receipt alone isn't proof the historical page was durably persisted.
            page=h.page_path(claim["league"],h.parse_day(claim["day"]),claim["page"])
            require((self.root/page).is_file(),"shared_page_unconfirmed")
            stored=h.file_obj(self.root,page)
            require(stored.get("raw_body_sha256")==result.get("raw_body_sha256"),"shared_page_unconfirmed")
            alias,identity,binding=claim["alias"],claim["credential_identity"],claim["account_binding_sha256"]
            matching=binding==proof["binding"] or identity==proof["identity"] or alias==proof["alias"]
            if matching:
                require((alias,identity,binding)==(proof["alias"],proof["identity"],proof["binding"]),
                        "account_alias_binding_changed")
                reset=ts(claim["request_reset_utc"])
                seen=ts(result["quota"]["observed_utc"])
                if abs((reset-proof["reset"]).total_seconds())<=120:
                    require(seen<=proof["observed"],"proof_predates_shared_usage")
                    self.remaining=min(self.remaining,result["quota"]["remaining"])
                    n+=1
                elif self.clock()<reset or proof["observed"]<reset:
                    raise h.Stop("provider_window_unconfirmed")
                if abs((ts(claim["monthly_reset_utc"])-proof["monthly_reset"]).total_seconds())<=120:
                    require(seen<=proof["observed"],"proof_predates_shared_usage")
                    self.monthly=min(self.monthly,result["quota"]["monthly_remaining"])
        self.remaining=min(self.remaining,h.CAP-n)

    def reserve(self,league,day,page):
        before=self.clock()
        require(0<self.remaining<=h.CAP and self.monthly>0 and before>=self.latest
                and before-self.latest<=dt.timedelta(minutes=5)
                and before+dt.timedelta(seconds=60)<min(self.proof["reset"],self.proof["monthly_reset"]),"shared_budget_stop")
        self.ordinal+=1
        leaf=Path(self.run)/f"{self.ordinal:03}.json"
        p=self.proof
        claim={"schema":"matchstat-shared-quota-v1","alias":p["alias"],"credential_identity":p["identity"],
               "account_binding_sha256":p["binding"],"reserved_utc":before.isoformat(),
               "request_reset_utc":p["reset"].isoformat(),"monthly_reset_utc":p["monthly_reset"].isoformat(),
               "league":league,"day":day.isoformat(),"page":page,
               "remaining_before":self.remaining,"monthly_remaining_before":self.monthly}
        self.writer.write(SHARED/"claims"/leaf,claim)
        after=self.clock()
        require(after-before<=dt.timedelta(minutes=2) and
                after+dt.timedelta(seconds=60)<min(p["reset"],p["monthly_reset"]),"shared_reservation_expired")
        return leaf,claim

    def observe(self,leaf,claim,headers,raw_sha):
        at=self.clock()
        quota=provider_headers(headers,at,self.proof,self.remaining,self.monthly)
        self.writer.write(SHARED/"results"/leaf,{"schema":"matchstat-shared-quota-v1",
                          "receipt_sha256":h.digest(claim),"raw_body_sha256":raw_sha,"quota":quota})
        self.remaining,self.monthly,self.latest=quota["remaining"],quota["monthly_remaining"],at
        return quota["remaining"]


def main():
    import sys
    try:
        return int(len(sys.argv)!=2 or not legacy_allowed(Path(sys.argv[1])))
    except (OSError,ValueError):
        return 1


if __name__=="__main__":
    raise SystemExit(main())
