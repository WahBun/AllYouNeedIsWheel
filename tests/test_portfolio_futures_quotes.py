import asyncio
import unittest
from types import SimpleNamespace as S
from unittest.mock import AsyncMock, Mock, patch

from ib_async import Future, PortfolioItem, Ticker
from core.connection import IBConnection
from api.services.portfolio_service import PortfolioService


def holding(cid, month, qty):
    c = Future(symbol='MES', lastTradeDateOrContractMonth=month, multiplier='5',
               currency='USD', conId=cid)
    return PortfolioItem(c, qty, 7000, 35000 * qty, 35000, 0, 0, 'U1')


class HeldFuturesQuotes(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.items = [holding(701, '20261218', 1), holding(702, '20270319', -2)]
        self.ib = Mock()
        self.ib.managedAccounts.return_value = ['U1']
        self.ib.portfolio.return_value = self.items
        self.ib.reqContractDetailsAsync = AsyncMock(side_effect=lambda query: [
            S(contract=Future(conId=query.conId, exchange='CME'))])
        def subscribe(contract, *unused):
            self.assertEqual(contract.exchange, 'CME')
            return Ticker(contract=contract)
        self.ib.reqMktData.side_effect = subscribe
        self.conn = IBConnection(account_id='U1')
        self.conn.ib = self.ib
        self.conn._connected = True
        self.conn._select_account_info = lambda fields: {'account_id': 'U1'}
        self.svc = PortfolioService({})
        self.svc._ensure_connection = lambda: self.conn
        self.svc.connection_status = lambda unused: {'mode': 'live'}
        for p in (patch('core.connection.is_market_hours', return_value=True),
                  patch('api.services.stock_cost_service.reported_costs', return_value={}),
                  patch('api.services.portfolio_service.recorded_entry_price', return_value=None)):
            p.start()
            self.addCleanup(p.stop)

    def rows(self, *, summary=False):
        data = self.svc.get_portfolio_bootstrap() if summary else self.svc.get_live_positions()
        return {r['con_id']: (r['market_price'], r['unrealized_pnl'], r['market_value'])
                for r in data['positions']}

    async def resolved(self):
        await asyncio.gather(*(r['task'] for r in self.conn._portfolio_future_routes.values()))

    async def test_phone_live_and_bootstrap_keep_separate_months_and_reuse_stock_quote_cache(self):
        cold = {701: (7000, 0, 35000), 702: (7000, 0, -70000)}
        self.assertEqual(self.rows(summary=True), cold)
        self.ib.reqContractDetailsAsync.assert_not_called()
        self.assertEqual(self.rows(), cold)
        self.assertEqual(self.rows(), cold)
        self.ib.reqMktData.assert_not_called()
        await self.resolved()
        self.assertEqual(self.rows(), cold)  # Subscribed, no first tick yet.
        cache = self.conn._market_ticker_cache
        self.assertEqual(set(cache), {(701, '', 'CME'), (702, '', 'CME')})
        cache[(701, '', 'CME')]['ticker'].last = 7001.5
        cache[(702, '', 'CME')]['ticker'].last = 7005
        expected = {701: (7001.5, 7.5, 35007.5), 702: (7005, -50, -70050)}
        self.assertEqual(self.rows(), expected)
        self.assertEqual(self.rows(summary=True), expected)
        cache[(701, '', 'CME')]['ticker'].last = 7002
        self.assertEqual(self.rows()[701], (7002, 10, 35010))
        self.assertEqual(self.ib.reqContractDetailsAsync.await_count, 2)
        self.assertEqual(self.ib.reqMktData.call_count, 2)
        self.ib.cancelMktData.assert_not_called()
        self.assertTrue(all(not i.contract.exchange for i in self.items))
        self.ib.portfolio.return_value = [self.items[1]]
        self.assertEqual(set(self.rows()), {702})
        self.assertEqual(set(self.conn._portfolio_future_routes), {702})

    async def test_reported_venue_reuses_already_quoted_exact_contract(self):
        self.ib.portfolio.return_value = self.items[:1]
        c = self.items[0].contract
        c.primaryExchange = 'CME'
        self.conn.set_market_data_type(1)
        existing = self.conn.get_market_ticker(Future(conId=c.conId, exchange='CME'))
        existing.last = 7010
        self.assertEqual(self.rows()[701], (7010, 50, 35050))
        self.assertEqual(self.ib.reqMktData.call_count, 1)
        self.ib.reqContractDetailsAsync.assert_not_called()
        self.assertEqual(c.exchange, '')

    async def test_wrong_month_and_ambiguous_venue_keep_broker_valuation(self):
        self.ib.reqContractDetailsAsync.side_effect = lambda query: (
            [S(contract=Future(conId=702, exchange='CME'))] if query.conId == 701
            else [S(contract=Future(conId=702, exchange=v)) for v in ('A', 'B')])
        initial = self.rows()
        await self.resolved()
        self.assertEqual(self.rows(), initial)
        self.assertEqual(self.rows(summary=True), initial)
        self.assertEqual(self.ib.reqContractDetailsAsync.await_count, 2)
        self.ib.reqMktData.assert_not_called()
