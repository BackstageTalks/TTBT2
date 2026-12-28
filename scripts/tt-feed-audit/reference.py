"""Ephemeral read-only reference, never uploaded or logged."""
import os, json, tempfile, gzip, datetime as dt
from pathlib import Path
from collections import Counter
from urllib.request import build_opener,Request,HTTPRedirectHandler
from urllib.error import HTTPError
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from ttbt_elite_backfill import Site,LIST,SOURCE
from ttbt_official_elite import list_tournaments,parse_tournament
REF='3d1fc5740c29847d8f7b5790ac52b4c91ac48815'
class NoRedirect(HTTPRedirectHandler):
 def redirect_request(self,*a,**k): return None
def get(path,token):
 url='https://api.github.com/repos/BackstageTalks/TTBT/contents/elite/'+path+'?ref='+REF
 req=Request(url,headers={'Accept':'application/vnd.github.raw+json','Authorization':'Bearer '+token,'X-GitHub-Api-Version':'2022-11-28'})
 with build_opener(NoRedirect()).open(req,timeout=30) as r:
  data=r.read(8_000_001)
 if len(data)>8_000_000:raise ValueError()
 return json.loads(data)
def main():
 output=Path(os.environ['RUNNER_TEMP'])/'elite-reference.json'
 token=os.environ.pop('SPORT_DATA_TOKEN','')
 rows=[];report={'private_reference':'unavailable','nov10_reference':'unavailable'}
 if token:
  try:
   official=get('official.json',token); pts=get('points.json',token); margins=get('margins.json',token)
   dates={'2026-12-21','2026-12-22','2026-12-29'}
   for i,x in official.items():
    if x[1][:10] not in dates:continue
    rows.append({'id':i,'start':x[1],'names':x[2:4],'ids':x[8:10],'score':x[4:6] if x[7]=='final' else None,'pts':pts.get(i),'margins':margins.get(i)})
   report['private_reference']='read'
  except Exception:report['private_reference']='read_failed'
 del token
 # Official archive, public pages only. Stop on access refusal, no bypass.
 try:
  with tempfile.TemporaryDirectory() as d:
   s=Site(Path(d),pause=1.5); ts={}
   for date in (dt.date(2026,11,9),dt.date(2026,11,10)):
    raw,_=s.get(LIST+str(date),'list-'+str(date));ts.update(list_tournaments(raw))
   hist=[];stats=Counter()
   for k,start in sorted(ts.items(),key=lambda z:z[1]):
    if start.date()!=dt.date(2026,11,10) and start.hour<18:continue
    raw,obs=s.get(SOURCE+k,'event-'+k)
    for c in parse_tournament(raw,k,start,obs,stats):
     if c.time.date()==dt.date(2026,11,10):
      hist.append({'id':c.id,'start':c.time.isoformat(),'names':[c.name_a,c.name_b],'ids':[c.player_a_id,c.player_b_id],'score':list(c.score) if c.score else None,'pts':list(c.points),'margins':list(c.margins)})
   if len(hist)==305 and len({x['id'] for x in hist})==305 and all(x['score'] and x['pts'] for x in hist):
    rows+=hist;report['nov10_reference']='read_305'
   else:report['nov10_reference']='incomplete'
 except Exception:report['nov10_reference']='read_failed'
 # No raw reference in output, stdout or public artifacts.
 fd=os.open(output,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
 with os.fdopen(fd,'w') as f:json.dump(rows,f)
 report['counts']={d:sum(x['start'][:10]==d for x in rows) for d in ('2026-11-10','2026-12-21','2026-12-22','2026-12-29')}
 print(json.dumps(report,sort_keys=True))
if __name__=='__main__':
 try:main()
 except Exception:print('{"reference":"failed_safely"}');sys.exit(1)
