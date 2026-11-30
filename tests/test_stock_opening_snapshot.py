"""Recover a separately observed stock holding only after old groups are settled."""
import json
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace as S
from unittest.mock import patch
from uuid import uuid4

from ib_async import Execution, LimitOrder, OrderStatus, Trade
from api.services.paper_chart import PaperChart
from tests import test_paper_chart as fixtures


class StockOpeningSnapshotTests(unittest.TestCase):
    tearDown = fixtures.PaperChartTests.tearDown

    def setUp(self):
        fixtures.PaperChartTests.setUp(self)
        self.conn.ib.client.clientId = 71
        self.account = self.conn.account_id

    def history(self, live=False):
        if live:
            self.conn.account_id = self.account = 'U_TEST'
            self.conn.port = 4001
            self.conn.ib.managedAccounts.return_value = [self.account]
            config = patch('api.routes.account.profiles', return_value={'live': {
                'account_id': self.account, 'chart_stocks_live_enabled': True}})
            config.start()
            self.addCleanup(config.stop)
        self.pos = S(account=self.account, contract=self.contract, position=200, avgCost=501.25)
        self.conn.ib.positions.return_value = [self.pos]
        self.conn._bounded_order_read.side_effect = lambda fn, **kw: (
            [self.pos] if fn == self.conn.ib.reqPositions else self.conn.ib.openTrades())
        self.old = []
        for oid in (1, 2):
            rid = str(uuid4())
            ref = 'WheelPaper:' + rid
            group = dict(ref=ref, side=1, ids={'entry':oid}, perms={'entry':1000+oid})
            scoped = PaperChart(self.service.path, str(uuid4()))
            scoped.save_group(self.account, 7, group)
            self.old.append(scoped)
            trade = Trade(self.contract, LimitOrder('BUY', 10, 500, account=self.account,
                orderId=oid, permId=1000+oid, orderRef=ref, clientId=71),
                OrderStatus(status='Cancelled', filled=0))
            self.trades.append(trade)
            result = {'status':'unknown','awaiting_broker':True,'state':{'order_ref':ref,
                      'orders':[{'order_id':oid,'role':'entry','filled':0,'status':'PendingSubmit'}]}}
            with self.service.database() as db:
                db.execute('INSERT INTO chart_paper_requests VALUES(?,?,?,?)',
                           (rid,self.account,json.dumps({'action':'submit','con_id':7}),json.dumps(result)))

    def assert_holding(self):
        state = self.service.state(self.conn, 7)
        self.assertTrue(state['known'], state.get('group_attribution'))
        self.assertEqual((state['position'],state['entry'],state['account_position']), (200,501.25,200))
        self.assertTrue(state['add_allowed'])
        self.assertEqual([c.state(self.conn,7)['position'] for c in self.old], [0,0])
        return state

    def test_paper_reconnect_and_independent_buy(self):
        self.history()
        state = self.assert_holding()
        self.trades.clear()
        reads = self.conn._bounded_order_read.call_count
        self.assertEqual(self.assert_holding()['order_ref'], state['order_ref'])
        self.assertEqual(reads, self.conn._bounded_order_read.call_count)
        self.conn.ib.placeOrder.assert_not_called()
        self.conn.ib.cancelOrder.assert_not_called()
        scoped = PaperChart(self.service.path,str(uuid4()))
        result = scoped.execute(self.conn,7,dict(action='submit', request_id=str(uuid4()),
                                                 side=1,quantity=400,entry=500,entry_type='LMT'))
        self.assertTrue(result['success'],result)
        self.assertEqual([(t.order.action,t.order.totalQuantity) for t in self.trades], [('BUY',400)])

    def test_add_then_fill_and_restart_preserves_the_opening_and_cost(self):
        self.history()
        state = self.assert_holding()
        place = self.conn.ib.placeOrder.side_effect

        def assign_identity(contract, order):
            order.clientId = 71
            order.permId = 2000 + order.orderId
            return place(contract, order)

        self.conn.ib.placeOrder.side_effect = assign_identity
        body = dict(request_id=str(uuid4()), action='add', side=1, quantity=400,
                    expected_ref=state['order_ref'], expected_position=200, entry_type='MKT')
        result = self.service.execute(self.conn,7,body)
        self.assertTrue(result['success'],result)
        self.service.execute(self.conn,7,body)
        self.conn.ib.placeOrder.assert_called_once()
        trade = self.trades[-1]
        self.assertEqual((trade.order.action,trade.order.totalQuantity),('BUY',400))
        self.pos.position = 600
        stamp = datetime.now(timezone.utc)
        execution = Execution(execId='fixture.01.01', acctNumber=self.account, clientId=71,
                              orderId=trade.order.orderId, permId=trade.order.permId, orderRef=trade.order.orderRef,
                              side='BOT', shares=400, price=510, time=stamp)
        self.conn.ib.fills.return_value = [S(contract=self.contract, execution=execution, time=stamp)]
        trade.orderStatus.status='Filled'
        trade.orderStatus.filled=400
        trade.orderStatus.avgFillPrice=510
        self.service.state(self.conn,7)
        self.trades.clear()
        self.conn.ib.fills.return_value=[]
        restored = PaperChart(self.service.path).state(self.conn,7)
        self.assertTrue(restored['known'], restored.get('sync_error'))
        self.assertEqual((restored['position'],restored['account_position']), (600,600))
        self.assertAlmostEqual(restored['entry'], (200*501.25+400*510)/600)
        self.assertEqual([c.state(self.conn,7)['position'] for c in self.old], [0,0])

    def test_live_fixture_and_reappearing_order(self):
        self.history(live=True)
        self.assert_holding()
        self.trades[0].orderStatus.status = 'Submitted'
        self.assertFalse(self.service.state(self.conn,7)['known'])
        self.conn.ib.placeOrder.assert_not_called()
        self.conn.ib.cancelOrder.assert_not_called()

    def test_pending_cancel_and_unidentified_write_stay_blocked(self):
        self.history()
        self.trades[0].orderStatus.status='PendingCancel'
        self.assertFalse(self.service.state(self.conn,7)['known'])
        self.trades[0].orderStatus.status='Cancelled'
        with self.service.database() as db:
            db.execute('INSERT INTO chart_paper_requests VALUES(?,?,?,NULL)',
                       ('in-flight',self.account,json.dumps({'con_id':7,'action':'add'})))
        self.assertFalse(self.service.state(self.conn,7)['known'])
        self.assertIsNone(self.service.group(self.account,7))

    def test_position_changes_during_read(self):
        self.history()
        changed = S(account=self.account, contract=self.contract, position=300, avgCost=501.25)
        self.conn._bounded_order_read.side_effect = lambda fn, **kw: (
            [changed] if fn == self.conn.ib.reqPositions else [])
        self.assertFalse(self.service.state(self.conn,7)['known'])
        self.assertIsNone(self.service.group(self.account,7))
