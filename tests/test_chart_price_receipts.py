"""Broker callback replay for price edits from the chart. No broker connection."""
import copy
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tests import test_chart_order_tif as fixtures


class ChartPriceReceiptTests(unittest.TestCase):
    def setUp(self):
        f = self.f = fixtures.TIFTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.ib = f.conn.ib
        self.order = copy.deepcopy(f.order)
        self.order.lmtPrice = 12
        self.ib.reqOpenOrders = self.read = Mock(wraps=f.read)

    def edit(self):
        self.f.service.modify_exit(self.f.conn, self.f.trade, self.order, 'lmtPrice')

    def receipt(self, order, status='Submitted'):
        self.ib.wrapper.openOrder(order.orderId, self.f.contract, order, SimpleNamespace(status=status))

    def test_direct_working_receipt_needs_no_snapshot(self):
        self.edit()
        self.read.assert_not_called()
        self.assertEqual([vars(o) for o in self.f.writes], [vars(self.order)])

    def test_event_after_send_beats_account_wide_read(self):
        self.f.ack = False
        self.ib.sleep = lambda _: self.receipt(self.order)
        self.edit()
        self.read.assert_not_called()
        self.assertEqual(len(self.f.writes), 1)

    def test_old_raw_terms_win_over_optimistic_sdk_price(self):
        self.f.ack = False
        # The snapshot contains a real callback at the OLD price, but returns the
        # same SDK Trade that placeOrder has already updated to the NEW price.
        with patch('time.monotonic', side_effect=iter(range(50))):
            with self.assertRaisesRegex(RuntimeError, 'not confirmed'):
                self.edit()
        self.assertGreaterEqual(self.read.call_count, 1)
        self.assertEqual(len(self.f.writes), 1)

    def test_foreign_same_order_id_cannot_confirm(self):
        self.f.ack = False
        foreign = copy.deepcopy(self.order)
        foreign.permId += 1
        foreign.clientId += 1
        self.ib.sleep = lambda _: self.receipt(foreign)
        def foreign_snapshot():
            self.receipt(foreign)
            return [self.f.trade]
        self.read.side_effect = foreign_snapshot
        with patch('time.monotonic', side_effect=iter(range(50))):
            with self.assertRaisesRegex(RuntimeError, 'not confirmed'):
                self.edit()
        self.assertEqual(len(self.f.writes), 1)

    def test_latest_receipt_and_rejection_take_precedence(self):
        f = self.f
        def superseded(contract, order):
            f.writes.append(order)
            self.receipt(order)
            self.receipt(f.order)
        self.ib.placeOrder = superseded
        with patch('time.monotonic', side_effect=iter(range(50))):
            with self.assertRaisesRegex(RuntimeError, 'not confirmed'):
                self.edit()
        self.assertEqual(len(f.writes), 1)

        def rejected(contract, order):
            f.writes.append(order)
            self.receipt(order)
            f.trade.log.append(SimpleNamespace(errorCode=201))
        self.ib.placeOrder = rejected
        with self.assertRaisesRegex(ValueError, 'rejected'):
            self.edit()
        self.assertEqual(len(f.writes), 2)

    def test_snapshot_still_confirms_if_no_unsolicited_callback_arrives(self):
        self.f.ack = False
        def snapshot():
            self.receipt(self.order)
            return [self.f.trade]
        self.read.side_effect = snapshot
        self.edit()
        self.assertEqual(self.read.call_count, 1)
        self.assertEqual(len(self.f.writes), 1)


class ChartPriceRecoveryTests(unittest.TestCase):
    def test_only_the_same_still_unfilled_parent_releases_a_lost_drag(self):
        from tests.test_paper_entry_edit import EntryEditTests
        from api.services.paper_chart import PaperChart
        f = EntryEditTests()
        f.setUp()
        self.addCleanup(f.tearDown)
        f.submit(quantity=2)
        order = f.trades[0]
        old = copy.deepcopy(order)
        old.orderStatus.remaining = 2
        def interrupted(conn, trade, amended, field):
            conn.ib.placeOrder(trade.contract, amended)
            raise RuntimeError('Lost confirmation')
        with patch.object(f.service, 'modify_exit', side_effect=interrupted):
            outcome = f.edit(price=10.25)
        self.assertEqual(outcome['status'], 'unknown')
        request = f.service.group('DU_TEST', 7)['pending_edit']
        writes = f.conn.ib.placeOrder.call_count
        restarted = PaperChart(f.service.path)
        def check():
            return restarted.request_status(f.conn, 7, request)
        for change in ('absent', 'client', 'permanent', 'partial', 'resized', 'duplicate'):
            with self.subTest(change=change):
                observed = copy.deepcopy(old)
                if change == 'client': observed.order.clientId += 1
                if change == 'permanent': observed.order.permId += 1
                if change == 'partial':
                    observed.orderStatus.filled = 1; observed.orderStatus.remaining = 1
                if change == 'resized': observed.order.totalQuantity = 3
                rows = [] if change == 'absent' else [observed] * (2 if change == 'duplicate' else 1)
                f.conn._bounded_order_read.side_effect = lambda *a, **k: rows
                self.assertEqual(check(), {'confirmed': False, 'status': 'unknown'})
                self.assertEqual(restarted.group('DU_TEST', 7)['pending_edit'], request)
        # IB retained the previous price. The read resolves the request but never resends it.
        f.conn.ib.wrapper = SimpleNamespace(openOrder=lambda *args: None)
        def raw_snapshot(raw):
            f.conn.ib.wrapper.openOrder(raw.orderId, old.contract, raw, old.orderStatus)
            return [order]  # SDK still shows the locally requested new price.
        conflicting = copy.deepcopy(old.order)
        conflicting.lmtPrice += 1
        f.conn._bounded_order_read.side_effect = lambda *a, **k: raw_snapshot(conflicting)
        self.assertEqual(check(), {'confirmed': False, 'status': 'unknown'})
        f.conn._bounded_order_read.side_effect = lambda *a, **k: raw_snapshot(old.order)
        self.assertEqual(check(), {'confirmed': True, 'status': 'reconciled'})
        self.assertEqual(check(), {'confirmed': True, 'status': 'reconciled'})
        self.assertEqual(f.conn.ib.placeOrder.call_count, writes)
        f.conn.ib.cancelOrder.assert_not_called()
