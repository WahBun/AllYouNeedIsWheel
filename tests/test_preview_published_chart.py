import json
import unittest
from unittest.mock import Mock

from ops.preview_published_chart import PublishedChart
from ops.private_web_preview import EPOCH
from flask import Flask


class PublishedTradeTests(unittest.TestCase):
    def setUp(self):
        self.start = 1800000000
        self.now = self.start + 123
        self.reader = Mock()
        self.b = lambda t,p=10: dict(time=t,open=10,high=12,low=9,close=p)
        self.feed = PublishedChart(self.reader, 'verified-epoch', 27,'QQQ','STK',
                                   [self.b(self.start)],[(self.start,self.start+600)], lambda:self.now)
        self.packet = dict(con_id=27,local_symbol='QQQ',security_type='STK',currency='USD',account_epoch='verified-epoch',
                           interval=1,session='rth',source='IB RT Trade Volume',mode='snapshot',status='live',
                           server_time=self.now,last_tick=self.now,bars=[self.b(self.start,11),self.b(self.start+60),self.b(self.start+120,11)],
                           bid=22,ask=23,quote_expires_at=self.now+100)

    def test_merge_rollover_closed_seed_shared_reads_and_no_order_fields(self):
        self.reader.return_value = self.packet
        rows,tick = self.feed.sample()
        self.feed.sample()
        self.reader.assert_called_once_with(27)
        self.assertEqual([x['close'] for x in rows],[10,10,11])
        p=self.feed.packet(rows,tick,5)
        self.assertEqual([p['bars'][-1][k] for k in ('open','high','low','close')],[10,12,9,11])
        self.assertIsNone(p['bid'])
        self.assertIsNone(p['ask'])
        self.assertIsNone(p['quote_expires_at'])
        self.now += 60
        self.reader.return_value = dict(self.packet,server_time=self.now,last_tick=self.now,bars=[self.b(self.start+180,12)])
        self.assertEqual(self.feed.sample()[0][-1]['time'],self.start+180)
        self.assertEqual(self.feed.description()['missing'],0)

    def test_reject_wrong_identity_stale_trade_quote_or_bad_minute(self):
        for change in [dict(account_epoch='paper'),dict(con_id=28),dict(local_symbol='TQQQ'),dict(session='all'),
                       dict(last_tick=self.now-12),dict(server_time=self.now-5),dict(source='IB Bid'),dict(status='waiting'),
                       dict(bars=[self.b(self.start+120,99)]),dict(bars=[self.b(self.start+180)])]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.feed.accept(dict(self.packet,**change),self.now)
        self.assertEqual(list(self.feed.minutes),[self.start])

    def test_missing_data_never_interpolated_and_disconnection_goes_stale(self):
        self.reader.return_value=dict(self.packet,bars=[self.b(self.start+120)])
        self.feed.sample()
        self.assertEqual(self.feed.description()['missing'],1)
        self.assertNotIn(self.start+60,self.feed.minutes)
        self.reader.side_effect=TimeoutError()
        self.now += 3
        self.feed.sample()
        self.assertFalse(self.feed.description()['fresh'])

    def test_stream_uses_one_read_for_all_panes_and_validates_context(self):
        self.reader.return_value=self.packet
        app=Flask(__name__)
        with app.test_request_context('/api/portfolio/stock-chart-stream/27',
                query_string=dict(epoch=EPOCH,contexts=json.dumps([dict(cid=27,session='rth',interval=n) for n in (1,5,15,60)]))):
            res=self.feed.handle()
            gen=iter(res.response)
            packets=[json.loads(next(gen).removeprefix('data: ')) for _ in range(4)]
            res.close()
            self.assertEqual([p['interval'] for p in packets],[1,5,15,60])
            self.assertTrue(all(p['mode']=='snapshot' and p['sequence']==1 for p in packets))
            self.reader.assert_called_once()
