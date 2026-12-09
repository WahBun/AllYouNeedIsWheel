"""Account-scoped futures and journal-owned chart stock/option Orders rows."""
import math
import asyncio
import time
import json
import sqlite3


class CompletedHistoryUnavailable(TimeoutError):
    """A broker history timeout is not an empty or complete order snapshot."""


def completed_trades(conn, account):
    cache = getattr(conn, '_futures_completed_cache', None)
    if not isinstance(cache, tuple) or cache[0] != account or time.monotonic()-cache[1] > 15:
        retry = getattr(conn, '_futures_completed_retry', None)
        pending = getattr(conn, '_completed_order_read', None)
        future = pending.get('future') if isinstance(pending, dict) else None
        # A cooldown must not hide a newly completed, still-unconsumed SDK read.
        # Only that same account/request may bypass it; never cancel or resend.
        ready = (isinstance(future, asyncio.Future) and pending.get('key') == (account, False)
                 and getattr(conn, 'account_id', None) == account
                 and pending.get('finished_at') is None
                 and future.done() and not future.cancelled() and future.exception() is None)
        if isinstance(retry, tuple) and retry[0] == account and time.monotonic() < retry[1] and not ready:
            raise CompletedHistoryUnavailable('Completed order history is temporarily unavailable; retrying shortly.')
        try:
            trades = conn._bounded_order_read(conn.ib.reqCompletedOrders, False)
        except TimeoutError:
            # A failed history read must not occupy the shared IB owner again on
            # every portfolio poll. Keep the failure explicit, never an empty
            # successful snapshot or an inferred fill/cancellation.
            conn._futures_completed_retry = (account, time.monotonic() + 15)
            raise CompletedHistoryUnavailable('Completed order history is temporarily unavailable; retrying shortly.') from None
        conn._futures_completed_retry = None
        cache = (account, time.monotonic(), list(trades or []))
        conn._futures_completed_cache = cache
    return cache[2]


