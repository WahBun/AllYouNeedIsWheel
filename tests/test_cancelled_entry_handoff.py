import json
import unittest
from copy import deepcopy
from types import SimpleNamespace as Record
from uuid import uuid4

from ib_async import Stock
from api.services.paper_chart import PaperChart
import test_live_option_entry as live


class CancelledEntryHandoffTests(unittest.TestCase):
    def setUp(self):
        self.case = live.LiveOptionEntryTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.f = self.case.f
        self.account = 'U_TEST'

    def prepare_order(self):
        f = self.f
        f.conn.ib.client.clientId = 71
        self.case.positions.append(Record(account=self.account, contract=Stock('TEST', 'SMART', 'USD'),
                                          position=200, avgCost=50))
        place = f.conn.ib.placeOrder.side_effect
        def send(contract, order):
            trade = place(contract, order)
            order.clientId = 71
            if not hasattr(self, 'old'):
                order.permId = 810
            else:
                trade.orderStatus.status = 'PendingSubmit'
            return trade
        f.conn.ib.placeOrder.side_effect = send
        def sell(price):
            return self.case.body(side=-1, quantity=2, entry=price, tp=None, sl=None)
        old = f.service.execute(f.conn, 7, sell(7.5))['state']
        cancel = dict(action='edit_entry', cancel=True, request_id=str(uuid4()), expected_ref=old['order_ref'],
                      expected_snapshot=old['edit_snapshot'])
        receipt = f.service.execute(f.conn, 7, cancel)
        self.assertTrue(receipt['success'], receipt)
        self.assertEqual(receipt['state']['orders'][0]['status'], 'Cancelled', receipt)
        self.old = f.trades.pop()
        self.cancel = cancel['request_id']
        # A later session has the permanent-ID order terms, but IB no longer
        # includes yesterday's cancelled order in its completed-orders window.
        with f.service.database() as db:
            db.execute('CREATE TABLE IF NOT EXISTS chart_broker_terms(account,con_id,perm_id,action)')
            db.execute('INSERT INTO chart_broker_terms VALUES(?,?,?,?)', (self.account,7,810,'SELL'))
            db.execute('CREATE TABLE IF NOT EXISTS chart_execution_marks(account,con_id,exec_id,group_id,side,quantity)')
        body = sell(10)
        reply = f.service.execute(f.conn, 7, body)
        self.assertEqual(reply['status'], 'unknown', reply)
        trade = f.trades[0]
        trade.order.permId = 950
        trade.orderStatus.status, trade.orderStatus.remaining = 'Submitted', 2
        f.conn.ib.placeOrder.side_effect = place
        f.conn.ib.placeOrder.reset_mock()
        f.conn.ib.cancelOrder.reset_mock()
        f.service = PaperChart(f.service.path)
        return trade, body['request_id']

    def test_reconnect_confirms_only_new_order_and_can_amend_once(self):
        trade, pending = self.prepare_order()
        f = self.f
        self.assertTrue(f.service.request_status(f.conn, 7, pending, 'live')['confirmed'])
        state = f.service.state(f.conn, 7)
        self.assertTrue(state['entry_editable'], state.get('sync_error'))
        f.conn.ib.placeOrder.assert_not_called()
        edit = dict(action='edit_entry', price=10.25, expected_snapshot=state['edit_snapshot'],
                    expected_ref=state['order_ref'], request_id=str(uuid4()))
        for _ in range(2):
            self.assertTrue(f.service.execute(f.conn, 7, edit)['success'])
        f.conn.ib.placeOrder.assert_called_once()
        f.conn.ib.cancelOrder.assert_not_called()
        self.assertEqual((trade.order.permId, trade.order.lmtPrice), (950, 10.25))

    def test_old_order_reappears_working(self):
        _, pending = self.prepare_order()
        self.old.orderStatus.status = 'Submitted'
        self.f.trades.append(self.old)
        self.assertFalse(self.f.service.request_status(self.f.conn, 7, pending)['confirmed'])
        self.assertFalse(self.f.service.state(self.f.conn, 7)['entry_editable'])

    def test_current_order_requires_permanent_identity(self):
        trade, pending = self.prepare_order()
        trade.order.permId = 0
        self.assertFalse(self.f.service.request_status(self.f.conn, 7, pending)['confirmed'])
        self.assertFalse(self.f.service.state(self.f.conn, 7)['entry_editable'])
        self.f.conn.ib.placeOrder.assert_not_called()

    def test_unproven_or_contradictory_cancellation_stays_unknown(self):
        _, pending = self.prepare_order()
        f = self.f
        with f.service.database() as db:
            initial = json.loads(db.execute('SELECT result FROM chart_paper_requests WHERE id=?',(self.cancel,)).fetchone()[0])
        for label in ('partial', 'pending', 'wrong order', 'missing', 'unexpected execution'):
            with self.subTest(label=label):
                result = deepcopy(initial)
                if label == 'partial':
                    result['state']['orders'][0]['filled'] = 1
                elif label == 'pending':
                    result['awaiting_broker'] = True
                elif label == 'wrong order':
                    result['state']['orders'][0]['order_id'] += 1
                with f.service.database() as db:
                    db.execute('UPDATE chart_paper_requests SET result=? WHERE id=?',
                               (None if label == 'missing' else json.dumps(result), self.cancel))
                    if label == 'unexpected execution':
                        db.execute('INSERT INTO chart_execution_marks VALUES(?,?,?,?,?,?)',
                                   (self.account,7,'earlier.01','perm:810','SELL',1))
                self.assertFalse(f.service.request_status(f.conn, 7, pending)['confirmed'])
                self.assertFalse(f.service.state(f.conn, 7)['entry_editable'])
        f.conn.ib.placeOrder.assert_not_called()
        f.conn.ib.cancelOrder.assert_not_called()
