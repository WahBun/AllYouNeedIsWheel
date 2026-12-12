import asyncio
from datetime import datetime, timezone, timedelta
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from ops import gateway_history_watchdog as h
from ops import gateway_session_watchdog as s


REAL_TRADING_WINDOW = h.trading_window


class HistoryTests(unittest.TestCase):
    def test_trading_dates_include_premarket_and_skip_holidays_and_weekends(self):
        sample = lambda t: h.trading_window(datetime.fromisoformat(t).timestamp())
        self.assertIsNone(sample('2026-11-26T10:00:00-05:00'))
        self.assertIsNone(sample('2026-12-12T10:00:00-05:00'))
        self.assertEqual(sample('2026-11-30T07:19:00-05:00').isoformat(), '2026-11-27T18:00:00+00:00')
        self.assertEqual(sample('2026-07-06T09:00:00-04:00').date().isoformat(), '2026-07-02')

    def test_deadline_gaps_changes_and_rearming(self):
        inc = {}
        def read(t, kind='stalled', scope='pid1'):
            return h.decide(inc, kind, scope, t)
        for t in (0, 20, 40, 59.9):
            self.assertEqual(read(t), 'observing')
        self.assertEqual(read(60), 'restart')
        inc.update(attempted=True)
        self.assertEqual(read(120), 'awaiting_history')
        self.assertEqual(read(130, 'no_warning', 'pid2'), 'awaiting_history')
        self.assertEqual(read(150, 'bars'), 'healthy')
        for t,scope in [(160,'pid2'),(190,'pid2'),(215,'pid3'),(360,'pid3')]:
            self.assertEqual(read(t,scope=scope),'observing')
        self.assertEqual(read(380,'unknown'),'unknown')
        self.assertEqual(read(400),'observing')


class Samples(unittest.IsolatedAsyncioTestCase):
    async def test_only_real_yellow_and_timeout_count(self):
        ib = Mock()
        ib.client.isReady.return_value = True
        end = datetime(2026,12,8,21,tzinfo=timezone.utc)
        farms = h.Farms()
        ib.reqHistoricalDataAsync = AsyncMock(side_effect=asyncio.TimeoutError())
        await h.sample(ib, farms, end)
        ib.reqHistoricalDataAsync.assert_not_called()
        farms.notice(-1,2107,'inactive.apachmds')
        self.assertEqual(await h.sample(ib,farms,end),'stalled')
        farms.notice(-1,2106,'connected:ushmds')
        self.assertEqual(await h.sample(ib,farms,end),'no_warning')
        farms.notice(-1,2107,'inactive.ushmds')
        for response in ([], [SimpleNamespace(date=end-timedelta(days=2), close=99)]):
            ib.reqHistoricalDataAsync = AsyncMock(return_value=response)
            self.assertEqual(await h.sample(ib,farms,end),'unknown')
        ib.reqHistoricalDataAsync=AsyncMock(side_effect=ValueError('rejected'))
        self.assertEqual(await h.sample(ib,farms,end),'unknown')
        ib.reqHistoricalDataAsync=AsyncMock(return_value=[SimpleNamespace(date=end-timedelta(minutes=1),close=99)])
        self.assertEqual(await h.sample(ib,farms,end),'bars')


    async def test_us_disconnect_requires_a_read_failure_and_stops_on_reconnect(self):
        ib, farms = Mock(), h.Farms()
        ib.client.isReady.return_value = True
        end = datetime(2026, 12, 10, 21, tzinfo=timezone.utc)
        ib.reqHistoricalDataAsync = AsyncMock(side_effect=asyncio.TimeoutError())
        farms.notice(-1, 2106, 'HMDS data farm connection is OK:apachmds')
        farms.notice(-1, 2105, 'HMDS data farm connection is broken:euhmds')
        self.assertEqual(await h.sample(ib, farms, end), 'no_warning')
        ib.reqHistoricalDataAsync.assert_not_called()
        farms.notice(-1, 2105, 'HMDS data farm connection is broken:ushmds')
        self.assertEqual(await h.sample(ib, farms, end), 'stalled')
        ib.reqHistoricalDataAsync = AsyncMock(return_value=[
            SimpleNamespace(date=end-timedelta(minutes=1), close=634)
        ])
        self.assertEqual(await h.sample(ib, farms, end), 'bars')

        async def reconnect_during_request(*args, **kwargs):
            farms.notice(-1, 2106, 'HMDS data farm connection is OK:ushmds')
            raise asyncio.TimeoutError()

        ib.reqHistoricalDataAsync = reconnect_during_request
        self.assertEqual(await h.sample(ib, farms, end), 'unknown')
        self.assertEqual(await h.sample(ib, farms, end), 'no_warning')

    async def test_timeout_with_broker_error_does_not_count(self):
        for req, code in ((-1, 1100), (3, 162), (-1, 10197)):
            with self.subTest(code=code):
                ib, farms = Mock(), h.Farms()
                farms.notice(-1, 2107, 'inactive.apachmds')
                async def rejected(*args, **kwargs):
                    farms.notice(req, code, 'broker error')
                    raise asyncio.TimeoutError()
                ib.reqHistoricalDataAsync = rejected
                ib.client.isReady.return_value = True
                end = datetime(2026, 12, 8, 21, tzinfo=timezone.utc)
                self.assertEqual(await h.sample(ib, farms, end), 'unknown')


