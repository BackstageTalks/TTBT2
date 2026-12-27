import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
import ttbt_settle_display as display


class IndependentSettlement(unittest.TestCase):
    def test_only_exact_scheduled_prematch_cards(self):
        now=datetime(2026,1,1,15,tzinfo=timezone.utc)
        start=(now-timedelta(hours=1)).isoformat()
        source=display.SOURCE+'7'
        uid='official-elite:7:1'
        pred=dict(start=start,ids=['a','b'],source=source,issued=(now-timedelta(hours=2)).isoformat())
        card=[uid,start,'A','B',None,None,'TT Elite Series','scheduled','a','b',pred['issued'],source]
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            elite=root/'elite'
            folder=elite/display.NAME
            folder.mkdir(parents=True)
            (folder/'daily150.json').write_text('[]')
            (elite/'official.json').write_text(json.dumps({uid:card}))
            path=elite/'independent'/'sample.json'
            path.parent.mkdir()
            for change in (dict(ids=['b','a']),dict(source='other'),dict(issued=start),dict(start=now.isoformat())):
                path.write_text(json.dumps({uid:dict(pred,**change)}))
                self.assertFalse(display.independent_pending(elite,{uid:card},now))
            path.write_text(json.dumps({uid:pred}))
            before=path.read_bytes()
            with patch.object(display,'timestamp',return_value=now), patch.object(display,'collect',return_value={uid:card}) as collect, patch.object(display,'render'):
                display.refresh(root)
                self.assertEqual(list(collect.call_args.args[1]),[uid])
            self.assertEqual(path.read_bytes(),before)
            card[7]='final'
            self.assertFalse(display.independent_pending(elite,{uid:card},now))
