"""One-shot RapidAPI TT Elite audit. No writes, no raw output, no retries."""
import collections as C, datetime as dt, json, os, re, sys, time, unicodedata
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request,build_opener,HTTPRedirectHandler
from urllib.error import HTTPError
UTC=dt.timezone.utc
DATES=('2026-11-10','2026-12-21','2026-12-22','2026-12-29')
class Stop(Exception):pass
class NoRedirect(HTTPRedirectHandler):
 def redirect_request(self,*a,**kw):return None
def ck(ok,msg):
 if not ok:raise Stop(msg)
def utc(s):
 t=dt.datetime.fromisoformat(s.replace('Z','+00:00'));ck(t.tzinfo is not None,'missing_timezone');return t.astimezone(UTC)
def ident(v):return (type(v) is int and v>0) or (isinstance(v,str) and v.isdigit() and int(v)>0)
def norm(s):
 if not isinstance(s,str):return ()
 t=''.join(c for c in unicodedata.normalize('NFKD',s.casefold().replace('ł','l')) if not unicodedata.combining(c))
 w=tuple(sorted(re.findall(r'[^\W_]+',t,re.UNICODE)))
 return w if len(w)>=2 and all(len(x)>1 for x in w) else ()
def score_ok(s):return isinstance(s,(list,tuple)) and len(s)==2 and all(type(x)is int for x in s) and sorted(s) in ([0,3],[1,3],[2,3])
def legal_pts(s,p):
 if not score_ok(s) or len(p)!=sum(s):return None
 w=[0,0]
 for x,y in p:
  if type(x)is not int or type(y)is not int or min(x,y)<0 or 3 in w:return None
  hi,lo=max(x,y),min(x,y)
  if not (hi==11 and lo<=9 or hi>11 and hi-lo==2):return None
  w[int(y>x)]+=1
 return tuple(p) if w==list(s) else None
def from_scores(h,a):
 s=[h.get('current'),a.get('current')]
 p=[(h.get('period'+str(i)),a.get('period'+str(i))) for i in range(1,8) if ('period'+str(i) in h or 'period'+str(i) in a)]
 return s,legal_pts(s,p)
def matchstat(x,day):
 try:
  tour=x.get('tournament',{}); ut=tour.get('uniqueTournament',{});nested=ut.get('id');flat=x.get('tournamentId')
  if flat is not None and nested is not None and str(flat)!=str(nested):return None
  if str(nested if nested is not None else flat)!='57948020':return None
  t=dt.datetime.fromtimestamp(x['startTimestamp'],UTC)
  if t.date().isoformat()!=day:return None
  h,a=x['homeTeam'],x['awayTeam']; ids=[h['id'],a['id']]
  if not all(map(ident,[x['id'],*ids])) or ids[0]==ids[1]:return None
  status=x.get('status');status=status.get('type') if isinstance(status,dict) else status
  st=x.get('statusType')
  if st and status and st!=status:return None
  status=st or status
  if status not in ('finished','notstarted','inprogress','canceled','cancelled','postponed','retired','walkover'):return None
  s,p=from_scores(x.get('homeScore') or {},x.get('awayScore') or {})
  try:changed=utc(x['sourceUpdatedAt'])>=t
  except Exception:changed=False
  return {'id':str(x['id']),'ids':list(map(str,ids)),'names':[h.get('fullName') or h.get('name'),a.get('fullName') or a.get('name')],'time':t,'status':status,'score':s,'points':p if status=='finished' else None,'changed':changed}
 except Exception:return None
def scoraline(x,day):
 try:
  if str(x['tournament_id'])!='41966':return None
  t=utc(x['scheduled_start'])
  if t.date().isoformat()!=day:return None
  ps=x['participants'];ck(isinstance(ps,list) and len(ps)==2,'bad_participants')
  p={v['side']:v for v in ps};h,a=p['home'],p['away'];ids=[h['id'],a['id']]
  if not all(map(ident,[x['id'],*ids])) or ids[0]==ids[1]:return None
  status=x['status'];detail=x.get('status_detail')
  if isinstance(detail,str) and detail.casefold() in ('retired','walkover','cancelled','canceled','postponed'):status=detail.casefold()
  s=[h.get('score'),a.get('score')];extra=x.get('extra') or {};per=extra.get('period_scores') or {}
  hp,ap=per.get('home') or {},per.get('away') or {}
  pairs=[(hp.get('period'+str(i)),ap.get('period'+str(i))) for i in range(1,8) if ('period'+str(i) in hp or 'period'+str(i) in ap)]
  return {'id':str(x['id']),'ids':list(map(str,ids)),'names':[h.get('name'),a.get('name')],'time':t,'status':status,'score':s,'points':legal_pts(s,pairs) if status=='finished' else None,'changed':False}
 except Exception:return None
