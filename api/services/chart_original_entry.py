"""Identify and reconcile original chart entries using IB receipts."""
import copy
from core.order_amendments import broker_messages, broker_tif
from api.services.chart_order_tif import identity, read, terminal_status, terms

WORKING = ('Submitted', 'PreSubmitted')


def read_pending_price(conn, group, request_id):
    parents = [(key, oid) for key, oid in group.get('ids', {}).items() if key.split('_')[0] == 'entry']
    if (group.get('pending_edit') == request_id and len(parents) == 1
            and group.get('perms', {}).get(parents[0][0]) and getattr(conn.ib, 'wrapper', None) is not None):
        with broker_messages(conn, only_order_id=parents[0][1]) as records:
            return conn._bounded_order_read(conn.ib.reqOpenOrders, timeout_seconds=3), records
    return conn._bounded_order_read(conn.ib.reqOpenOrders, timeout_seconds=3), None


def confirms_working_parent(conn, account, cid, group, oid, body, snapshot, records):
    """Read-only recovery of a price drag; unchanged broker terms can also resolve it."""
    trades = [t for t in snapshot if t.order.orderId == oid and t.order.account == account
              and t.contract.conId == cid and t.order.orderRef == group.get('ref') == body.get('expected_ref')]
    expected = [r for r in body.get('expected_snapshot', []) if r.get('order_id') == oid]
    if len(trades) != 1 or len(expected) != 1:
        return False
    trade, previous = trades[0], expected[0]
    roles = [k for k, v in group.get('ids', {}).items() if v == oid and k.split('_')[0] == 'entry']
    perm = group.get('perms', {}).get(roles[0]) if len(roles) == 1 else None
    if (not perm or (trade.order.permId or trade.orderStatus.permId) != perm
            or trade.order.clientId != conn.ib.client.clientId or trade.orderStatus.status not in WORKING
            or trade.order.action != ('BUY' if group.get('side') == 1 else 'SELL')
            or trade.order.whatIf or trade.orderStatus.filled or trade.fills
            or trade.orderStatus.remaining > 0 and trade.orderStatus.remaining != previous['quantity']):
        return False
    row = (oid, trade.contract, trade.order, trade.orderStatus.status)
    if records is not None:
        matches = [r for r in records if r[0] == r[2].orderId and not r[2].whatIf and identity(r) == identity(row)]
        if not matches:
            return False
        row = matches[-1]
    actual = terms(row)
    return (row[3] in WORKING and actual['quantity'] == previous['quantity']
            and actual['price'] in (previous['price'], body.get('price', previous['price']))
            and (not previous.get('tif') or actual['tif'] == previous['tif']))


def descriptor(conn, account, cid, group, trade):
    if not trade or not group.get('ids') or group.get('mode') == 'overnight_entry':
        return None
    order, contract, status = trade.order, trade.contract, trade.orderStatus
    if (group['ids'] != {'entry': order.orderId} or (getattr(order, 'permId', 0) or 0) <= 0 or contract.conId != cid or contract.currency != 'USD'
            or contract.secType not in ('STK', 'OPT', 'FUT') or contract.exchange == 'OVERNIGHT'
            or order.account != account or order.orderRef != group.get('ref')
            or group.get('perms', {}).get('entry') not in (None, order.permId)
            or order.clientId != getattr(conn, 'client_id', None) or order.orderType not in ('LMT', 'STP')
            or order.action != ('BUY' if group.get('side') == 1 else 'SELL')
            or order.parentId or order.ocaGroup or not order.transmit or order.whatIf
            or status.status not in WORKING or status.filled or trade.fills
            or status.remaining != order.totalQuantity or status.remaining <= 0):
        return None
    if any(t.order.parentId == order.orderId and t.order.clientId == order.clientId
           and t.order.account == account and not t.isDone() for t in conn.ib.openTrades()):
        return None
    expected = terms((order.orderId, contract, order, status.status))
    expected['tif'] = broker_tif(conn, trade) or order.tif
    if expected['tif'] not in ('DAY', 'GTC'):
        return None
    return dict(order_id=order.orderId, perm_id=order.permId, client_id=order.clientId, expected=expected)


