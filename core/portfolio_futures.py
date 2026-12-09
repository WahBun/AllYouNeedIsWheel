"""Quote the held futures contract, including when IB omits its exchange."""
import asyncio
import copy
import logging
import math
import time

from ib_async import Contract

logger = logging.getLogger(__name__)


async def _resolve_venue(ib, cid, entry):
    try:
        details = await asyncio.wait_for(
            ib.reqContractDetailsAsync(Contract(secType='FUT', conId=cid)), 5)
        venues = {d.contract.exchange for d in details if d.contract.conId == cid
                  and d.contract.secType == 'FUT' and d.contract.exchange}
        if len(venues) == 1:
            entry['venue'] = venues.pop()
    except Exception as error:
        logger.debug('Venue unavailable for held future %s: %s', cid, type(error).__name__)


def quote_contract(conn, held, *, resolve):
    cid = getattr(held, 'conId', 0)
    if not cid or cid <= 0:
        return None
    if getattr(held, 'exchange', ''):
        return held
    venue = getattr(held, 'primaryExchange', '')
    if not venue:
        entry = conn._portfolio_future_routes.get(cid)
        venue = entry and entry.get('venue')
        if not venue:
            now = time.monotonic()
            if resolve and (not entry or (entry['task'].done() and now >= entry['retry_at'])):
                entry = conn._portfolio_future_routes[cid] = {'retry_at': now + 60}
                entry['task'] = asyncio.get_event_loop().create_task(_resolve_venue(conn.ib, cid, entry))
            return None
    routed = copy.copy(held)
    routed.exchange = venue
    return routed


def position_key(contract):
    return f'FUT_{contract.conId}' if contract.conId else (contract.localSymbol or contract.symbol)


def valuation(price, quantity, cost, contract, market_value, pnl):
    try:
        multiplier = float(contract.multiplier)
    except (AttributeError, TypeError, ValueError):
        multiplier = 0
    if price is not None and math.isfinite(multiplier) and multiplier > 0:
        # Price is in points; IB's average cost already includes the multiplier.
        market_value = quantity * price * multiplier
        if cost is not None:
            pnl = (price * multiplier - cost) * quantity
    return market_value, pnl


def sample_cached_futures(conn, portfolio):
    """A summary refresh may sample an existing stream but never open one."""
    for row in portfolio['positions'].values():
        if row['security_type'] != 'FUT':
            continue
        held = row['contract']
        routed = quote_contract(conn, held, resolve=False)
        if routed is None or not conn.has_market_subscription(routed):
            continue
        ticker = conn._market_ticker_cache[conn._market_ticker_key(routed)]['ticker']
        price = conn._ticker_price(ticker)
        if price is None:
            continue
        # Summary rows are already converted into the reporting currency.
        row['market_price'] = conn._convert_to_usd(price, held.currency or 'USD')
        row['market_value'], row['unrealized_pnl'] = valuation(
            row['market_price'], row['shares'], row['avg_cost'], held,
            row['market_value'], row['unrealized_pnl'])
