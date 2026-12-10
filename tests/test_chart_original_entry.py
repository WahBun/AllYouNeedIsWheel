"""Broker callback fixtures only. These tests never open a broker connection."""
import copy
import unittest
from uuid import uuid4
from types import SimpleNamespace
from tests import test_chart_order_tif as fixtures
from api.services.chart_original_entry import amend, descriptor, reconcile


class OriginalEntryTests(unittest.TestCase):
    def setUp(self):
        f = fixtures.TIFTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.f = f
        f.order.parentId, f.order.ocaGroup, f.order.ocaType = 0, '', 0
        f.trade.order = copy.deepcopy(f.order)
        f.trade.orderStatus.remaining = 2
        f.group = dict(ref=f.order.orderRef, side=-1, ids={'entry': 17}, perms={'entry': 91})
        f.service.save_group('DU_TEST', 7, f.group)
        self.wanted = dict(price=11.25, quantity=3, tif='DAY')
        self.body = dict(action='amend_original_entry', expected_ref=f.group['ref'], **self.wanted, **self.cap())

    def cap(self):
        f = self.f
        return descriptor(f.conn, 'DU_TEST', 7, f.group, f.trade)

    def change(self, **updates):
        f = self.f
        return amend(f.service, f.conn, 'DU_TEST', 7, f.group, dict(self.body, **updates), str(uuid4()), self.wanted)

    def check(self):
        f = self.f
        return reconcile(f.conn, 'DU_TEST', 7, self.body, f.group)

    def test_one_original_order_only_three_terms_changed(self):
        f = self.f
        expected = copy.deepcopy(f.order)
        expected.lmtPrice, expected.totalQuantity, expected.tif = 11.25, 3, 'DAY'
        self.assertTrue(self.change()['success'])
        self.assertEqual([vars(o) for o in f.writes], [vars(expected)])
        self.assertNotIn('pending_edit', f.service.group('DU_TEST', 7))

    def test_changed_or_foreign_identity_never_written(self):
        for key, value in [('order_id', 19), ('perm_id', 3), ('client_id', 99), ('expected_ref','other')]:
            with self.subTest(key=key), self.assertRaises(ValueError): self.change(**{key:value})
        self.f.order.lmtPrice = 12
        with self.assertRaises(ValueError): self.change()
        self.assertEqual(self.f.writes, [])

    def test_fill_cancel_or_new_child_during_read_prevents_send(self):
        f = self.f
        for status in ('Filled', 'PendingCancel', 'Cancelled'):
            f.trade.orderStatus.status = status
            with self.subTest(status=status), self.assertRaises(ValueError): self.change()
        f.trade.orderStatus.status = 'Submitted'
        f.trade.orderStatus.filled = 1
        with self.assertRaises(ValueError): self.change()
        f.trade.orderStatus.filled = 0
        child = copy.deepcopy(f.trade); child.order.parentId = 17
        f.conn.ib.openTrades = lambda: [f.trade, child]
        self.assertIsNone(self.cap())
        with self.assertRaises(ValueError): self.change()
        self.assertFalse(f.writes)

    def test_timeout_reconciles_only_raw_terms_not_sdk_or_unchanged_price(self):
        f = self.f
        f.ack = False
        with self.assertRaises(RuntimeError): self.change()
        self.assertEqual(len(f.writes), 1)
        self.assertIn('pending_edit', f.service.group('DU_TEST', 7))
        self.assertEqual(self.check(), 'reconciled')
        f.order.lmtPrice = 11.25
        self.assertIsNone(self.check())
        f.order.totalQuantity, f.order.tif = 3, 'DAY'
        self.assertEqual(self.check(), 'acknowledged')
        self.assertEqual(len(f.writes), 1)

    def test_linked_group_retains_legacy_path(self):
        f = self.f
        f.group['ids']['sl'] = 20
        self.assertIsNone(self.cap())
        with self.assertRaises(ValueError): self.change()
        self.assertFalse(f.writes)

    def test_route_and_account_scope(self):
        f = self.f
        f.conn.readonly = True
        with self.assertRaises(ValueError): self.change()
        f.conn.readonly = False
        f.contract.exchange = 'OVERNIGHT'
        self.assertIsNone(self.cap())
        self.assertFalse(f.writes)


