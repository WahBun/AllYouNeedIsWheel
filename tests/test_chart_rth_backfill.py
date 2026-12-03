import asyncio
from datetime import datetime
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock, patch
from api.services.chart_rth_backfill import RthBackfill, IBWebHistory, closed_minutes, eligible
from api.services.chart_sessions import NY
from ib_async import Stock, Future


class RthRecoveryTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.start=int(datetime(2026,12,3,9,30,tzinfo=NY).timestamp())
        self.now=self.start+202
        self.clock=patch('time.time',return_value=self.now);self.clock.start();self.addCleanup(self.clock.stop)
        self.contract=Stock('QQQ','SMART','USD',conId=7,localSymbol='QQQ')
        conn=Mock(account_id='U_LOCAL')
        conn.ib.managedAccounts.return_value=['U_LOCAL']
        self.state=dict(conn=conn,client=conn.ib.client,contract=self.contract,ticker=NS(marketDataType=1),bars=[],timed_trades=NS(settled=set()))
        self.reader,self.current,self.publish=Mock(), Mock(return_value=True),Mock()
        self.r=RthBackfill(self.reader,self.state,self.current,self.publish)
        self.rows=[dict(t=(self.start+60*i)*1000,o=10+i,h=12+i,l=9+i,c=11+i) for i in range(4)]
        self.reader.return_value=self.rows
        self.native=lambda i,c: dict(time=self.start+i*60,open=c,low=c,high=c,close=c)
    async def test_single_request_across_panes_corrects_partial_and_keeps_live_and_native(self):
        bars=[self.native(1,99),self.native(2,88),self.native(3,70)]
        self.state['rth_partial_minute']=self.start+60
        for span in (1,5,15,60):self.assertIs(self.r.displayed(bars,self.now),bars)
        await self.r.task
        view=self.r.displayed(bars,self.now)
        self.assertEqual([b['close'] for b in view],[11,12,88,70])
        self.assertEqual([b['close'] for b in bars],[99,88,70])
        self.assertIs(view[-1],bars[-1])
        bars[-1]['close']=77
        self.assertIs(self.r.displayed(bars,self.now),view)
        self.assertEqual(view[-1]['close'],77)
        self.state['timed_trades'].settled.add(self.start+60);self.state['history_revision']+=1
        self.assertEqual(self.r.displayed(bars,self.now)[1]['close'],99)
        self.reader.assert_called_once();self.publish.assert_called_once()
    async def test_gaps_retried_without_making_up_prices(self):
        self.reader.return_value=[self.rows[0],self.rows[2]]
        self.r.displayed([],self.now);await self.r.task
        self.assertEqual([b['time'] for b in self.r.displayed([],self.now)],[self.start,self.start+120])
    async def test_complete_native_no_remote_read(self):
        bars=[self.native(i,10) for i in range(4)]
        self.assertIs(self.r.displayed(bars,self.now),bars);self.assertIsNone(self.r.task)
        self.reader.assert_not_called()
    async def test_drop_late_reply_after_account_or_subscription_change(self):
        self.r.displayed([],self.now);self.current.return_value=False;await self.r.task
        self.assertFalse(self.r.extra);self.publish.assert_not_called()
    async def test_permissions_delayed_quotes_and_paper_never_trigger_secondary(self):
        for key,value in [('history_permission_denied',True),('permission_errors',{'Last':'denied'})]:
            self.state[key]=value;self.r.check_at=0;self.r.displayed([],self.now);self.state.pop(key)
        self.state['ticker'].marketDataType=3;self.r.check_at=0;self.r.displayed([],self.now)
        self.state['ticker'].marketDataType=1;self.state['conn'].account_id='DU_LOCAL';self.r.check_at=0;self.r.displayed([],self.now)
        self.reader.assert_not_called()
    async def test_provider_failure_retains_native_and_bounds_retry(self):
        self.reader.side_effect=OSError('down')
        bars=[self.native(2,43)]
        self.r.displayed(bars,self.now);await self.r.task
        self.assertIs(self.r.displayed(bars,self.now+50),bars);self.reader.assert_called_once()
    async def test_exclude_unfinished_and_refuse_bad_or_duplicate_ohlc(self):
        self.assertEqual(len(closed_minutes(self.rows,self.start,self.start+180)),3)
        for bad in [self.rows[:1]*2,[dict(self.rows[0],l=80)],[dict(self.rows[0],t=self.start*1000+1)]]:
            with self.assertRaises(ValueError):closed_minutes(bad,self.start,self.start+180)
        self.assertTrue(eligible(self.contract))
        self.assertTrue(eligible(Future('MES','20261218','CME',conId=1,localSymbol='MESZ6',currency='USD')))
        self.assertFalse(eligible(Stock('TQQQ','SMART','USD',conId=7)))
        for origin in ('http://localhost:5000','https://elsewhere.example','https://user:pass@localhost'):
            with self.assertRaises(ValueError):IBWebHistory(origin)


class HistoryWireTests(IsolatedAsyncioTestCase):
    @staticmethod
    def serve(replies):
        import io
        import json
        http = Mock()
        http.open.side_effect = [io.BytesIO(json.dumps(reply).encode()) for reply in replies]
        return http

    def test_only_same_selected_account_reads_exact_contract_and_last_minutes(self):
        from urllib.parse import urlsplit, parse_qs
        acct = dict(accounts=['U_LOCAL'], selectedAccount='U_LOCAL')
        reader = IBWebHistory('https://localhost:5999')
        for symbol, local, venue, outside in [('QQQ','QQQ','SMART',False),('MNQ','MNQZ6','CME',True)]:
            payload = dict(symbol=local, conid=9, barLength=60, outsideRth=outside,
                           mktDataDelay=0, mdAvailability='S', data=[{}])
            http = self.serve([acct,payload,acct])
            with patch('api.services.chart_rth_backfill.build_opener', return_value=http):
                self.assertEqual(reader('U_LOCAL',9,symbol,local,venue),[{}])
            urls = [urlsplit(c.args[0]) for c in http.open.call_args_list]
            self.assertEqual([u.path for u in urls],
                             ['/v1/api/iserver/accounts','/v1/api/iserver/marketdata/history','/v1/api/iserver/accounts'])
            self.assertEqual(parse_qs(urls[1].query), dict(conid=['9'], period=['1d'], bar=['1min'],
                             source=['Last'], exchange=[venue], outsideRth=[str(outside).lower()]))
            self.assertTrue(all(c.kwargs['timeout'] == 4 for c in http.open.call_args_list))

    def test_mismatched_account_metadata_or_contract_is_discarded(self):
        good = dict(accounts=['U_LOCAL'], selectedAccount='U_LOCAL')
        foreign = dict(accounts=['U_LOCAL','DU_OTHER'], selectedAccount='DU_OTHER')
        base = dict(symbol='QQQ', conid=9, barLength=60, outsideRth=False,
                    mktDataDelay=0, mdAvailability='R', data=[])
        for responses in ([foreign],[good,base,foreign],[[]],
                          *([good,dict(base,**bad),good] for bad in [
                              {'source':'Midpoint'}, {'conid':10}, {'symbol':'TQQQ'},
                              {'barLength':300}, {'outsideRth':True}, {'mdAvailability':'ZS'},
                              {'mktDataDelay':900}, {'data':None}])):
            http = self.serve(responses)
            with patch('api.services.chart_rth_backfill.build_opener',return_value=http):
                with self.assertRaises(ValueError):
                    IBWebHistory('https://localhost')('U_LOCAL',9,'QQQ','QQQ','SMART')
            self.assertEqual(http.open.call_count,len(responses))
