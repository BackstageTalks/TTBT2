"""Offline regression controls for fresh forecasts, paid-request gating and derived settlement."""
import json
import os
import runpy
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import ttbt_elite_live
import ttbt_keys
import ttbt_issue_guard
import ttbt_winners
import ttbt_pulse_daily
import ttbt_rich
import ttbt_settle_display
import ttbt_table

HERE = Path(__file__).parent
NOW = datetime(2026, 12, 27, 10, tzinfo=timezone.utc)
SLOT = '2026-12-27-h1100'


def invented(n, start=NOW+timedelta(hours=1), observed=NOW-timedelta(minutes=2)):
    uid = f'official-elite:23:{n}'
    ids = [f'official-elite:{n*10+1}',f'official-elite:{n*10+2}']
    players = [f'Mock A{n}',f'Mock B{n}']
    url = ttbt_elite_live.SOURCE+'23'
    card = [uid,start.isoformat(),*players,None,None,'TT Elite Series','scheduled',
            *ids,observed.isoformat(),url]
    pred = dict(start=card[1],ids=ids,players=players,issued=(start-timedelta(hours=2)).isoformat(),
                observed=card[10],source=url,match_a=.80,quotes=[])
    return uid, card, pred


def put(path, data):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(data),encoding='utf8')


class Overnight(unittest.TestCase):
    def test_daily_has_no_fail_open_or_paid_reservation_before_freeze(self):
        workflow=(HERE/'.github/workflows/daily.yml').read_text()
        steps={step.splitlines()[0]:step for step in workflow.split('      - name: ')[1:]}
        official=steps['Refresh official Elite results and schedule']
        freeze=steps['Freeze independent forecasts before Pulse']
        saved=steps['Save independent forecasts privately']
        ready=steps['Check that fresh frozen fixtures can be priced']
        reserve=steps['Reserve the most this run can spend before contacting paid provider']
        paid=steps['Collect and score']
        for s in (official,freeze,saved,ready,reserve):
            self.assertNotIn('continue-on-error',s)
            self.assertNotIn('PULSE_',s)
        self.assertIn("steps.official.outcome == 'success'",freeze)
        self.assertIn("steps.independent.outcome == 'success'",saved)
        self.assertIn("steps.independent-save.outcome == 'success'",ready)
        self.assertIn("steps.readiness.outputs.ready == 'true'",reserve)
        self.assertIn("steps.reserve.outputs.active == 'true'",paid)
        self.assertLess(workflow.index('id: official'),workflow.index('id: independent'))
        self.assertLess(workflow.index('id: independent-save'),workflow.index('id: reserve'))
        self.assertLess(workflow.index('id: reserve'),workflow.index('PULSE_M:'))
        self.assertIn('test "$slot" = "$SLOT"',reserve)
        for stage in (saved,reserve):
            self.assertIn('private-git.sh push origin HEAD:ttbt-state',stage)
            self.assertIn('private-git.sh fetch --depth=1 origin refs/heads/ttbt-state',stage)
            self.assertIn('test "$(git rev-parse FETCH_HEAD)" = "$(git rev-parse HEAD)"',stage)
            self.assertLess(stage.index('private-git.sh push'),stage.index('private-git.sh fetch'))
        self.assertLess(reserve.index('test "$(git rev-parse FETCH_HEAD)"'),reserve.index('echo "active=true"'))
        self.assertIn('if test -e "claims/$slot"; then exit 0; fi',reserve)
        self.assertNotIn('--force',reserve)
        # A failed daily preflight leaves its full slot unclaimed; hourly keeps
        # its existing missing-full-run route at the next external dispatch.
        hourly=(HERE/'.github/workflows/hourly.yml').read_text()
        self.assertIn('! test -e "claims/$full"',hourly)
        self.assertIn('gh workflow run daily.yml',hourly)
        for text in (workflow,hourly):
            self.assertIn('python3 ttbt_issue_guard.py',text)
            self.assertNotIn('python3 ttbt_top5.py',text)
            self.assertNotIn('python3 ttbt_winners.py',text)
        self.assertIn("steps.plan.outputs.active == 'true'",steps['Publish to BlinQ'])
        self.assertLess(workflow.index('      - name: Save private results'),workflow.index('      - name: Publish to BlinQ'))

    def test_official_429_stops_without_an_in_run_retry(self):
        error=HTTPError('https://unused.invalid',429,'rate limited',{'Retry-After':'3600'},None)
        with tempfile.TemporaryDirectory() as d, patch.object(ttbt_elite_live,'urlopen',side_effect=error) as call, \
                patch.object(ttbt_elite_live.time,'sleep') as pause:
            with self.assertRaises(HTTPError):
                ttbt_elite_live.refresh(Path(d),Path(d),NOW)
            self.assertEqual(call.call_count,1)
            self.assertEqual(pause.call_count,1)
            self.assertFalse((Path(d)/'official.json').exists())
        error.close()

    def test_priceable_frozen_forecasts_reject_stale_future_conflict_and_final(self):
        uid,card,pred=invented(1)
        self.assertEqual(ttbt_rich.fresh_frozen_forecasts({uid:card},{uid:pred},NOW),{uid})
        self.assertFalse(ttbt_rich.fresh_frozen_forecasts({uid:card},{uid:pred},NOW,observed_since=NOW))
        cases=[
            (10,(NOW-timedelta(hours=2,seconds=1)).isoformat()),
            (10,(NOW+timedelta(seconds=1)).isoformat()),
            (7,'final'),(7,'cancelled'),
            (1,(NOW+timedelta(hours=2)).isoformat()),
            (8,'other-id'),(0,'wrong-id')
        ]
        for k,value in cases:
            changed=card.copy()
            changed[k]=value
            with self.subTest(k=k,value=value):
                self.assertFalse(ttbt_rich.fresh_frozen_forecasts({uid:changed},{uid:pred},NOW))
        self.assertFalse(ttbt_rich.fresh_frozen_forecasts({uid:card},{uid:dict(pred,issued=(NOW+timedelta(seconds=1)).isoformat())},NOW))
        uid,card,pred=invented(2,start=NOW+timedelta(minutes=5))
        self.assertFalse(ttbt_rich.fresh_frozen_forecasts({uid:card},{uid:pred},NOW))
        uid,card,pred=invented(3,start=NOW+timedelta(days=2))
        pred['issued']=NOW.isoformat()
        self.assertFalse(ttbt_rich.fresh_frozen_forecasts({uid:card},{uid:pred},NOW))
        self.assertFalse(ttbt_rich.fresh_frozen_forecasts({}, {},NOW))

    def hourly(self, collected, error=None, seen=timedelta(hours=3)):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'capture').mkdir()
            (root/'state/claims').mkdir(parents=True)
            (root/'state/claims'/SLOT).write_text('123')
            uid,card,pred=invented(1,observed=NOW-seen)
            pred['quotes']=[dict(provider='Pulse',bookmaker='Niké SK',observed=(NOW-timedelta(minutes=1)).isoformat(),
                                 source='https://www.nike.sk/tipovanie/zapas/123',odds=[1.65,2.1])]
            elite=root/'state/elite'
            put(elite/'official.json',{uid:card})
            put(elite/ttbt_rich.NAME/'forecasts.json',{uid:pred})
            cwd=os.getcwd()
            try:
                os.chdir(root)
                def refreshed(*args):
                    if error:
                        raise error
                    put(elite/'official.json',collected)
                    return collected
                forecast_before=(elite/ttbt_rich.NAME/'forecasts.json').read_bytes()
                with patch.dict(os.environ, {'SLOT':SLOT,'BOOK':'nike','GITHUB_RUN_ID':'123'}), \
                     patch.object(ttbt_pulse_daily,'timestamp',return_value=NOW), \
                     patch.object(ttbt_settle_display,'collect',side_effect=refreshed), \
                     patch.object(ttbt_keys,'board') as board:
                    if error:
                        with self.assertRaises(HTTPError):
                            runpy.run_module('ttbt_hourly',run_name='__main__')
                        self.assertFalse((root/'capture/spent').exists())
                    else:
                        with self.assertRaises(SystemExit) as exc:
                            runpy.run_module('ttbt_hourly',run_name='__main__')
                        self.assertEqual(exc.exception.code,0)
                        self.assertEqual((root/'capture/spent').read_text(),'nike 0\n')
                    board.assert_not_called()
                    self.assertEqual(ttbt_issue_guard.issue(elite,root/'capture',NOW,price_failed=bool(error)),
                                     dict(official=0,priced=0))
                    self.assertFalse((root/'capture'/ttbt_issue_guard.MARKER).exists())
                    self.assertFalse((elite/ttbt_rich.NAME/'daily150.json').exists())
                    self.assertFalse((elite/ttbt_rich.NAME/'winners.json').exists())
                    self.assertEqual((elite/ttbt_rich.NAME/'forecasts.json').read_bytes(),forecast_before)
            finally:
                os.chdir(cwd)

    def test_hourly_does_not_spend_on_429_or_stale_post_refresh_cards(self):
        error=HTTPError('https://unused.invalid',429,'rate limited',{},None)
        self.hourly({},error)
        error.close()
        uid,card,pred=invented(1,observed=NOW-timedelta(hours=3))
        self.hourly({uid:card})

    def test_hourly_fresh_frozen_fixture_reaches_one_board_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'capture').mkdir()
            (root/'state/claims').mkdir(parents=True)
            (root/'state/claims'/SLOT).write_text('123')
            uid,card,pred=invented(1,observed=NOW)
            elite=root/'state/elite'
            put(elite/'official.json',{uid:card})
            put(elite/ttbt_rich.NAME/'forecasts.json',{uid:pred})
            receipt=root/'capture/invented.json'
            put(receipt,dict(body=dict(events=[])))
            cwd=os.getcwd()
            try:
                os.chdir(root)
                with patch.dict(os.environ, {'SLOT':SLOT,'BOOK':'nike','GITHUB_RUN_ID':'123'}), \
                     patch.object(ttbt_pulse_daily,'timestamp',return_value=NOW), \
                     patch.object(ttbt_settle_display,'collect',return_value={uid:card}) as collect, \
                     patch.object(ttbt_keys,'board',return_value=(dict(status='complete',attempts=[dict(http_status=200)]),receipt,1)) as board, \
                     patch.object(ttbt_rich,'quotes') as quotes:
                    runpy.run_module('ttbt_hourly',run_name='__main__')
                    collect.assert_not_called()    # the page was read a moment ago
                    board.assert_called_once()
                    quotes.assert_called_once()
                    self.assertFalse((root/'capture/spent').exists())
                    self.assertTrue((root/'capture'/ttbt_issue_guard.MARKER).exists())
            finally:
                os.chdir(cwd)

    def test_current_run_top_only_new_quotes_and_fresh_locks_without_odds(self):
        def q(observed,price=1.65):
            return dict(provider='Pulse',bookmaker='Niké SK',observed=observed.isoformat(),
                        source='https://www.nike.sk/tipovanie/zapas/123',odds=[price,2.1])
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'state/elite'
            temp=Path(d)/'capture'
            temp.mkdir()
            folder=root/ttbt_rich.NAME
            a,ac,ap=invented(1,observed=NOW)
            b,bc,bp=invented(2,observed=NOW)
            c,cc,cp=invented(3,observed=NOW-timedelta(minutes=1))
            old,oc,op=invented(4,observed=NOW-timedelta(hours=3))
            d,dc,dp=invented(5,observed=NOW)
            begin=NOW+timedelta(seconds=1)
            ap['quotes']=[q(NOW-timedelta(minutes=1))]
            cp['quotes']=[q(NOW-timedelta(minutes=1))]
            op['quotes']=[q(NOW-timedelta(minutes=1))]
            # Baseline even includes an invalid future-dated cached quote. It must not be used.
            bp['quotes']=[q(begin+timedelta(seconds=1))]
            cards={a:ac,b:bc,c:cc,old:oc,d:dc}
            forecasts={a:ap,b:bp,c:cp,old:op,d:dp}
            put(root/'official.json',cards)
            put(folder/'forecasts.json',forecasts)
            put(folder/'history.json',{'cards':{}})
            self.assertEqual(ttbt_issue_guard.prepare(root,temp,begin,NOW),{a,b,d})
            later=begin+timedelta(seconds=2)
            fresh_quote=q(later,1.70)
            ap['quotes'].append(fresh_quote)
            put(folder/'forecasts.json',forecasts)
            with patch.object(ttbt_winners.v5,'predict',side_effect=lambda root,rows,now:{i:.8 for i in rows}), \
                    patch.object(ttbt_winners,'unlinked',return_value=set()):
                self.assertEqual(ttbt_issue_guard.issue(root,temp,later),dict(official=3,priced=1))
                issued=json.loads((folder/'daily150.json').read_text())
                self.assertEqual(set(issued[0]['picks']),{a})
                self.assertEqual(issued[0]['picks'][a]['quote'],fresh_quote)
                self.assertEqual(issued[0]['picks'][a]['price'],1.70)
                locks=json.loads((folder/'winners.json').read_text())
                self.assertEqual(set(locks),{b,d}) # LOCKS use V5, never a price condition.
                self.assertEqual(locks[d]['books'],[])
                stable=(folder/'daily150.json').read_bytes(),(folder/'winners.json').read_bytes()
                self.assertEqual(ttbt_issue_guard.issue(root,temp,later+timedelta(seconds=1)),dict(official=3,priced=1))
                self.assertEqual(((folder/'daily150.json').read_bytes(),(folder/'winners.json').read_bytes()),stable)
                with self.assertRaises(ValueError):
                    ttbt_issue_guard.issue(root,temp,begin+timedelta(minutes=13))
                self.assertEqual(((folder/'daily150.json').read_bytes(),(folder/'winners.json').read_bytes()),stable)

    def test_current_official_only_allows_locks_on_failed_prices_never_top(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'state/elite'
            temp=Path(d)/'capture'
            temp.mkdir()
            folder=root/ttbt_rich.NAME
            a,ac,ap=invented(1,observed=NOW)
            b,bc,bp=invented(2,observed=NOW-timedelta(hours=3))
            begin=NOW+timedelta(seconds=1)
            cards={a:ac,b:bc}
            forecasts={a:ap,b:bp}
            put(root/'official.json',cards)
            put(folder/'forecasts.json',forecasts)
            put(folder/'daily150.json',[])
            old=(folder/'daily150.json').read_bytes()
            self.assertEqual(ttbt_issue_guard.prepare(root,temp,begin,NOW),{a})
            # Even a partial valid accepted quote cannot issue when the collector reports failure.
            ap['quotes'].append(dict(provider='Pulse',bookmaker='Niké SK',observed=(begin+timedelta(seconds=1)).isoformat(),
                                     source='https://www.nike.sk/tipovanie/zapas/123',odds=[1.70,2.1]))
            put(folder/'forecasts.json',forecasts)
            with patch.object(ttbt_winners.v5,'predict',side_effect=lambda root,rows,now:{i:.8 for i in rows}), \
                    patch.object(ttbt_winners,'unlinked',return_value=set()):
                self.assertEqual(ttbt_issue_guard.issue(root,temp,begin+timedelta(seconds=2),price_failed=True),
                                 dict(official=1,priced=0))
            self.assertEqual((folder/'daily150.json').read_bytes(),old)
            locks=json.loads((folder/'winners.json').read_text())
            self.assertEqual(set(locks),{a})

    def test_valid_no_match_day_builds_and_delivers_empty_current_board(self):
        import gzip
        import io
        import ttbt_display
        from ttbt_top5 import betting_day
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'state'
            capture=Path(d)/'capture'
            capture.mkdir()
            elite=root/'elite'
            folder=elite/ttbt_rich.NAME
            uid,card,p=invented(1,start=NOW-timedelta(days=1),observed=NOW)
            card[4:6]=[3,1]
            card[7]='final'
            q=dict(provider='Pulse',bookmaker='Niké SK',observed=(NOW-timedelta(days=1,hours=1)).isoformat(),
                   source='https://www.nike.sk/tipovanie/zapas/123',odds=[1.65,2.1])
            pick=dict(start=p['start'],players=p['players'],ids=p['ids'],issued=p['issued'],side=0,
                      probability=.8,rank=1,price=1.65,quote=q)
            frozen=(NOW-timedelta(days=1,hours=1)).isoformat()
            put(elite/'official.json',{uid:card})
            put(folder/'forecasts.json',{uid:p})
            put(folder/'daily150.json',[dict(frozen=frozen,eligible=[uid],picks={uid:pick})])
            put(root/'history.json',{})
            put(elite/'history.json',{})
            ledger=(folder/'daily150.json').read_bytes()
            self.assertFalse(ttbt_issue_guard.prepare(elite,capture,NOW,NOW))
            self.assertFalse((capture/ttbt_issue_guard.MARKER).exists())
            self.assertEqual(ttbt_issue_guard.issue(elite,capture,NOW),dict(official=0,priced=0))
            template=Path(d)/'template'
            template.mkdir()
            (template/'preview.html').write_text('<script type="application/json">__DATA__</script>')
            with patch.object(ttbt_table,'HERE',template):
                ttbt_table.render(root,root/'TTBT.html',NOW)
            data=json.loads((root/'TTBT.json').read_text())
            projected=ttbt_display.project(data,betting_day(NOW))
            self.assertEqual(projected['items'],[])
            self.assertEqual(projected['generated'],NOW.isoformat())
            self.assertEqual(sum(len(x) for x in projected['history'].values()),1)
            replies=[io.BytesIO(b'{"value":"invented-token"}'),io.BytesIO(json.dumps(projected).encode())]
            with patch.dict(os.environ, {'ACTIONS_ID_TOKEN_REQUEST_URL':'https://unused.invalid/oidc?x=1',
                                         'ACTIONS_ID_TOKEN_REQUEST_TOKEN':'invented-key'}), \
                    patch.object(ttbt_display,'urlopen',side_effect=replies) as request:
                ttbt_display.publish(projected)
                self.assertEqual(request.call_count,2)
                self.assertEqual(json.loads(gzip.decompress(request.call_args_list[1].args[0].data)),projected)
            self.assertEqual((folder/'daily150.json').read_bytes(),ledger)

    def test_already_verified_finals_refresh_board_without_fetch_or_refreeze(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'state'
            elite=root/'elite'
            folder=elite/ttbt_rich.NAME
            a,ac,ap=invented(1,start=NOW-timedelta(hours=1),observed=NOW-timedelta(hours=2))
            b,bc,bp=invented(2,start=NOW-timedelta(hours=1),observed=NOW-timedelta(hours=2))
            c,cc,cp=invented(3,start=NOW-timedelta(hours=1),observed=NOW-timedelta(hours=2))
            cards={a:ac,b:bc,c:cc}
            preds={a:ap,b:bp,c:cp}
            quote=dict(provider='Pulse',bookmaker='Niké SK',observed=(NOW-timedelta(hours=2)).isoformat(),
                       source='https://www.nike.sk/tipovanie/zapas/123',odds=[1.60,2.25])
            frozen=(NOW-timedelta(hours=2)).isoformat()
            def pick(p, rank):
                return dict(start=p['start'],players=p['players'],ids=p['ids'],issued=p['issued'],
                            side=0,probability=.8,rank=rank)
            top=dict(pick(ap,1),quote=quote,price=1.60)
            locks={b:dict(pick(bp,1),frozen=frozen,books=[]),
                   c:dict(pick(cp,2),frozen=frozen,books=[])}
            put(elite/'official.json',cards)
            put(elite/'independent'/'invented.json',preds)
            put(folder/'daily150.json',[dict(frozen=frozen,eligible=[a],picks={a:top})])
            put(folder/'winners.json',locks)
            put(root/'history.json',{})
            put(elite/'history.json',{})
            ledger={p:p.read_bytes() for p in (folder/'daily150.json',folder/'winners.json',elite/'independent/invented.json')}
            template=Path(d)/'table'
            template.mkdir()
            (template/'preview.html').write_text('<script type="application/json">__DATA__</script>')
            with patch.object(ttbt_table,'HERE',template):
                dest=root/'TTBT.html'
                self.assertTrue(ttbt_table.render(root,dest,NOW-timedelta(minutes=15)))
                old=json.loads((root/'TTBT.json').read_text())
                self.assertEqual(old['daily150']['all']['pending'],1)
                self.assertEqual(old['winners']['pending'],2)
                for ident,score,seen in [(a,[3,1],NOW-timedelta(minutes=1)),
                                         (b,[1,3],NOW-timedelta(minutes=1)),
                                         (c,[3,2],NOW+timedelta(minutes=5))]:
                    cards[ident][4:6]=score
                    cards[ident][7]='final'
                    cards[ident][10]=seen.isoformat()
                put(elite/'official.json',cards)
                ledger[elite/'official.json']=(elite/'official.json').read_bytes()
                with patch.object(ttbt_settle_display,'timestamp',return_value=NOW), \
                        patch.object(ttbt_settle_display,'collect') as collect:
                    ttbt_settle_display.refresh(root)
                    collect.assert_not_called()
                new=json.loads((root/'TTBT.json').read_text())
                self.assertEqual(new['generated'],NOW.isoformat())
                self.assertEqual(new['daily150']['all']['wins'],1)
                self.assertEqual(new['winners']['n'],1)
                self.assertEqual(new['winners']['wins'],0)
                self.assertEqual(new['winners']['pending'],1)
                self.assertEqual(new['rows'][2]['score'],None) # a future observation cannot be shown.
                self.assertEqual(new['daily150']['all']['items'][0]['price'],1.60)
                self.assertEqual(new['daily150']['all']['items'][0]['rank'],top['rank'])
                for path,prior in ledger.items():
                    self.assertEqual(path.read_bytes(),prior)
                before=(root/'TTBT.json').read_bytes(),dest.read_bytes()
                with patch.object(ttbt_settle_display,'timestamp',return_value=NOW+timedelta(seconds=1)), \
                        patch.object(ttbt_settle_display,'collect') as collect:
                    ttbt_settle_display.refresh(root)
                    collect.assert_not_called()
                self.assertEqual(((root/'TTBT.json').read_bytes(),dest.read_bytes()),before)

    def test_missing_or_invalid_template_does_not_touch_either_board(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            dest=root/'TTBT.html'
            dest.write_text('old html')
            dest.with_suffix('.json').write_text('old json')
            with patch.object(ttbt_table,'HERE',root),patch.object(ttbt_table,'build',return_value={'generated':NOW.isoformat()}):
                for invalid in (None,'no marker','__DATA____DATA__'):
                    if invalid is not None:
                        (root/'preview.html').write_text(invalid)
                    with self.assertRaises((FileNotFoundError,ValueError)):
                        ttbt_table.render(root,dest,NOW)
                    self.assertEqual(dest.read_text(),'old html')
                    self.assertEqual(dest.with_suffix('.json').read_text(),'old json')

    def test_template_is_pinned_private_input_for_every_render_mode(self):
        source=(HERE/'scripts/read-state.sh').read_text()
        self.assertIn('models || "${1:-}" == template',source)
        self.assertIn('1127d10926bdda5d112a6508a2e29ceec5f63b15',source)
        self.assertIn('FETCH_HEAD:table/preview.html',source)
        self.assertIn('a1c7558fd7eaf15ea57ef4474898c9d52b876bc7',source)
        self.assertIn('table/',(HERE/'.gitignore').read_text())
        self.assertFalse((HERE/'table/preview.html').exists())
        settlement=(HERE/'.github/workflows/settle.yml').read_text()
        self.assertIn('DATA_MODEL_REF: ${{ vars.DATA_MODEL_REF }}',settlement)
        self.assertIn('bash scripts/read-state.sh template',settlement)


if __name__ == '__main__':
    unittest.main()
