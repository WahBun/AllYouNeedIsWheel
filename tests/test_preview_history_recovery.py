import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from ops.preview_history_recovery import create_preview, load_capture, merged_minutes, NY, ROOT


class PreviewReplayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'bars.json'
        self.start = int(datetime(2026,12,3,9,30,tzinfo=NY).timestamp())
        self.doc = dict(id=4815747, symbol='NVDA', sec='STK', ex='SMART', source='Last', rth=True,
                        rows=[[self.start+i*60,100,102,99,101,20] for i in range(7)])
        self.path.write_text(json.dumps(self.doc))

    def test_closed_only_native_overlap_and_success_passthrough(self):
        cid, bars, windows = load_capture(self.path)
        self.assertEqual((cid, len(bars),bars[-1]['time']),(4815747,6,self.start+300))
        self.assertTrue(windows)
        gateway=[dict(bars[-1],close=100.75),dict(bars[-1],time=self.start+360,close=101.60)]
        recovered=merged_minutes(gateway,bars,timeout=True)
        self.assertEqual(len(recovered),7)
        self.assertEqual(recovered[-2:],gateway)
        self.assertIs(merged_minutes(gateway,bars,timeout=False),gateway)

    def test_reject_mismatched_contract_or_bad_bars(self):
        for change in [dict(id=815824267),dict(rth=False),dict(source='Midpoint'),
                       dict(rows=self.doc['rows'][::-1]),dict(rows=[[self.start,2,1,0,2,0]]*2)]:
            self.path.write_text(json.dumps(dict(self.doc,**change)))
            with self.assertRaises(ValueError): load_capture(self.path)

    def test_read_only_original_chart_with_no_executable_quote(self):
        client=create_preview(ROOT,[self.path]).test_client()
        path='/api/portfolio/stock-chart/4815747?interval=5&session=rth'
        r=client.get(path).get_json()
        self.assertEqual(len(r['bars']),2)
        self.assertIsNone(r['bid']); self.assertIsNone(r['ask']); self.assertIsNone(r['quote_expires_at'])
        self.assertEqual(client.get(path.replace('4815747','7')).status_code,404)
        self.assertEqual(client.get(path.replace('rth','all')).status_code,404)
        self.assertEqual(client.post('/api/portfolio/paper-chart/4815747').status_code,405)
        self.assertEqual(client.post('/api/notifications/bark/test').status_code,405)
        self.assertEqual(client.get('/api/portfolio/bootstrap').get_json()['positions'],[])