class JournalEntryTests(unittest.TestCase):
    def test_from_group_state_through_write_and_repeated_request(self):
        from tests.test_paper_entry_edit import EntryEditTests
        f = EntryEditTests()
        f.setUp()
        self.addCleanup(f.tearDown)
        f.conn.client_id = 0
        _, created = f.submit(sl=None, tp=None, quantity=2)
        self.assertTrue(created['success'])
        t, = f.trades
        t.orderStatus.remaining = 2
        state = f.service.state(f.conn, 7)
        token = state['original_entry']
        body = dict(action='amend_original_entry', request_id=str(uuid4()), expected_ref=state['order_ref'],
                    expected_snapshot=state['edit_snapshot'], quantity=3, tif='GTC', price=10.25, **token)
        f.conn.ib.wrapper = SimpleNamespace(openOrder=lambda *args: None)
        def open_orders(request, *args, **kw):
            if request == f.conn.ib.reqOpenOrders:
                f.conn.ib.wrapper.openOrder(t.order.orderId, t.contract, t.order, t.orderStatus)
                return [t]
            return []
        f.conn._bounded_order_read.side_effect = open_orders
        def place(contract, order):
            self.assertEqual(order.orderId, token['order_id'])
            self.assertEqual(order.permId, token['perm_id'])
            t.order = copy.deepcopy(order); t.orderStatus.remaining = 3
            f.conn.ib.wrapper.openOrder(order.orderId, contract, order, t.orderStatus)
            return t
        f.conn.ib.placeOrder.reset_mock()
        f.conn.ib.placeOrder.side_effect = place
        result = f.service.execute(f.conn, 7, body)
        self.assertEqual(result['status'], 'acknowledged', result)
        self.assertEqual(result['state']['original_entry']['expected'], dict(price=10.25, quantity=3, tif='GTC'))
        self.assertTrue(f.service.execute(f.conn, 7, body)['success'])
        self.assertTrue(f.service.request_status(f.conn, 7, body['request_id'])['confirmed'])
        f.conn.ib.placeOrder.assert_called_once(); f.conn.ib.cancelOrder.assert_not_called()

    def test_protection_changed_after_release_cannot_move_replacement(self):
        from tests.test_paper_entry_edit import EntryEditTests
        f = EntryEditTests(); f.setUp(); self.addCleanup(f.tearDown)
        _, created = f.submit()
        state = created['state']; row = next(r for r in state['orders'] if r['role']=='sl')
        f.conn.ib.placeOrder.reset_mock()
        body = dict(action='amend', request_id=str(uuid4()), expected_ref=state['order_ref'], role='sl',
                    price=8.75, reviewed_legs=[[row['order_id'], row['price']-1, row['quantity'], 0]])
        self.assertEqual(f.service.execute(f.conn, 7, body)['status'], 'rejected')
        f.conn.ib.placeOrder.assert_not_called()

    def test_confirmed_break_even_rechecks_reviewed_price_before_write(self):
        from tests.test_paper_entry_edit import EntryEditTests
        f = EntryEditTests(); f.setUp(); self.addCleanup(f.tearDown)
        f.submit()
        f.conn.ib.positions.return_value = [SimpleNamespace(account='DU_TEST', contract=f.contract, position=1, avgCost=10)]
        f.trades[0].orderStatus.avgFillPrice = 10
        f.trades[0].orderStatus.status = 'Filled'
        state = f.service.state(f.conn, 7)
        body = dict(action='be', expected_ref=state['order_ref'], expected_position=state['position'],
                    expected_snapshot=state['edit_snapshot'])
        f.conn.ib.placeOrder.reset_mock()
        stale = f.service.execute(f.conn, 7, dict(body, request_id=str(uuid4()), reviewed_be_price=10.5))
        self.assertEqual(stale['status'], 'rejected', stale)
        f.conn.ib.placeOrder.assert_not_called()
        good = f.service.execute(f.conn, 7, dict(body, request_id=str(uuid4()), reviewed_be_price=10.25))
        self.assertTrue(good['success'], good)
        f.conn.ib.placeOrder.assert_called_once()
        self.assertEqual(f.trades[2].order.auxPrice, 10.25)