def reconcile(conn, account, cid, body, group, records=None):
    if records is None:
        records = read(conn, account, cid, body)
    terminal = terminal_status(conn, account, cid, body)
    if terminal:
        return terminal
    if len(records) == 1 and records[0][3] == 'Inactive':
        return 'rejected'
    if len(records) != 1 or records[0][3] not in WORKING:
        return None
    raw = records[0]
    if terms(raw) == {key: body[key] for key in ('quantity', 'price', 'tif')}:
        return 'acknowledged'
    # Report the observed working order without claiming that the edit succeeded.
    if terms(raw) == body.get('expected'):
        matches = [t for t in conn.ib.trades() if identity((t.order.orderId, t.contract, t.order, t.orderStatus.status)) == identity(raw)]
        if len(matches) == 1:
            observed = copy.copy(matches[0])
            observed.order = raw[2]  # An SDK cache may still contain the unconfirmed edit.
            token = descriptor(conn, account, cid, group, observed)
            if token and token == {k: body[k] for k in token}:
                return 'reconciled'
    return None


def amend(service, conn, account, cid, group, body, request_id, wanted):
    if (conn.readonly is not False or group.get('pending_edit') or body.get('cancel') or body.get('tif') not in ('DAY', 'GTC')
            or any(body.get(k) != wanted[k] for k in wanted)
            or not all(k in body for k in ('order_id', 'perm_id', 'client_id', 'expected'))):
        raise ValueError('Exact working entry and confirmed terms required')
    records = read(conn, account, cid, body)
    if len(records) != 1 or records[0][3] not in WORKING:
        raise ValueError('Original entry is no longer working')
    raw = records[0]
    matches = [t for t in conn.ib.trades() if identity((t.order.orderId, t.contract, t.order, t.orderStatus.status)) == identity(raw)]
    expected = {k: body[k] for k in ('order_id', 'perm_id', 'client_id', 'expected')}
    if (len(matches) != 1 or descriptor(conn, account, cid, group, matches[0]) != expected
            or terms(raw) != body['expected'] or raw[2].orderId != body['order_id']
            or raw[2].parentId or raw[2].ocaGroup or raw[2].whatIf or not raw[2].transmit
            or not conn.is_connected() or conn.account_id != account):
        raise ValueError('Original entry changed; review its current terms')
    if terms(raw) == wanted:
        return dict(success=True, status='acknowledged', message='Order already has these terms')
    order = copy.deepcopy(raw[2])
    order.totalQuantity, order.tif = wanted['quantity'], wanted['tif']
    setattr(order, 'auxPrice' if order.orderType == 'STP' else 'lmtPrice', wanted['price'])
    group['pending_edit'] = request_id
    service.save_group(account, cid, group)
    try:
        with broker_messages(conn) as replies:
            conn.ib.placeOrder(raw[1], order)
            for _ in range(40):
                conn.ib.sleep(.1)
                outcome = terminal_status(conn, account, cid, body)
                for record in reversed(replies):
                    if outcome or identity(record) != identity(raw):
                        continue
                    if record[3] == 'Inactive':
                        outcome = 'rejected'
                    elif record[3] in WORKING and terms(record) == wanted:
                        outcome = 'acknowledged'
                if outcome:
                    if outcome == 'acknowledged' and 'tif' in group:
                        group['tif'] = order.tif
                    group.pop('pending_edit', None)
                    service.save_group(account, cid, group)
                    message = 'Original order updated' if outcome == 'acknowledged' else 'Original order ' + outcome
                    return dict(success=outcome != 'rejected', status=outcome, message=message)
    except Exception as error:
        raise RuntimeError('Original order amendment outcome unknown; do not resubmit') from error
    raise RuntimeError('Original order amendment awaiting broker confirmation')