def key(t,names):
 n=[norm(v) for v in names]
 return (t,tuple(sorted(n))) if len(n)==2 and all(n) and n[0]!=n[1] else None
def ref_pts(o):
 p,m=o.get('pts'),o.get('margins')
 if not p or not m or len(p)!=len(m) or any((x+y)%2 or x<abs(y) for x,y in zip(p,m)):return None
 return tuple(((x+y)//2,(x-y)//2) for x,y in zip(p,m))
def compare(ref,rows,day):
 hist=day!='2026-12-29';r=[o for o in ref if o['start'][:10]==day and (score_ok(o['score']) if hist else o['score'] is None)]
 oi=C.defaultdict(list);pi=C.defaultdict(list);matches=[];mapping=C.defaultdict(set);reverse=C.defaultdict(set)
 for o in r:
  k=key(utc(o['start']),o['names'])
  if k:oi[k].append(o)
 for e in rows:
  k=key(e['time'],e['names'])
  if k:pi[k].append(e)
 for k,oset in oi.items():
  es=pi[k]
  if len(oset)!=1 or len(es)!=1:continue
  o,e=oset[0],es[0];rev=norm(o['names'][0])==norm(e['names'][1]);ids=e['ids'][::-1] if rev else e['ids']
  for a,b in zip(o['ids'],ids):mapping[a].add(b);reverse[b].add(a)
  matches.append((o,e,rev,ids))
 good=[(o,e,rev) for o,e,rev,ids in matches if all(len(mapping[a])==len(reverse[b])==1 for a,b in zip(o['ids'],ids))]
 exact=pts=pt_equal=pt_den=0
 for o,e,rev in good:
  if not hist:continue
  s=e['score'][::-1] if rev else e['score']
  exact+=int(e['status']=='finished' and o['score']==s)
  if e['points']:
   pts+=1;rp=ref_pts(o)
   if rp is not None:
    pt_den+=1;g=tuple((b,a) for a,b in e['points']) if rev else e['points'];pt_equal+=int(rp==g)
 return {'official':len(r) or None,'provider_rows':len(rows),'provider_finished':sum(e['status']=='finished' for e in rows),'provider_name_fields_full':sum(key(e['time'],e['names']) is not None for e in rows),'provider_points_valid':sum(e['points'] is not None for e in rows),'provider_change_timestamp':sum(e['changed'] for e in rows),'matched':len(good) if r else None,'identity_conflicts':len(matches)-len(good),'score_exact':exact if r and hist else None,'matched_valid_points':pts if r and hist else None,'points_exact':pt_equal if pt_den else None,'points_comparable':pt_den if pt_den else None,'status_counts':{k:v for k,v in C.Counter(e['status'] for e in rows).items() if k in ('finished','notstarted','scheduled','live','inprogress','canceled','cancelled','postponed','retired','walkover')}}
class Client:
 def __init__(self,host,limit,cap,secret):
  self.host=host;self.limit=limit;self.cap=cap;self.remaining=None;self.calls=0;self.secret=secret;self.op=build_opener(NoRedirect())
 def get(self,path,q):
  ck(self.calls<self.cap and (self.remaining is None or self.remaining>0),'cap_or_remaining_stop')
  # First request on verified Basic hard-cap plan only. Remaining unknown until this response.
  if self.calls:time.sleep(1)
  self.calls+=1
  req=Request('https://'+self.host+path+'?'+urlencode(q),headers={'X-RapidAPI-Key':self.secret,'X-RapidAPI-Host':self.host,'Accept':'application/json'})
  try:
   with self.op.open(req,timeout=20) as r:
    ck(r.status==200,'unexpected_http');ck(r.headers.get('x-rapidapi-mock-response','false').lower()=='false','mock_response')
    lim,rem=r.headers.get('x-ratelimit-requests-limit',''),r.headers.get('x-ratelimit-requests-remaining','')
    ck(lim.isdigit() and rem.isdigit() and int(lim)==self.limit and 0<=int(rem)<self.limit,'quota_headers_unverified')
    ck(self.remaining is None or int(rem)<self.remaining,'quota_not_decremented')
    self.remaining=int(rem)
    for prefix in ('x-rate-limit-rapid-free-plans-hard-limit',):
     l,v=r.headers.get(prefix+'-limit'),r.headers.get(prefix+'-remaining')
     if l is not None or v is not None:
      ck(l is not None and v is not None and l.isdigit() and v.isdigit() and 0<=int(v)<=int(l),'free_quota_header_invalid')
      self.remaining=min(self.remaining,int(v))
    raw=r.read(8_000_001);ck(len(raw)<=8_000_000,'oversize');return json.loads(raw)
  except HTTPError as e:raise Stop('http_'+str(e.code)) from None
  except Stop:raise
  except Exception:raise Stop('transport_schema_error') from None
def run_matchstat(client,day):
 rows={};conf=set();bad=0;complete=False
 for page in range(1,5):
  d=client.get('/msdata/v1/table_tennis/unique-tournament/57948020/events',{'fromDate':day,'toDate':day,'limit':100,'page':page})
  ck(isinstance(d,dict) and type(d.get('hasMore')) is bool and isinstance(d.get('events'),list) and len(d['events'])<=100 and d.get('page')==page,'invalid_matchstat_page')
  for x in d['events']:
   e=matchstat(x,day)
   if e is None:bad+=1;continue
   if e['id'] in rows and rows[e['id']]!=e:conf.add(e['id'])
   rows[e['id']]=e
  if not d['hasMore']:complete=True;break
 return [e for i,e in rows.items() if i not in conf],{'complete':complete,'rejected':bad,'conflicting_ids':len(conf)}
def run_scoraline(client,day):
 rows={};conf=set();bad=0;complete=True
 start=utc(day+'T00:00:00Z')
 for hour in (0,12):
  lo=start+dt.timedelta(hours=hour);hi=lo+dt.timedelta(hours=12)
  iso=lambda x:x.isoformat().replace('+00:00','Z')
  d=client.get('/v1/events',{'sport':'table_tennis','tournament_id':41966,'date_from':iso(lo),'date_to':iso(hi-dt.timedelta(seconds=1)),'order':'asc','limit':200})
  ck(isinstance(d,dict) and isinstance(d.get('events'),list) and type(d.get('has_more')) is bool and d.get('count')==len(d['events']) and len(d['events'])<=200,'invalid_scoraline_page')
  if d['has_more']:complete=False
  for x in d['events']:
   e=scoraline(x,day)
   if e is None or not lo<=e['time']<hi:bad+=1;continue
   if e['id'] in rows and rows[e['id']]!=e:conf.add(e['id'])
   rows[e['id']]=e
 return [e for i,e in rows.items() if i not in conf],{'complete':complete,'rejected':bad,'conflicting_ids':len(conf)}
def selftest():
 t=utc('2026-12-21T12:00:00Z');r=[{'id':'one','start':t.isoformat(),'ids':['a','b'],'names':['Alice Example','Bob Sample'],'score':[3,0],'pts':[18,18,18],'margins':[4,4,4]}]
 e={'id':'1','ids':['10','20'],'names':['Bob Sample','Alice Example'],'time':t,'status':'finished','score':[0,3],'points':((7,11),(7,11),(7,11)),'changed':True}
 z=compare(r,[e],'2026-12-21');assert z['matched']==z['score_exact']==z['points_exact']==1
 assert norm('Example A.')==()
 assert legal_pts([3,0],[(11,7),(11,9),(12,10)]) is not None
 assert legal_pts([3,0],[(11,10),(11,9),(12,10)]) is None
 class Fake:
  calls=0
  def get(self,*a):
   self.calls+=1
   if self.calls==2:raise Stop('http_429')
   return {'events':[],'hasMore':True,'page':1}
 try:run_matchstat(Fake(),'2026-12-21');raise AssertionError
 except Stop as e:assert str(e)=='http_429'
 print('SYNTHETIC PASS')
def main():
 if sys.argv[1:]==['--self-test']:selftest();return
 ck(len(sys.argv)==2 and sys.argv[1] in ('matchstat','scoraline'),'bad_args')
 provider=sys.argv[1];secret=os.environ.get('RAPIDAPI_KEY');ck(bool(secret),'secret_missing')
 refpath=Path(os.environ['RUNNER_TEMP'])/'elite-reference.json'
 ref=json.loads(refpath.read_text()) if refpath.exists() else []
 # Both plans are only enabled after their free hard-cap plan evidence has been verified.
 cfg={
  'matchstat':('table-tennis-api-live-scores-stats-odds-predictions.p.rapidapi.com',50,16,run_matchstat),
  'scoraline':('scoraline-table-tennis-liga-pro-api.p.rapidapi.com',1000,8,run_scoraline),
 }
 host,limit,cap,fn=cfg[provider];c=Client(host,limit,cap,secret)
 for day in DATES:
  try:rows,meta=fn(c,day);report=compare(ref,rows,day);report.update(meta);print(json.dumps({'provider':provider,'day':day,**report},sort_keys=True),flush=True)
  except Stop as e:print(json.dumps({'provider':provider,'stopped':str(e),'calls':c.calls,'remaining':c.remaining}),flush=True);return
 print(json.dumps({'provider':provider,'calls':c.calls,'remaining':c.remaining,'latency':'NOT_MEASURED'}),flush=True)
if __name__=='__main__':
 try:main()
 except Stop as e:print(json.dumps({'stopped':str(e)}))
 except Exception:print('{"stopped":"local_validation_error"}')
