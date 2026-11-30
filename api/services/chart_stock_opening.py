"""Recognize the broker's current stock holding separately from settled chart groups."""
import hashlib
import json
import math
import time

from api.services.chart_flat_recovery import records


def _journal(db, account, cid):
    return db.execute("""SELECT id,body,result FROM chart_paper_requests
        WHERE account=? AND json_extract(body,'$.con_id')=? ORDER BY id""", (account,cid)).fetchall()


def _settled_requests(rows, orders):
    """An old acknowledgement timeout is harmless only for its exact cancelled ticket."""
    by_ref = {}
    for ref, role, oid, status, filled in orders.values():
        by_ref.setdefault(ref, {})[role] = (oid, status, filled)
    for rid, encoded, outcome in rows:
        result = json.loads(outcome) if outcome else {}
        if (result.get('status') in ('acknowledged', 'working', 'reconciled', 'canceled', 'rejected',
                                      'completed', 'filled', 'executed', 'cancelled') and not result.get('awaiting_broker')):
            continue
        body = json.loads(encoded)
        ref = 'WheelPaper:' + rid
        snapshot = result.get('state', {})
        ticket = by_ref.get(ref, {})
        if (not ticket or body.get('action') not in ('submit','edit_entry')
                or snapshot.get('order_ref') != ref or body.get('cancel')
                or {row['role']:row['order_id'] for row in snapshot.get('orders', [])}
                   != {role:row[0] for role,row in ticket.items()}):
            return False
        if body['action'] == 'edit_entry':
            original = by_ref.get(body.get('expected_ref'))
            if not original:
                return False
        else:
            original = {}
        if any(status not in ('Cancelled','ApiCancelled') or qty for _,status,qty in (*ticket.values(),*original.values())):
            return False
    return True


def _groups(db, account, cid):
    return db.execute("""SELECT 'original',orders FROM chart_paper_groups WHERE account=? AND con_id=?
        UNION ALL SELECT group_id,orders FROM chart_paper_independent WHERE account=? AND con_id=?
        UNION ALL SELECT reference,orders FROM chart_paper_group_history WHERE account=? AND con_id=?
        ORDER BY 1""",(account,cid)*3).fetchall()


def recover(service, conn, account, position, evidence):
    from api.services.paper_chart import paper_account
    from api.services.live_options import contract_allowed
    contract = position.contract
    cid = contract.conId
    if (contract.secType != 'STK' or contract.currency != 'USD' or conn.readonly is not False
            or not account.startswith('DU') and not contract_allowed(conn, contract)):
        return False
    size, cost = float(position.position), float(position.avgCost)
    if not (math.isfinite(size) and size != 0 and size == int(size) and math.isfinite(cost) and 0 < cost < 1e100):
        return False
    # Only a new Current position can claim this balance. Never rebase a prior
    # opening, a checkpoint, an ambiguous fill or a working group.
    with service.database() as db:
        groups = _groups(db, account, cid)
        for _, payload in groups:
            group = json.loads(payload)
            if (group.get('origin_position') or group.get('close_cancellation') or group.get('operator_releases')
                    or group.get('stock_adjustment', {}).get('pending') or group.get('adjustment', {}).get('outcome') == 'unknown'
                    or any(v for k,v in group.items() if k.startswith('pending_'))):
                return False
        if any(db.execute(f'SELECT 1 FROM {table} WHERE account=? AND con_id=?',(account,cid)).fetchone()
               for table in ('chart_position_checkpoints','chart_flat_checkpoints')):
            return False
        journal = _journal(db, account, cid)
    if not _settled_requests(journal, evidence):
        return False
    client = conn.ib.client
    client_id = client.clientId
    before = records(conn, account, cid)
    retry = getattr(conn, '_chart_stock_opening_retry', {})
    if not isinstance(retry, dict):
        retry = {}
    key = (str(service.path), account, cid)
    now = time.monotonic()
    if now < retry.get(key, 0):
        return False
    retry[key] = now + 30
    conn._chart_stock_opening_retry = retry

    def matches(positions):
        return isinstance(positions, (list,tuple)) and [
            (p.contract.secType, p.contract.currency, float(p.position), float(p.avgCost))
            for p in positions if p.account == account and p.contract.conId == cid
        ] == [('STK', contract.currency, size, cost)]

    try:
        for _ in range(2):
            opened = conn._bounded_order_read(conn.ib.reqAllOpenOrders, timeout_seconds=3)
            positions = conn._bounded_order_read(conn.ib.reqPositions, timeout_seconds=3)
            if (not isinstance(opened, (list,tuple)) or not matches(positions) or not matches(conn.ib.positions())
                    or any(t.order.account == account and t.contract.conId == cid for t in [*opened,*conn.ib.openTrades()])
                    or conn.ib.client is not client or client.clientId != client_id or paper_account(conn, write=True) != account
                    or records(conn,account,cid) != before):
                return False
    except (TimeoutError, ConnectionError, ValueError):
        return False
    final = service.group_projection(conn,account,cid,stock_boundary=True)
    if (not final or final.get('settled_orders') != evidence or not matches(conn.ib.positions())
            or records(conn,account,cid) != before or conn.ib.client is not client or client.clientId != client_id
            or paper_account(conn,write=True) != account
            or any(t.order.account == account and t.contract.conId == cid for t in conn.ib.openTrades())):
        return False
    sig = hashlib.sha256(json.dumps([account,cid,size,cost,evidence],sort_keys=True).encode()).hexdigest()[:32]
    replacement = dict(ref='WheelPaper:stock-position:'+sig, ids={}, side=1 if size>0 else -1,
                       origin_position=size, origin_entry=cost, stock_opening_orders=evidence,
                       requested_protection=[], manual_stop_quantity=True)
    with service.database() as db:
        db.execute('BEGIN IMMEDIATE')
        if _groups(db,account,cid) != groups or _journal(db,account,cid) != journal:
            return False
        old = db.execute('SELECT orders FROM chart_paper_groups WHERE account=? AND con_id=?',(account,cid)).fetchone()
        if old:
            ref = json.loads(old[0])['ref']
            archived = db.execute('SELECT orders FROM chart_paper_group_history WHERE account=? AND con_id=? AND reference=?',
                                  (account,cid,ref)).fetchone()
            if archived and json.loads(archived[0]) != json.loads(old[0]):
                return False
            db.execute('INSERT OR IGNORE INTO chart_paper_group_history VALUES(?,?,?,?)', (account,cid,ref,old[0]))
        db.execute('INSERT OR REPLACE INTO chart_paper_groups VALUES(?,?,?)',(account,cid,json.dumps(replacement)))
    return True