class Dispatch(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path=Path(folder.name)/'sessions.json'
        self.clock=1_800_000_000
        self.local={'live':['11','open'],'paper':['22','open']}
        self.rows={m:['running','complete','-','-'] for m in s.PORTS}
        self.out={'live':'stalled','paper':'bars'}
        self.current=('b'*64,1000)
        def probe(plans=None,evidence=None):
            if plans: evidence.update({m:self.out[m] for m in plans})
            return dict.fromkeys(s.PORTS,'healthy')
        self.dispatch=Mock(return_value=(True,''))
        for obj, name, value in [
            (s,'target',lambda:self.current),(s,'session_rows',lambda _,op,n:self.local if n==3 else self.rows),
            (s.gateway_dialogs,'window_counts',lambda *_:{'11':1,'22':1}),
            (s,'probes',AsyncMock(side_effect=probe)),(s,'maintenance',lambda _:None),
            (s.history,'trading_window',lambda _:datetime(2026,12,8,21,tzinfo=timezone.utc)),
            (s,'unsafe_orders',lambda _:False),(s,'run',self.dispatch),
            (s.time,'time',lambda:self.clock),(s.time,'monotonic',lambda:self.clock)]:
            stub=patch.object(obj,name,value);stub.start();self.addCleanup(stub.stop)

    def tick(self,seconds=20,check_only=False):
        s.check(self.path,check_only,scheduled=True,history_project=self.path.parent)
        self.clock+=seconds

    def test_exact_target_and_latch(self):
        for mode in s.PORTS:
            with self.subTest(mode=mode):
                self.path.unlink(missing_ok=True)
                self.dispatch.reset_mock()
                self.out=dict.fromkeys(s.PORTS,'bars');self.out[mode]='stalled'
                for _ in range(3):self.tick()
                self.dispatch.assert_not_called()
                self.tick()
                argv=self.dispatch.call_args.args[0]
                self.assertEqual(argv[:3],[s.DOCKER,'exec',self.current[0]])
                self.assertEqual(argv[-3:],['session-restart',mode,self.local[mode][0]])
                for _ in range(8): self.tick()
                self.assertEqual(self.dispatch.call_count,1)

    def test_clears_before_threshold_and_check_only_never_dispatches(self):
        for _ in range(3):self.tick()
        before=self.path.read_bytes()
        self.tick(check_only=True)
        self.assertEqual(before,self.path.read_bytes())
        self.out['live']='bars'
        self.tick()
        self.dispatch.assert_not_called()

    def test_historical_restart_is_skipped_on_weekends_and_during_maintenance(self):
        with patch.object(s.history, 'trading_window', wraps=REAL_TRADING_WINDOW), \
                patch.object(s, 'maintenance', return_value=None):
            self.clock = datetime(2026, 12, 12, 15, tzinfo=timezone.utc).timestamp()
            for _ in range(10):
                self.tick()
            self.dispatch.assert_not_called()
            self.assertTrue(all(not call.args for call in s.probes.call_args_list))

        self.path.unlink(missing_ok=True)
        self.clock = datetime(2026, 12, 14, 15, tzinfo=timezone.utc).timestamp()
        for _ in range(3):
            self.tick()
        with patch.object(s, 'maintenance', return_value='weekly'):
            for _ in range(10):
                self.tick()
        self.dispatch.assert_not_called()

    def test_restarts_blocked_by_ambiguous_order_or_auth(self):
        for _ in range(3):self.tick()
        with patch.object(s,'unsafe_orders',return_value=True):self.tick()
        self.rows['live'][1]='key'
        for _ in range(10): self.tick()
        self.dispatch.assert_not_called()

    def both_rules(self, elapsed, failures):
        import json
        from ops import paper_gateway_watchdog as paper
        self.clock = self.start + elapsed
        root = self.path.parent
        (root / 'logs').mkdir(exist_ok=True)
        (root / 'logs/paper-history-health.json').write_text(json.dumps({
            'failures': [[self.start + t, contract] for t, contract in failures]}))
        with patch.object(paper, 'paper_selected', return_value=True), patch.object(paper, 'unsafe_orders', return_value=False):
            paper.run_once(SimpleNamespace(state_dir=root, project=root, check_only=False))
        return json.loads(self.path.read_text())

    def test_yellow_then_passive_rule_at_280_seconds_and_cooldown_boundary(self):
        self.start = self.clock
        self.out = {'paper': 'stalled', 'live': 'no_warning'}
        for t in (0, 20, 40, 60):
            state = self.both_rules(t, [])
        self.assertEqual(state['paper_last_attempt'], self.start + 60)
        self.assertEqual(self.dispatch.call_args.args[0][-3:], ['session-restart', 'paper', '22'])
        self.out['paper'] = 'bars'
        self.both_rules(120, [])
        state = self.both_rules(340, [(150, 1), (240, 2), (340, 1)])
        self.assertEqual(self.dispatch.call_count, 1)
        self.assertEqual(state['paper_last_attempt'], self.start + 60)
        failures = [(1650, 1), (1740, 2), (1859, 1)]
        self.both_rules(1859, failures)
        self.assertEqual(self.dispatch.call_count, 1)
        state = self.both_rules(1860, failures)
        self.assertEqual(self.dispatch.call_count, 2)
        self.assertEqual(self.dispatch.call_args.args[0][-1], 'history')
        self.assertEqual(state['paper_last_attempt'], self.start + 1860)

    def test_passive_then_both_yellow_only_live_can_restart_during_paper_cooldown(self):
        self.start = self.clock
        self.out = dict.fromkeys(s.PORTS, 'no_warning')
        self.both_rules(0, [(-200, 1), (-100, 2), (0, 1)])
        self.assertEqual(self.dispatch.call_args.args[0][-1], 'history')
        self.out = dict.fromkeys(s.PORTS, 'stalled')
        for t in (60, 80, 100, 120, 140, 160, 180, 200):
            state = self.both_rules(t, [])
        self.assertEqual(self.dispatch.call_count, 2)
        self.assertEqual(self.dispatch.call_args.args[0][-3:], ['session-restart', 'live', '11'])
        self.assertEqual(state['paper_last_attempt'], self.start)
        self.assertEqual(state['live_last_attempt'], self.start + 120)