def futures_orders(conn, completed=False, db_path=None, status_snapshot=None):
    if not conn or not conn.is_connected():
        return []
    account = conn._order_account()
    if not account:
        return []
    confirmed_entries = {}
    if completed:
        trades = completed_trades(conn, account) + list(conn.ib.trades())
    else:
        snapshot = status_snapshot if status_snapshot is not None else conn.get_order_status_snapshot(force_refresh=True)
        if not snapshot:
            return []
        trades = snapshot.get('authoritative_open_trades')
        for opened in trades or ():
            order, status = opened.order, opened.orderStatus
            if order.account != account or (account.startswith('DU') and opened.contract.secType != 'OPT'):
                continue
            perm = status.permId or order.permId
            key = (opened.contract.conId, perm)
            working = (not order.parentId and status.status in ('Submitted','PreSubmitted')
                       and order.permId in (0, perm))
            filled = float(status.filled or 0)
            if opened.fills:
                executions = {f.execution.execId: f.execution.shares for f in opened.fills
                              if f.execution.acctNumber == account and f.contract.conId == opened.contract.conId}
                filled = max(filled, sum(map(float, executions.values())))
                working = working and filled > 0
            terms = (order.orderRef, order.clientId, order.orderId, order.action, order.totalQuantity, filled)
            confirmed_entries.setdefault(key, set()).add(terms if working else None)
        if trades is None:
            trades = snapshot.get('trades', [])
        trades = snapshot.get('display_trades', trades)
    from api.services.chart_execution_metadata import persist_metadata
    persist_metadata(conn, db_path, account, [f for t in trades for f in t.fills], trades)
    journal = {}
    if db_path:
        with sqlite3.connect(db_path) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='chart_paper_requests'").fetchone():
                columns = {r[1] for r in db.execute('PRAGMA table_info(chart_paper_requests)')}
                result_column = 'result' if 'result' in columns else 'NULL'
                for request_id, body, encoded in db.execute(f'SELECT id,body,{result_column} FROM chart_paper_requests WHERE account=?',(account,)):
                    request = json.loads(body)
                    ref = 'WheelPaper:' + request_id
                    if request.get('action') == 'submit': journal[ref] = request
                    # A cancel/replace uses the edit request's reference. Recover
                    # ownership from the recorded broker state, not the action name.
                    state = json.loads(encoded).get('state', {}) if encoded else {}
                    if request.get('action') in ('edit_entry', 'manage_entry') and state.get('order_ref') == ref:
                        journal[ref] = dict(request, side=state.get('side'), mode=state.get('mode'))
                for table, scope in [('chart_paper_groups', "''"), ('chart_paper_independent', 'group_id')]:
                    if not db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                        continue
                    for cid, group_id, encoded in db.execute(f'SELECT con_id,{scope},orders FROM {table} WHERE account=?', (account,)):
                        group = json.loads(encoded)
                        ref = group.get('ref', '')
                        if ref.startswith('WheelPaper:'):
                            journal[ref] = dict(con_id=cid, group_id=group_id, side=group.get('side'), mode=group.get('mode'), order_ids=list(group.get('ids', {}).values()), entry_ids=[oid for role, oid in group.get('ids', {}).items() if role.split('_')[0] == 'entry'], protection_ids=[oid for role, oid in group.get('ids', {}).items() if role.split('_')[0] in ('tp','sl')])
                            journal[ref]['entry_perm'] = group.get('perms', {}).get('entry')
                            journal[ref]['tif_ids'] = [oid for role, oid in group.get('ids', {}).items()
                                if role.split('_')[0] in ('tp', 'sl', 'close') and '_retired_' not in role]
                            journal[ref]['tif_pending'] = bool(group.get('pending_tif'))
    from core.connection import IBConnection
    result = {}
    brackets = {}
    events = {}

    for trade in trades:
        c,o,s = trade.contract,trade.order,trade.orderStatus
        request = journal.get(o.orderRef)
        chart_owned = bool(request and request.get('con_id') == c.conId and c.currency == 'USD')
        # Chart-owned options carry the same edit metadata as stock/futures entries.
        # OptionsService merges these with its option feed by broker identity.
        supported = c.secType == 'FUT' or (chart_owned and
                    c.secType in ('STK', 'OPT'))
        if not supported or o.account != account:
            continue
        filled = float(s.filled or 0)
        scoped_fills = [f for f in trade.fills if f.execution.acctNumber == account and f.contract.conId == c.conId]
        fills = list({f.execution.execId: f for f in scoped_fills}.values())
        if fills:
            filled = max(filled, sum(float(f.execution.shares) for f in fills))
        if completed and not filled:
            continue
        if not completed and trade.isDone():
            continue
        perm = int(s.permId or o.permId or 0)
        prefix = {'FUT':'fut', 'STK':'stk', 'OPT':'opt'}[c.secType]
        identity = f'ib-{prefix}-{perm}' if perm else f'ib-{prefix}-{o.clientId}-{o.orderId}'
        price = o.auxPrice if o.orderType.startswith('STP') else o.lmtPrice
        price = float(price) if math.isfinite(price) and 0 < price < 1e100 else None
        average = float(s.avgFillPrice or 0)
        if not average and fills:
            average = sum(float(f.execution.price)*float(f.execution.shares) for f in fills)/sum(float(f.execution.shares) for f in fills)
        result[identity] = dict(id=identity,ticker=c.localSymbol or c.symbol,option_type=('FUTURE' if c.secType == 'FUT' else 'STOCK' if c.secType == 'STK' else 'CALL' if c.right == 'C' else 'PUT'),
            strike=c.strike,
            expiration=c.lastTradeDateOrContractMonth,action=o.action,quantity=max(float(o.totalQuantity),filled),
            premium=price,status=s.status.lower() or 'unknown',ib_status=s.status,external_ib=True,
            executed=trade.isDone(),ib_order_id=o.orderId,client_id=o.clientId,perm_id=perm,con_id=c.conId,tif='OVERNIGHT' if c.exchange == 'OVERNIGHT' else o.tif,
            filled=filled,avg_fill_price=average or None,
            fill_time=max(f.time for f in fills).isoformat() if fills else None,fill_action=o.action,
            order_type=o.orderType,currency=c.currency,contract_multiplier='1' if c.secType == 'STK' else c.multiplier)
        external_future = completed and c.secType == 'FUT' and c.currency == 'USD' and not chart_owned
        # Let the broker evidence check see duplicates and corrections before deduplication.
        metadata = IBConnection._fill_metadata(scoped_fills if external_future else fills, filled)
        result[identity].update(metadata)
        if (external_future and perm > 0 and metadata['realized_pnl'] is not None
                and metadata.get('avg_fill_price') is not None and metadata['fill_action'] == o.action
                and all(f.execution.execId and f.execution.permId == perm for f in scoped_fills)):
            # IB reports realized P&L on exits, including breakeven. The amount is already net.
            result[identity]['intent'] = 'CLOSE'
        ref = o.orderRef
        request = journal.get(ref)
        if (request and chart_owned and o.orderId in request.get('tif_ids', [])
                and not request.get('tif_pending') and o.clientId == conn.client_id and perm > 0
                and s.status in ('Submitted', 'PreSubmitted') and o.tif in ('DAY', 'GTC')
                and o.orderType in ('LMT', 'STP') and c.exchange != 'OVERNIGHT' and conn.readonly is False):
            from api.services.live_options import contract_allowed
            if (account.startswith('DU') and conn.port == 4002) or contract_allowed(conn, c):
                result[identity]['chart_tif_ref'] = ref
                result[identity]['chart_tif_group_id'] = request.get('group_id') or ''
        # Navigation ownership includes protection legs; entry-edit authority does not.
        if (request and chart_owned and o.orderId in request.get('order_ids', [])
                and account.startswith('DU') and conn.port == 4002 and conn.readonly is False):
            result[identity]['chart_navigation_group_id'] = request.get('group_id') or ''
            if o.parentId or o.orderId in request.get('protection_ids', []):
                result[identity]['chart_protection_ref'] = ref
                result[identity]['chart_protection_group_id'] = request.get('group_id') or ''

        paper_entry = (account.startswith('DU') and conn.port == 4002 and conn.readonly is False and request
                       and (o.orderId in (request.get('entry_ids') or []) or
                            (request.get('entry_ids') is None and request.get('mode') == 'overnight_entry')))
        live_entry = False
        if (chart_owned and not completed
                and request.get('entry_ids') == [o.orderId] and request.get('entry_perm') == perm and perm > 0
                and o.clientId == conn.client_id and o.permId in (0, perm)
                and confirmed_entries.get((c.conId, perm)) == {(ref, o.clientId, o.orderId, o.action, o.totalQuantity, filled)}
                and s.status in ('Submitted', 'PreSubmitted')
                and request.get('side') == {'BUY': 1, 'SELL': -1}.get(o.action) and o.action in ('BUY', 'SELL')):
            from api.services.live_options import contract_allowed
            live_allowed = not account.startswith('DU') and contract_allowed(conn, c)
            live_entry = live_allowed and filled == 0
            if (c.secType == 'OPT' and (paper_entry or live_allowed) and not o.parentId
                    and 0 < filled < o.totalQuantity and request.get('order_ids') == [o.orderId]):
                result[identity]['chart_remainder_ref'] = ref
                result[identity]['chart_group_id'] = request.get('group_id') or ''
        if chart_owned and not o.parentId and (paper_entry or live_entry):
            result[identity]['chart_con_id'] = c.conId
            result[identity]['chart_order_ref'] = ref
            result[identity]['chart_group_id'] = request.get('group_id') or ''
        if request and request.get('con_id') == c.conId and c.currency == 'USD':
            entry_action = 'BUY' if request.get('side') == 1 else 'SELL'
            result[identity]['intent'] = 'OPEN' if o.action == entry_action else 'CLOSE'
            brackets.setdefault(ref, {})[identity] = result[identity]
            events.setdefault(ref, {})[identity] = fills
    for ref, group in brackets.items():
        # Match individual execution times, including interleaved partial fills.
        ledger = []
        for identity, row in group.items():
            fills = events[ref].get(identity, [])
            for fill in fills:
                ledger.append((fill.time, fill.execution.execId, identity, float(fill.execution.shares), float(fill.execution.price)))
        size = cost = fees = 0.0
        fees_known = True
        totals = {}
        for _, _, identity, qty, price in sorted(ledger):
            row = group[identity]
            fee_known = row.get('commission_currency') == 'USD' and row.get('commission') is not None
            fee = row['commission'] * qty / row['filled'] if fee_known and row['filled'] else 0
            if row.get('intent') == 'OPEN':
                size += qty; cost += qty * price; fees += fee; fees_known = fees_known and fee_known
                continue
            if qty > size or not size:
                totals[identity] = None
                continue
            multiplier = float(row['contract_multiplier'] or 0)
            if multiplier <= 0: continue
            sign = 1 if row['action'] == 'SELL' else -1
            gross = (price - cost / size) * sign * qty * multiplier
            allocated = fees * qty / size
            total = totals.setdefault(identity, [0., 0., True])
            if total is not None:
                total[0] += gross; total[1] += allocated + fee; total[2] = total[2] and fees_known and fee_known
            cost -= cost * qty / size; fees -= allocated; size -= qty
            if size == 0: fees_known = True
        for identity, total in totals.items():
            if total is None: continue
            row = group[identity]; row['gross_pnl'] = total[0]
            if total[2]:
                row['round_trip_commission'] = total[1]; row['net_pnl'] = total[0] - total[1]
    return list(result.values())
