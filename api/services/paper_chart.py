"""Chart execution with explicit Paper/Live capability gates on the IB owner.

The journal claims each request before a broker write. Unknown outcomes are
never automatically replayed. Live execution requires explicitly provisioned per-asset capabilities.
"""
import json
import hashlib
import math
import time
import sqlite3
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from uuid import UUID
from ib_async import LimitOrder, StopOrder, MarketOrder, Trade
from api.services.chart_contracts import contracts
from api.services.stock_chart import stock_chart
from api.services.futures_orders import completed_trades


def paper_account(conn, write=False):
    if not conn or not conn.is_connected(): raise ValueError('Gateway disconnected')
    account = conn.account_id
    accounts = conn.ib.managedAccounts()
    from api.services.live_options import allowed
    if account and not account.startswith('DU') and allowed(conn): return account
    if not account or not account.startswith('DU') or accounts != [account] or conn.port != 4002:
        raise ValueError('Chart execution requires the configured single paper account on port 4002')
    if write and conn.readonly is not False: raise ValueError('Paper trading is read-only')
    return account


def option_entry_price_rules(conn, contract, prices):
    """Resolve the working option's routed tick schedule before a broker write."""
    state = stock_chart.states.get(contract.conId) or stock_chart.active
    if (state and state.get('con_id') == contract.conId and state.get('price_rules')
            and getattr(state.get('contract'), 'exchange', contract.exchange) == contract.exchange):
        cached = tuple(state['price_rules'])
        if all(option_price_on_grid(value, cached) for value in prices):
            return cached
    try:
        details = conn._bounded_order_read(conn.ib.reqContractDetails, contract, timeout_seconds=3)
        matches = [d for d in details if d.contract.conId == contract.conId
                   and d.contract.secType == 'OPT' and d.contract.currency == contract.currency]
        if len(matches) == 1:
            detail = matches[0]
            routes = detail.validExchanges.split(',')
            rule_id = int(detail.marketRuleIds.split(',')[routes.index(contract.exchange)])
            if rule_id > 0:
                rows = conn._bounded_order_read(conn.ib.reqMarketRule, rule_id, timeout_seconds=3)
                if rows and all(math.isfinite(r.lowEdge) and r.lowEdge >= 0 and
                                math.isfinite(r.increment) and r.increment > 0 for r in rows):
                    return tuple(dict(low=r.lowEdge, increment=r.increment)
                                 for r in sorted(rows, key=lambda r: r.lowEdge))
    except Exception as error:
        raise ValueError('IB price increments unavailable for this option route; original order retained') from error
    raise ValueError('IB price increments unavailable for this option route; original order retained')


def option_price_on_grid(value, rules):
    amount = Decimal(str(value))
    if not amount.is_finite() or amount <= 0:
        return False
    ticks = [r['increment'] for r in rules if Decimal(str(r['low'])) <= amount]
    return bool(ticks) and amount % Decimal(str(ticks[-1])) == 0


def require_call_coverage(conn, account, contract, quantity):
    """Reserve stock coverage conservatively across expiries and API clients.

    Pending stock sales and every remaining short-call sale consume coverage.
    Pending purchases/buybacks never release it before actual position updates.
    This guard supports standard USD 100-share equity calls only.
    """
    # Short puts may be margin-backed (for example by Treasury ETF collateral).
    # IB validates account buying power when accepting each order; assignment
    # notional is not a cash-on-hand requirement. Never infer collateral from
    # a holding's market value or sell collateral automatically.
    if contract.secType != 'OPT' or contract.right != 'C': return
    if contract.currency != 'USD' or contract.multiplier != '100' or contract.tradingClass != contract.symbol:
        raise ValueError('CC coverage requires a standard USD 100-share call')
    if unreserved_stock_shares(conn, account, contract)+1e-8 < quantity*100:
        raise ValueError('Insufficient unreserved shares for covered call; reconcile stock and call orders')


def unreserved_stock_shares(conn, account, contract, *, cached=False):
    """Conservative shared budget for new CC sales and unprotected stock trims."""
    def standard(c):
        return c.currency == 'USD' and c.multiplier == '100' and c.tradingClass == c.symbol
    # Freeze pending quantities before reading positions: an intervening fill may
    # reserve twice briefly, but must never disappear between the two snapshots.
    orders=[(t.contract,t.order.account,t.order.action,t.orderStatus.status,
        (t.order.clientId,t.order.orderId,t.order.permId),float(t.order.totalQuantity),float(t.orderStatus.filled))
        for t in (conn.ib.openTrades() if cached else conn._bounded_order_read(conn.ib.reqAllOpenOrders,timeout_seconds=3))]
    positions=conn.ib.positions() if cached else conn._bounded_order_read(conn.ib.reqPositions,timeout_seconds=3)
    shares=0.0; reserved=0.0
    for p in positions:
        c=p.contract
        if p.account != account: continue
        if c.secType == 'BAG': raise ValueError('Combination positions require manual coverage reconciliation')
        if c.symbol != contract.symbol or c.currency != contract.currency: continue
        if not math.isfinite(float(p.position)): raise ValueError('Unknown position quantity; reconcile coverage')
        if c.secType == 'STK': shares+=float(p.position)
        elif c.secType == 'OPT' and c.right == 'C' and p.position < 0:
            if not standard(c): raise ValueError('Nonstandard short call coverage needs reconciliation')
            reserved+=abs(float(p.position))*100
    seen=set()
    for c,order_account,action,status,key,total,filled in orders:
        if order_account != account or status in ('Filled','Cancelled','ApiCancelled'): continue
        if key in seen: continue
        seen.add(key)
        if c.secType == 'BAG': raise ValueError('Combination orders require manual coverage reconciliation')
        if c.symbol != contract.symbol or c.currency != contract.currency or action != 'SELL': continue
        if not math.isfinite(total) or not math.isfinite(filled) or total < 0 or filled < 0 or filled > total: raise ValueError('Unknown pending quantity; reconcile coverage')
        remaining=max(0,total-filled)
        if c.secType == 'STK': shares-=remaining
        elif c.secType == 'OPT' and c.right == 'C':
            if not standard(c): raise ValueError('Nonstandard short call coverage needs reconciliation')
            reserved+=remaining*100
    if not all(math.isfinite(v) for v in (shares,reserved)):
        raise ValueError('Unknown stock coverage; reconcile positions and orders')
    return max(0.0, shares-reserved)


class PaperChart:
    def __init__(self, path, group_id=None):
        self.path = path
        self.group_id = str(UUID(group_id)) if group_id else None

    def database(self):
        db = sqlite3.connect(self.path)
        db.execute('CREATE TABLE IF NOT EXISTS chart_paper_requests (id TEXT PRIMARY KEY, account TEXT NOT NULL, body TEXT NOT NULL, result TEXT)')
        db.execute('CREATE TABLE IF NOT EXISTS chart_paper_groups (account TEXT, con_id INTEGER, orders TEXT NOT NULL, PRIMARY KEY(account,con_id))')
        db.execute('CREATE TABLE IF NOT EXISTS chart_paper_independent (account TEXT, con_id INTEGER, group_id TEXT, orders TEXT NOT NULL, PRIMARY KEY(account,con_id,group_id))')
        db.execute('CREATE TABLE IF NOT EXISTS chart_position_checkpoints (account TEXT, con_id INTEGER, payload TEXT NOT NULL, PRIMARY KEY(account,con_id))')
        db.execute('CREATE TABLE IF NOT EXISTS chart_flat_checkpoints (request_id TEXT PRIMARY KEY, account TEXT, con_id INTEGER, payload TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS chart_paper_group_history (account TEXT, con_id INTEGER, reference TEXT, orders TEXT NOT NULL, PRIMARY KEY(account,con_id,reference))')
        db.commit()
        return db

    def group(self, account, cid):
        with self.database() as db:
            if self.group_id:
                row = db.execute('SELECT orders FROM chart_paper_independent WHERE account=? AND con_id=? AND group_id=?',(account,cid,self.group_id)).fetchone()
            else:
                row = db.execute('SELECT orders FROM chart_paper_groups WHERE account=? AND con_id=?',(account,cid)).fetchone()
        return json.loads(row[0]) if row else None

    def group_choices(self, account, cid):
        with self.database() as db:
            records = db.execute('SELECT group_id,orders FROM chart_paper_independent WHERE account=? AND con_id=? ORDER BY rowid',(account,cid)).fetchall()
            original = db.execute('SELECT orders FROM chart_paper_groups WHERE account=? AND con_id=?',(account,cid)).fetchone()
        return ([dict(id='',ref=json.loads(original[0]).get('ref'))] if original else []) + [dict(id=k,ref=json.loads(v).get('ref')) for k,v in records]

    def execution_groups(self, account, cid):
        """Recover logical user orders from the write journal, not candle time.

        One futures request can own several unit brackets. Separate Add/Trim
        requests must remain distinct, even on the same candle. No broker order
        fields or protective linkage are changed for display grouping.
        """
        with self.database() as db:
            signature=db.execute('SELECT rowid,result IS NOT NULL FROM chart_paper_requests WHERE account=? ORDER BY rowid DESC LIMIT 1',(account,)).fetchone()
            cache=getattr(self,'_execution_group_cache',None)
            if cache and cache[:3]==(account,cid,signature): return cache[3]
            records=db.execute('SELECT id,body,result FROM chart_paper_requests WHERE account=? AND result IS NOT NULL ORDER BY rowid',(account,)).fetchall()
        groups={};reference=None;previous={}
        for request_id,body,encoded in records:
            request=json.loads(body)
            if request.get('con_id')!=cid: continue
            result=json.loads(encoded);rows=result.get('state',{}).get('orders',[])
            if not rows: continue
            action=request.get('action')
            if action=='submit': reference='WheelPaper:'+request_id;previous={}
            if not reference: continue
            for row in rows:
                oid=row['order_id'];role=row['role'].split('_')[0];old=previous.get(oid)
                key=(reference,oid)
                if old is None and action in ('submit','add','close','trim'):
                    groups[key]=request_id+':'+role
                elif action in ('trim','close') and result.get('success') and role=='tp' and old and (
                    row['price']!=old['price'] or row.get('filled',0)>old.get('filled',0)):
                    groups[key]=request_id+':exit'
                previous[oid]=row
        self._execution_group_cache=(account,cid,signature,groups)
        return groups

    def historical_groups(self, account, cid, active_refs):
        """Restore attribution from journal snapshots plus persisted identities.

        Never manufacture broker state or ownership from account net position.
        Legacy snapshots without independently persisted identities stay blocked.
        """
        with self.database() as db:
            saved = {ref: json.loads(data) for ref, data in db.execute(
                'SELECT reference,orders FROM chart_paper_group_history WHERE account=? AND con_id=?', (account,cid))}
            has_identity = db.execute("SELECT 1 FROM sqlite_master WHERE name='group_order_identity'").fetchone()
            if has_identity:
                for body, result in db.execute('SELECT body,result FROM chart_paper_requests WHERE account=? AND result IS NOT NULL ORDER BY rowid',(account,)):
                    request=json.loads(body)
                    if request.get('con_id') != cid: continue
                    snapshot=json.loads(result).get('state', {})
                    ref=snapshot.get('order_ref'); rows=snapshot.get('orders', [])
                    if not ref or ref in active_refs or ref in saved or snapshot.get('side') not in (-1,1) or not rows: continue
                    identities=db.execute('SELECT order_id,perm_id,action FROM group_order_identity WHERE account=? AND con_id=? AND reference=?',(account,cid,ref)).fetchall()
                    by_id={oid:(perm,action) for oid,perm,action in identities}
                    if set(by_id)!={row['order_id'] for row in rows}: continue
                    ids={};perms={};valid=True
                    for row in rows:
                        role=row['role'];oid=row['order_id'];perm,action=by_id[oid]
                        expected=('BUY' if snapshot['side']==1 else 'SELL') if role.split('_')[0]=='entry' else ('SELL' if snapshot['side']==1 else 'BUY')
                        if not perm or role in ids or action!=expected: valid=False;break
                        ids[role]=oid;perms[role]=perm
                    if valid:
                        saved[ref]=dict(ref=ref,side=snapshot['side'],ids=ids,perms=perms)
                        db.execute('INSERT OR IGNORE INTO chart_paper_group_history VALUES(?,?,?,?)',(account,cid,ref,json.dumps(saved[ref])))
        return [g for ref,g in saved.items() if ref not in active_refs]

    def group_projection(self, conn, account, cid, *, successor=None, stock_boundary=False):
        choices=self.group_choices(account,cid)
        if self.group_id and not choices:
            total=sum(float(p.position) for p in conn.ib.positions() if p.account==account and p.contract.conId==cid)
            if not total and not any(t.order.account==account and t.contract.conId==cid for t in conn.ib.openTrades()):
                from core.order_group_ledger import flat_baseline
                flat_baseline(self.path,account,cid,conn.ib.fills())
        historical=self.historical_groups(account,cid,{c['ref'] for c in choices})
        from api.services.chart_position_recovery import checkpoint as position_checkpoint
        position_boundary = position_checkpoint(self, account, cid)
        if position_boundary:
            historical = [g for g in historical if g['ref'] not in position_boundary['references']]
        from api.services.chart_flat_recovery import latest, active_old_order
        checkpoint = latest(self, account, cid)
        native_opening = any((choice['ref'] or '').startswith('WheelPaper:native:') for choice in choices)
        if not successor and not native_opening and not checkpoint and len(choices)+len(historical)<2 and not (self.group_id and choices and not self.group(account,cid)):
            return None
        from core.order_group_ledger import project
        groups=[PaperChart(self.path,c['id'] or None).group(account,cid) for c in choices]+historical
        predecessor = None
        archived_refs = {g['ref'] for g in historical}
        if successor:
            if any(g['ref'] == successor['ref'] for g in groups):
                return dict(known=False)
            predecessor = groups[0]
            archived_refs.add(predecessor['ref'])
            groups.append(successor)
        recovery_refs = sorted(g['ref'] for g in groups)
        selected_historical = checkpoint and (self.group(account, cid) or {}).get('ref') in checkpoint['references']
        if checkpoint:
            groups = [g for g in groups if g['ref'] not in checkpoint['references']]
        trades=list(conn.reconciled_order_trades() if hasattr(type(conn),'reconciled_order_trades') else conn.ib.trades())
        # Durable terminal evidence is already used by the ledger below. Do
        # not block its recovery on a second download of the same broker facts.
        from core.order_group_ledger import durable_terminal_trades
        restored=durable_terminal_trades(self.path,account,cid,trades)
        expected={perm for g in groups for perm in g.get('perms',{}).values() if perm}
        observed={t.order.permId or t.orderStatus.permId for t in trades+restored}
        if expected-observed:
            try:
                trades += [t for t in completed_trades(conn,account)
                           if t.contract.conId==cid and (t.order.permId or t.orderStatus.permId) not in observed]
            except TimeoutError:
                pass  # Missing evidence stays unknown in the projection below.
        total=sum(float(p.position) for p in conn.ib.positions() if p.account==account and p.contract.conId==cid)
        view = project(self.path,account,cid,conn.ib.client.clientId,groups,trades,conn.ib.fills(),total,
                       baseline_records=checkpoint['baseline'] if checkpoint else (position_boundary or {}).get('baseline', ()),
                       archived_refs=archived_refs, predecessor=predecessor, stock_boundary=stock_boundary)
        view['recovery_refs'] = recovery_refs
        if checkpoint:
            view.update(flat_checkpoint=checkpoint['request_id'], historical_unresolved_refs=checkpoint['references'])
            if active_old_order(checkpoint, trades, account, cid):
                view['known'] = False
                view['errors'].append('An order from before the flat checkpoint reappeared')
            if selected_historical:
                if view['known'] and not total and not any(view['positions'].values()):
                    used = any(c['id'] == checkpoint['group_id'] for c in choices)
                    view['flat_draft'] = dict(checkpoint=checkpoint['request_id'], group_id='' if used else checkpoint['group_id'])
                view['known'] = False
                view['errors'].append('Historical group is read-only')
        return view

    def group_size(self, conn, account, cid, positions):
        total=sum(float(p.position) for p in positions if p.account==account and p.contract.conId==cid)
        projection=self.group_projection(conn,account,cid)
        if projection is None:return total
        if not projection['known'] or abs(total-projection['account_position'])>1e-8:
            raise ValueError('Group ownership or account total needs reconciliation')
        return projection['positions'].get((self.group(account,cid) or {}).get('ref'),0)

    def other_group_order(self, conn, account, cid, trade, group):
        projection=self.group_projection(conn,account,cid)
        if projection is not None:
            return not projection['known'] or trade.order.clientId!=conn.ib.client.clientId or trade.order.permId not in projection['owned_perms']
        return trade.order.orderId not in group['ids'].values()

    def state(self, conn, cid):
        account = paper_account(conn)
        # Read broker events even when no chart SSE subscriber is pumping the loop.
        # Runs only on the serialized IB owner, never an HTTP thread.
        conn.ib.sleep(.005)
        group = self.group(account,cid)
        raw_trades = conn.reconciled_order_trades() if hasattr(type(conn), 'reconciled_order_trades') else conn.ib.trades()
        from core.order_group_ledger import durable_terminal_trades
        restored = durable_terminal_trades(self.path,account,cid,raw_trades)
        if restored:
            contract = contracts.resolve(conn,cid)
            restored = [Trade(contract, trade.order, trade.orderStatus) for trade in restored]
        raw_trades = list(raw_trades) + restored
        if group and group.get('close_request'):
            from api.services.chart_close_identity import recover_replaced_close
            group = recover_replaced_close(self, conn, account, cid, group, raw_trades)
        trades = {t.order.orderId:t for t in raw_trades if t.order.account==account and t.contract.conId==cid}
        # Completed-order callbacks may clear/reuse temporary API order IDs.
        # Reassociate only the group's exact permanent ID and reference.
        for role, oid in (group or {}).get('ids', {}).items():
            perm = group.get('perms', {}).get(role)
            if not perm: continue
            matches = [t for t in raw_trades if t.order.account==account and t.contract.conId==cid
                       and (t.order.permId or t.orderStatus.permId)==perm and t.order.orderRef==group.get('ref')]
            if len(matches)==1: trades[oid]=matches[0]
        position = next((p for p in conn.ib.positions() if p.account==account and p.contract.conId==cid),None)
        if position and position.position and group:
            from api.services.chart_native_opening import recover as recover_native_opening
            if recover_native_opening(self, conn, account, cid, group, position):
                return self.state(conn, cid)
        from api.services.chart_broker_orders import can_retire_empty_group
        if not self.group_id and group and can_retire_empty_group(self.path, conn, account, cid, group, float(position.position) if position else 0):
            try:
                multiplier = float(position.contract.multiplier or (1 if position.contract.secType == 'STK' else 0))
                basis = abs(float(position.avgCost)) / multiplier if multiplier > 0 else 0
            except (TypeError, ValueError):
                basis = 0
            if math.isfinite(basis) and basis > 0 and account.startswith('DU') and len(self.group_choices(account,cid)) == 1:
                # Preserve the old record; only the selected management group changes.
                with self.database() as db:
                    db.execute('CREATE TABLE IF NOT EXISTS chart_paper_archived (account TEXT, con_id INTEGER, ref TEXT, orders TEXT, PRIMARY KEY(account,con_id,ref))')
                    db.execute('INSERT OR IGNORE INTO chart_paper_archived VALUES(?,?,?,?)', (account,cid,group['ref'],json.dumps(group)))
                signature=hashlib.sha256(json.dumps([account,cid,float(position.position),basis,group['ref']]).encode()).hexdigest()[:32]
                group=dict(ids={}, side=1 if position.position>0 else -1, ref='WheelPaper:position:'+signature,
                    origin_position=float(position.position),origin_entry=basis,requested_protection=[],manual_stop_quantity=True)
                self.save_group(account,cid,group)
        result = dict(paper=account.startswith('DU'), account_mode='paper' if account.startswith('DU') else 'live', enabled=conn.readonly is False, position=float(position.position) if position else 0,
                      active=False, known=True, orders=[], entry=0, tp=0, sl=0, side=1, status='idle', group_id=self.group_id or '', group_choices=self.group_choices(account,cid))
        stock_holding = position is not None and position.position != 0 and position.contract.secType == 'STK'
        attribution_view = self.group_projection(conn, account, cid, stock_boundary=stock_holding)
        settled_orders = attribution_view.pop('settled_orders', None) if attribution_view else None
        if settled_orders:
            from api.services.chart_stock_opening import recover as recover_stock_opening
            if recover_stock_opening(self, conn, account, position, settled_orders):
                return self.state(conn, cid)
        if attribution_view is not None:
            result['account_position']=result['position']
            result['position']=attribution_view['positions'].get((group or {}).get('ref'),0)
            result['group_attribution']=attribution_view
            result['known']=attribution_view['known']
        # Orders submitted outside this chart group still belong on its chart.
        # Exact native-order identity enables the same management lifecycle on either UI.
        owned_ids = set((group or {}).get('ids', {}).values())
        # Display roles from persisted ownership, never from price direction.
        # Unknown/external orders remain ordinary Limit/Stop labels.
        with self.database() as db:
            stored_groups = [json.loads(row[0]) for row in db.execute(
                'SELECT orders FROM chart_paper_groups WHERE account=? AND con_id=? UNION ALL SELECT orders FROM chart_paper_independent WHERE account=? AND con_id=?',
                (account, cid, account, cid))]
        display_roles = {}
        for saved in stored_groups:
            for role, oid in saved.get('ids', {}).items():
                perm = saved.get('perms', {}).get(role)
                if not perm: continue
                label = role.split('_')[0]
                for lot in saved.get('lots', []):
                    if lot.get('tp') == oid and lot.get('closing'):
                        label = lot.get('exit_action', 'trim')
                display_roles[(saved.get('ref'), oid, perm)] = label
        result['broker_pending_orders'] = []
        for trade in raw_trades:
            if trade.order.account != account or trade.contract.conId != cid: continue
            order, status = trade.order, trade.orderStatus
            if (order.orderId in owned_ids and order.clientId == conn.ib.client.clientId) or status.status not in ('PendingSubmit', 'PreSubmitted', 'Submitted', 'PendingCancel', 'Unknown'):
                continue
            kind = order.orderType
            price = order.lmtPrice if kind == 'LMT' else order.auxPrice if kind in ('STP', 'STP LMT') else None
            if price is None or not math.isfinite(price) or not 0 < price < 1e100:
                continue
            remaining = max(0, float(order.totalQuantity) - float(status.filled or 0))
            if remaining <= 0:
                continue
            from api.services.chart_broker_orders import describe
            result['broker_pending_orders'].append(dict(order_id=order.orderId, price=price,
                quantity=remaining, action=order.action, order_type=kind, status=status.status,
                **({'limit_price': order.lmtPrice} if kind == 'STP LMT' and isinstance(order.lmtPrice, (int, float)) and math.isfinite(order.lmtPrice) and 0 < order.lmtPrice < 1e100 else {}),
                chart_role=display_roles.get((order.orderRef, order.orderId, order.permId)) if order.clientId == conn.ib.client.clientId else None,
                **(dict(client_id=order.clientId, perm_id=order.permId) | (describe(self.path, conn, trade) if order.clientId == conn.ib.client.clientId else {}))))
        recovery_contract = position.contract if position else contracts.contracts.get(cid)
        if not account.startswith('DU'):
            from api.services.live_options import contract_allowed
            live_contract = contracts.resolve(conn,cid)
            recovery_contract = live_contract
            result['enabled'] = contract_allowed(conn, live_contract)
            result['live_chart_scope'] = True
            result['live_options_scope'] = live_contract.secType == 'OPT'
        elif getattr(recovery_contract, 'secType', None) == 'IND':
            result['enabled'] = False
        executions = {}
        execution_groups=self.execution_groups(account,cid)
        for fill in conn.ib.fills():
            e = fill.execution
            if e.acctNumber != account or fill.contract.conId != cid: continue
            if e.side not in ('BOT','SLD') or not e.execId or e.shares <= 0: continue
            broker_id=getattr(e,'permId',0) or getattr(e,'orderId',0) or e.execId
            batch=execution_groups.get((getattr(e,'orderRef',''),getattr(e,'orderId',0)))
            executions[e.execId] = dict(id=e.execId,group=batch or f'broker:{getattr(e,"clientId",0)}:{broker_id}',time=fill.time.timestamp(),price=float(e.price),
                quantity=float(e.shares),side='BUY' if e.side=='BOT' else 'SELL')
        result['executions'] = sorted(executions.values(), key=lambda e:e['time'])
        if not group:
            self._resolved_trades = trades
            if attribution_view is None and position and result['position']:
                size=result['position']
                try:
                    multiplier=float(position.contract.multiplier or (1 if position.contract.secType=='STK' else 0))
                    basis=abs(float(position.avgCost))/multiplier if multiplier>0 else 0
                except (AttributeError,TypeError,ValueError,ZeroDivisionError): basis=0
                working=any(t.order.account==account and t.contract.conId==cid for t in conn.ib.openTrades())
                valid=math.isfinite(size) and size==int(size) and math.isfinite(basis) and basis>0
                snapshot=dict(position=size,entry=basis)
                signature=hashlib.sha256(json.dumps([account,cid,snapshot],sort_keys=True).encode()).hexdigest()[:32]
                result.update(active=True,position_only=True,status='filled',side=1 if size>0 else -1,entry=basis,
                    order_ref='WheelPaper:position:'+signature,edit_snapshot=[snapshot],
                    protection_manageable=valid and not working and not result['group_choices'],requested_protection=[],
                    protection=self.protection_progress([],size),
                    protection_block_reason='Use the existing order group to manage this position' if result['group_choices'] else 'Existing working orders need reconciliation' if working else '' if valid else 'Wait for a valid whole position and cost basis')
                result['protection']['status']='not_requested'
                if (not account.startswith('DU') or position.contract.secType == 'OPT') and result['enabled'] and result['protection_manageable']:
                    result.update(position_manageable=True, add_allowed=True, trim_allowed=True,
                                  trim_available=abs(size), unprotected_scaling=True, unprotected_trim=True,
                                  full_limit_trim_allowed=position.contract.secType == 'OPT')
                # Buying whole shares can increase a fractional stock holding without
                # consuming the shares reserved for covered calls. Exit eligibility
                # remains separate from this add-only permission.
                if (position.contract.secType == 'STK' and size > 0 and math.isfinite(size)
                        and math.isfinite(basis) and basis > 0 and not working and not result['group_choices']):
                    result.update(stock_add_only=True, add_allowed=True)
                    if size != int(size):
                        result.update(stock_trim_only=True, trim_allowed=True, trim_available=size, unprotected_trim=True)
                        result['protection_block_reason'] = 'Fractional holding: whole-share Add/Trim available; full-position protection unavailable'
            self.action_availability(conn, account, position.contract if position else None, result)
            return result
        # A reused API order number is not sufficient ownership evidence. Do not
        # overwrite saved permanent identity with an unrelated callback.
        for role, oid in group['ids'].items():
            trade = trades.get(oid)
            perm = group.get('perms', {}).get(role)
            if trade and (trade.order.orderRef != group.get('ref') or
                          perm and (trade.order.permId or trade.orderStatus.permId) != perm):
                trades.pop(oid)
        # Reuse confirmed group evidence before asking for optional IB history.
        # Current callbacks still take precedence, including Unknown/Inactive.
        terminal = {role: row for role, row in group.get('terminal', {}).items()
                    if row.get('status') in ('Filled', 'Cancelled', 'ApiCancelled')}
        # Completed IB orders can lose their temporary orderId after reconnect.
        # Recover only by exact recorded permId or a unique bracket reference/role.
        missing = [role for role, oid in group['ids'].items() if oid not in trades]
        completed_observations = []
        if missing:
            ref = group.get('ref')
            if not ref:
                refs = {f.execution.orderRef for f in conn.ib.fills()
                        if f.execution.acctNumber == account and f.contract.conId == cid
                        and f.execution.clientId == conn.ib.client.clientId
                        and f.execution.orderId == group['ids']['entry']
                        and f.execution.orderRef.startswith('WheelPaper:')}
                if len(refs) == 1: ref = next(iter(refs))
            for role in missing:
                perm = group.get('perms', {}).get(role)
                protected_lots = any('tp' in lot or 'sl' in lot
                                     for lot in group.get('lots', []) + group.get('stock_brackets', []))
                if (not protected_lots
                        and perm and role in terminal and terminal[role].get('role') == role
                        and terminal[role].get('order_id') == group['ids'][role]):
                    continue
                candidates = []
                if perm or ref:
                    try:
                        completed = completed_trades(conn, account)
                    except TimeoutError:
                        completed = []  # Preserve Unknown rows without failing the entire status read.
                    completed_observations = completed
                    for t in completed:
                        if t.order.account != account or t.contract.conId != cid: continue
                        if perm:
                            matches = (t.order.permId or t.orderStatus.permId) == perm
                        else:
                            entry_action = 'BUY' if group['side'] == 1 else 'SELL'
                            matches = t.order.orderRef == ref and (
                                (t.order.orderId == group['ids'][role] and t.order.clientId == conn.ib.client.clientId and role.startswith(('sl_trim_', 'trim_')) and t.order.action != entry_action and t.order.orderType == ('STP' if role.startswith('sl_') else 'LMT')) or
                                role == 'entry' and t.order.action == entry_action or
                                role == 'tp' and t.order.action != entry_action and t.order.orderType == 'LMT' or
                                role == 'sl' and t.order.action != entry_action and t.order.orderType == 'STP' or
                                role == 'close' and group.get('close_request', {}).get('order_id') == group['ids'][role]
                                and t.order.action == group['close_request']['action']
                                and t.order.orderType == group['close_request']['kind']
                                and float(t.order.totalQuantity) == group['close_request']['quantity']
                                and t.order.tif == group['close_request']['tif']
                                and (t.order.orderType != 'LMT' or t.order.lmtPrice == group['close_request'].get('confirmed_price',group['close_request']['price'])))
                        if matches: candidates.append(t)
                if len(candidates) == 1: trades[group['ids'][role]] = candidates[0]
        self._resolved_trades = trades
        perms = {role:int(trades[oid].order.permId or trades[oid].orderStatus.permId)
                 for role,oid in group['ids'].items() if oid in trades and (trades[oid].order.permId or trades[oid].orderStatus.permId)}
        if perms and perms != group.get('perms'):
            group['perms'] = {**group.get('perms', {}), **perms}
            self.save_group(account,cid,group)
        def trade_fills(t):
            perm = t.order.permId or t.orderStatus.permId
            fills = list(t.fills)
            if perm:
                fills += [f for f in conn.ib.fills() if f.execution.acctNumber == account
                          and f.contract.conId == cid and f.execution.permId == perm]
            return list({f.execution.execId:f for f in fills}.values())
        if missing:
            # A locally held, subsequently canceled order has no broker permId
            # and disappears on reconnect. Recover only its confirmed journal state.
            with self.database() as db:
                snapshots = db.execute('SELECT result FROM chart_paper_requests WHERE account=? AND result IS NOT NULL', (account,)).fetchall()
            for (encoded,) in snapshots:
                snapshot = json.loads(encoded).get('state', {}).get('orders', [])
                if {r['order_id'] for r in snapshot} != set(group['ids'].values()): continue
                for row in snapshot:
                    if row['status'] in ('Filled','Cancelled','ApiCancelled') and not row.get('execution_recovered'):
                        terminal[row['role']] = row
        rows=[]
        for role, oid in group['ids'].items():
            t=trades.get(oid)
            if not t and role in terminal and terminal[role]['order_id'] == oid:
                rows.append(terminal[role]); continue
            rows.append(dict(role=role, order_id=oid, status=('Unknown' if t.orderStatus.status == 'Inactive' else t.orderStatus.status) if t else 'Unknown',
                price=(0 if t.order.orderType=='MKT' else t.order.auxPrice if role.split('_')[0]=='sl' or (role.split('_')[0]=='entry' and t.order.orderType=='STP') else t.order.lmtPrice) if t else 0,
                quantity=max(float(t.order.totalQuantity),float(t.orderStatus.filled),sum(float(f.execution.shares) for f in trade_fills(t))) if t else 0,
                filled=max(float(t.orderStatus.filled),sum(float(f.execution.shares) for f in trade_fills(t))) if t else 0))
        for row in rows:
            if row['role'].split('_')[0] == 'entry':
                row['entry_kind'] = group.get('entry_kinds', {}).get(str(row['order_id']), 'unknown')
                row['add_plan'] = group.get('add_plans', {}).get(str(row['order_id']))
                lot = next((lot for lot in (group.get('lots') or group.get('stock_brackets', [])) if lot['entry'] == row['order_id']), None)
                trade = trades.get(row['order_id'])
                row['add_quantity_editable'] = bool(row['entry_kind'] == 'add' and lot and trade
                    and not row['filled'] and row['status'] in ('Submitted','PreSubmitted')
                    and (not any(role in lot for role in ('tp','sl')) or trade.contract.secType == 'FUT'
                         and row['quantity'] == 1 and all(role in lot for role in ('tp','sl'))))
        confirmed = {r['role']:r for r in rows if r['status'] in ('Filled','Cancelled','ApiCancelled')}
        if confirmed != group.get('terminal'):
            group['terminal'] = confirmed
            self.save_group(account,cid,group)
        # Re-evaluate persisted executions on every recovery. Never journal the
        # derived row as a terminal callback that could mask a later correction.
        unknown = [r for r in rows if r['status'] == 'Unknown']
        # IB removes the position row after the final fill. The confirmed
        # contract remains available from Live validation or a group trade.
        if unknown and recovery_contract is None:
            recovery_contract = next((t.contract for t in trades.values()), None)
        if (len(unknown) == 1 and attribution_view is None and recovery_contract and recovery_contract.secType == 'OPT'
                and recovery_contract.right == 'C' and unknown[0].get('entry_kind') == 'add'
                and unknown[0]['role'] in missing):
            candidate = unknown[0]
            oid = candidate['order_id']
            perm = group.get('perms', {}).get(candidate['role'])
            observed = list(raw_trades) + list(conn.ib.openTrades()) + list(completed_observations)
            if (oid not in trades and not any(t.order.account == account and t.contract.conId == cid
                    and (t.order.orderId == oid or (t.order.permId or t.orderStatus.permId) == perm) for t in observed)
                    and not any(f.execution.acctNumber == account and f.contract.conId == cid
                                and f.execution.permId == perm for f in conn.ib.fills())):
                from api.services.chart_add_fill_recovery import recover_add
                with self.database() as db:
                    recover_add(db, account, cid, group, candidate, result['position'], rows)
        result.update(orders=rows, side=group['side'], known=result['known'] and all(r['status']!='Unknown' for r in rows))
        reappeared=any(r['order_id'] in trades for release in group.get('operator_releases',[]) for r in release['orders'])
        if reappeared:result.update(known=False,sync_error='Operator-released order reappeared; reconcile before trading')
        result['broker_pending'] = any(r['status'] in ('Unknown','ValidationError','PendingSubmit','ApiPending','PendingCancel') for r in rows)
        result['active']=any(r['status'] not in ('Filled','Cancelled','ApiCancelled') for r in rows) or result['position']!=0
        result['status']='unknown' if not result['known'] else 'working' if result['active'] else 'done'
        if group.get('native_opening') and result['known'] and result['position'] and not rows:
            result['status'] = 'filled'
        for row in rows:
            if row['role'] in ('entry','tp','sl'): result[row['role']]=row['price']
        if group.get('lots') or group.get('split_stop_trim'):
            for role in ('tp','sl'):
                live_rows=[r for r in rows if r['role'].split('_')[0]==role and r['status'] not in ('Filled','Cancelled','ApiCancelled')]
                if role=='tp':
                    ordinary=[r for r in live_rows if not any(l.get('closing') and l.get('tp')==r['order_id'] for l in group.get('lots',[]))]
                    result[role]=ordinary[-1]['price'] if ordinary else 0
                    result['add_tp']=result[role] or group.get('ordinary_tp') or next((l.get('original_tp') for l in group.get('lots',[]) if l.get('original_tp')),0)
                elif live_rows:
                    confirmed_levels=[r for r in live_rows if r['status'] in ('Submitted','PreSubmitted','PendingCancel') and r['price']>0]
                    result[role]=confirmed_levels[-1]['price'] if confirmed_levels else 0
            result['scalable']=bool(group.get('lots')) and all('tp' in lot and 'sl' in lot for lot in group['lots'])
            result['quantity']=sum(max(0,r['quantity']-r['filled']) for r in rows if r['role'].split('_')[0]=='entry' and r['status'] not in ('Filled','Cancelled','ApiCancelled'))
        parent=trades.get(group['ids'].get('entry'))
        if parent and parent.orderStatus.avgFillPrice>0: result['entry']=parent.orderStatus.avgFillPrice
        elif parent and trade_fills(parent):
            fills = trade_fills(parent)
            total = sum(float(f.execution.shares) for f in fills)
            if total > 0: result['entry'] = sum(float(f.execution.shares)*float(f.execution.price) for f in fills)/total
        if group.get('origin_position'):
            result['entry']=group['origin_entry']
        if not result['known']: result['status']='unknown'
        draft = attribution_view.pop('flat_draft', None) if attribution_view else None
        if attribution_view is not None and not attribution_view['known']:
            ownership_error = 'Group ownership requires reconciliation: '+ '; '.join(attribution_view['errors'])
            result['sync_error'] = result.get('sync_error') or ownership_error
        if result['position']:
            # Broker avgCost includes commission for futures. Use actual fills for
            # the chart's price basis, retaining average cost through trims.
            events = {}; complete = True
            for oid in group['ids'].values():
                trade = trades.get(oid)
                if not trade:
                    complete = False
                    continue
                fills = trade_fills(trade)
                if sum(float(f.execution.shares) for f in fills) + .000001 < float(trade.orderStatus.filled): complete = False
                for f in fills:
                    events[f.execution.execId] = (f.time, f.execution.execId, trade.order.action, float(f.execution.shares), float(f.execution.price))
            size = abs(group.get('origin_position',0)); cost = size*group.get('origin_entry',0)
            for _, _, action, quantity, fill_price in sorted(events.values()):
                if action == ('BUY' if group['side'] == 1 else 'SELL'):
                    size += quantity; cost += quantity * fill_price
                elif size and quantity <= size:
                    cost -= cost * quantity / size; size -= quantity
            if complete and size and abs(size - abs(result['position'])) < .000001:
                result['entry'] = cost / size
                result['entry_source'] = 'executions'
            else:
                # Reconnects can retain order totals while historical executions
                # are no longer available. Never pair the first entry's price
                # with the whole current position. IB avgCost is authoritative
                # for that position and includes commissions.
                try:
                    multiplier = float(position.contract.multiplier or (1 if position.contract.secType == 'STK' else 0))
                    basis = abs(float(position.avgCost)) / multiplier if multiplier > 0 else 0
                except (AttributeError, TypeError, ValueError, ZeroDivisionError):
                    basis = 0
                result['entry'] = basis if math.isfinite(basis) and basis > 0 else 0
                result['entry_source'] = 'broker_average_cost' if result['entry'] else 'unknown'
        # Execution basis describes a filled position, never an unfilled limit/stop.
        if attribution_view is not None and result['position']:
            result['entry']=attribution_view['entry_basis'].get(group['ref'],0) if attribution_view['known'] else 0
            result['entry_source']='group_executions' if attribution_view['known'] else 'unknown'
            if group.get('stock_opening_orders') and attribution_view['known']:
                result['entry_source'] = 'group_executions' if any(r['filled'] for r in rows) else 'broker_average_cost'
        result['be_applied']=bool(result['position'] and result['entry']>0 and result['sl']>0 and result['side']*(result['sl']-result['entry'])>0)
        result['rejected']=any(r['status']=='Inactive' and '_retired_' not in r['role'] for r in rows)
        result['protection'] = self.protection_progress(rows, result['position'], group.get('lots') or group.get('stock_brackets'))
        protective = [r for r in rows if r['role'].split('_')[0] in ('tp', 'sl')]
        result['editable_stop_ids'] = [r['order_id'] for r in protective if r['role']=='sl' and r['status'] in ('Submitted','PreSubmitted') and r['order_id'] in trades and not trades[r['order_id']].order.ocaGroup and not trades[r['order_id']].order.parentId]
        result['cancelable_exits'] = [dict(order_id=r['order_id'],role=r['role'].split('_')[0],quantity=r['quantity'],price=r['price']) for r in protective if '_retired_' not in r['role'] and r['status'] in ('Submitted','PreSubmitted','PendingCancel')]
        result['protection_cancelable'] = bool(result['known'] and result['position'] and protective
            and all(r['status'] in ('Filled','Cancelled','ApiCancelled') for r in rows if r['role'].split('_')[0]=='entry')
            and any(r['status'] in ('Submitted','PreSubmitted') for r in protective))
        for role in ('tp', 'sl'):
            if not any(r['role'].split('_')[0] == role and r['status'] not in ('Filled','Cancelled','ApiCancelled') for r in rows):
                result[role] = 0
        if result['position'] and protective and all(r['status'] in ('Filled','Cancelled','ApiCancelled') for r in protective):
            result['protection']['status'] = 'unprotected'
            result['scalable'] = False
            result['be_applied'] = False

        requested = group.get('requested_protection', ['tp', 'sl'])
        result['requested_protection'] = requested
        coverage = result['protection']
        if result['known'] and result['position'] and all(coverage[r] == (abs(result['position']) if r in requested else 0) for r in ('tp','sl')):
            coverage['status'] = 'covered' if len(requested)==2 else 'tp_only' if requested==['tp'] else 'sl_only' if requested==['sl'] else ('unprotected' if protective else 'not_requested')
        result['protection_manageable'] = bool(result['known'] and result['position'] and not group.get('pending_protection')
            and all(r['status'] in ('Filled','Cancelled','ApiCancelled') for r in rows if r['role'].split('_')[0] in ('entry','close','trim')))
        if coverage['status'] != 'covered': result['scalable'] = False

        owned=group.get('origin_position',0)+group['side']*sum((1 if r['role'].split('_')[0]=='entry' else -1)*r['filled'] for r in rows)
        result['protection_manageable'] = result['protection_manageable'] and abs(owned-result['position'])<.000001
        if abs(owned-result['position'])>=.000001:
            result['protection_block_reason']='Position changed outside this protection group; reconcile orders'

        if group.get('lots'):
            projection=dict(realized=0.0,known=True,targets=[])
            stop_targets=[];stop_known=True
            multiplier=float(next(iter(trades.values())).contract.multiplier or 1) if trades else 1
            def execution_totals(trade):
                if not trade: return 0.0, 0.0
                fills=trade_fills(trade)
                shares=sum(float(f.execution.shares) for f in fills)
                quantity=max(float(trade.orderStatus.filled or 0),shares)
                average=float(trade.orderStatus.avgFillPrice or 0)
                if shares and shares>=quantity:
                    average=sum(float(f.execution.shares)*float(f.execution.price) for f in fills)/shares
                return quantity,average
            for lot in group['lots']:
                parent=trades.get(lot['entry'])
                parent_filled,basis=execution_totals(parent)
                if not parent: projection['known']=False; continue
                if not parent_filled:
                    if parent.orderStatus.status=='Filled': projection['known']=False
                    continue
                if basis<=0: projection['known']=False; continue
                for role in ('tp','sl'):
                    if role not in lot: continue
                    trade=trades.get(lot[role])
                    if not trade: projection['known']=False; continue
                    filled,actual=execution_totals(trade)
                    if filled:
                        if actual<=0: projection['known']=False
                        else: projection['realized']+=(actual-basis)*group['side']*filled*multiplier
                    if role=='tp' and not trade.isDone():
                        stop=trades.get(lot.get('sl'))
                        remaining=max(0,parent_filled-filled-execution_totals(stop)[0])
                        if remaining: projection['targets'].append(dict(order_id=trade.order.orderId,price=trade.order.lmtPrice,
                            quantity=remaining,entry=basis,side=group['side'],multiplier=multiplier,trim=bool(lot.get('closing'))))
                take=trades.get(lot.get('tp'));stop=trades.get(lot.get('sl'))
                remaining=max(0,parent_filled-execution_totals(take)[0]-execution_totals(stop)[0])
                if remaining:
                    if not stop or stop.isDone() or stop.order.orderType!='STP' or not (0<float(stop.order.auxPrice)<1e100):
                        stop_known=False
                    else:
                        stop_targets.append(dict(order_id=stop.order.orderId,price=stop.order.auxPrice,
                            quantity=remaining,entry=basis,side=group['side'],multiplier=multiplier))
            result['tp_projection']=projection
            result['sl_projection']=dict(realized=projection['realized'],known=projection['known'] and stop_known
                and abs(sum(r['quantity'] for r in stop_targets)-abs(result['position']))<.000001,targets=stop_targets)

        adjustment = group.get('adjustment')
        if adjustment:
            by_id = {r['order_id']: r for r in rows}
            selected = [by_id.get(oid, dict(status='Unknown', filled=0)) for oid in adjustment['orders']]
            filled = sum(min(1, r['filled'] + by_id.get(sl, {}).get('filled', 0)) for r, sl in zip(selected, adjustment.get('stops', [None]*len(selected))))
            result['pending_exits'] = [dict(order_id=r['order_id'], price=r['price'],
                quantity=max(0,r['quantity']-r['filled']), status=r['status'], action=adjustment['action'])
                for r in selected if r.get('order_id') in adjustment.get('acknowledged', [])
                and r['status'] in ('Submitted','PreSubmitted','PendingCancel') and r.get('quantity',0)>r['filled']]
            for pending in result['pending_exits']:
                lot=next((lot for lot in group.get('lots',[]) if lot.get('tp')==pending['order_id']),{})
                pending['action']=lot.get('exit_action',adjustment['action'])
                pending['plan_id']=lot.get('plan_id',str(pending['order_id']))
                ordinary=[r['price'] for r in rows if r['role'].split('_')[0]=='tp' and r['status'] in ('Submitted','PreSubmitted')
                          and not any(l.get('tp')==r['order_id'] and l.get('closing') for l in group.get('lots',[]))]
                pending['restore_price']=ordinary[-1] if ordinary else group.get('ordinary_tp') or lot.get('original_tp')
            result['adjustment'] = dict(action=adjustment['action'], requested=len(selected), filled=filled,
                remaining=max(0, len(selected)-filled), pending=sum(max(0, 1-r['filled']) for r in selected if r.get('order_id') in adjustment.get('acknowledged', []) and r['status'] in ('Submitted','PreSubmitted')), position=result['position'],
                status='filled' if filled == len(selected) else 'unknown' if any(r['status']=='Unknown' for r in selected) or adjustment.get('outcome') == 'unknown'
                else 'rejected' if adjustment.get('outcome') == 'rejected' or any(r['status']=='Inactive' for r in selected)
                else 'canceled' if any(r['status'] in ('Cancelled','ApiCancelled') for r in selected)
                else 'working')
        # Standalone limit Trims are not legacy TP replacements, but still need
        # an explicit chart line. Do not attach unsupported TP-edit controls.
        standalone_exits = [dict(order_id=r['order_id'], price=r['price'],
            quantity=max(0,r['quantity']-r['filled']), status=r['status'],
            action='trim', editable=True, standalone=True, plan_id=str(r['order_id']))
            for r in rows if r['role'].startswith('trim_') and r['price']>0
            and r['status'] in ('Submitted','PreSubmitted','PendingSubmit','PendingCancel')
            and r['quantity']>r['filled']]
        if standalone_exits:
            result['pending_exits'] = result.get('pending_exits',[]) + standalone_exits
        if adjustment and adjustment.get('action')=='close':
            closing_ids=set(adjustment.get('latest_orders',[]))
            closing_pairs=[(oid,sl) for oid,sl in zip(adjustment['orders'],adjustment.get('stops',[])) if oid in closing_ids]
            closed=sum(min(1,by_id.get(oid,{}).get('filled',0)+by_id.get(sl,{}).get('filled',0)) for oid,sl in closing_pairs)
            pending_entries=any(r['role'].split('_')[0]=='entry' and r['status'] not in ('Filled','Cancelled','ApiCancelled') for r in rows)
            result['close_progress']=dict(requested=len(closing_pairs),filled=closed,remaining=abs(result['position']),
                status='completed' if result['known'] and not result['active'] and not pending_entries
                else 'unknown' if not result['known'] else 'working' if result['adjustment']['status'] in ('working','filled') else result['adjustment']['status'])
        close_row=next((r for r in rows if r['role']=='close'),None)
        if close_row:
            if (close_row['price']>0 and close_row['quantity']>close_row['filled']
                    and close_row['status'] in ('Submitted','PreSubmitted','PendingSubmit','PendingCancel')):
                result.setdefault('pending_exits',[]).append(dict(
                    order_id=close_row['order_id'],price=close_row['price'],
                    quantity=close_row['quantity']-close_row['filled'],status=close_row['status'],
                    action='close',close_order=True,plan_id=str(close_row['order_id']),
                    editable=result['known'] and close_row['status'] in ('Submitted','PreSubmitted')))
            result['close_progress']=dict(requested=close_row['quantity'],filled=close_row['filled'],remaining=abs(result['position']),
                status='completed' if result['known'] and not result['position'] and not result['active']
                else 'unknown' if not result['known'] else close_row['status'])
        if group.get('lots'):
            reserved=sum(r['quantity'] for r in result.get('pending_exits',[]))
            result['trim_available']=max(0,abs(result['position'])-reserved)
        if group.get('mode') == 'overnight_entry':
            result['broker_messages'] = [entry.message for t in trades.values()
                if t.order.orderId in group['ids'].values() for entry in t.log if entry.message]
            result.update(mode='overnight_entry', scalable=False, tif='OVERNIGHT' if parent and parent.contract.exchange == 'OVERNIGHT' else parent.order.tif if parent else 'DAY',
                          route=parent.contract.exchange if parent else '', protection=dict(status='not_requested'))
            errors = [entry for t in trades.values() if t.order.orderId in group['ids'].values()
                      for entry in t.log if entry.errorCode and entry.errorCode != 399 and
                      (200 <= entry.errorCode < 2100 or entry.errorCode >= 10000)]
            statuses = {r['status'] for r in rows}
            result['rejected'] = result['rejected'] or bool(errors and statuses <= {'Cancelled', 'ApiCancelled'})
            result['status'] = ('rejected' if result['rejected'] else 'unknown' if not result['known']
                else 'filled' if statuses == {'Filled'} else 'canceled' if statuses <= {'Cancelled', 'ApiCancelled'}
                else 'working' if statuses <= {'Submitted', 'PreSubmitted'} else 'pending')
        closing = next((r for r in rows if r['role'] == 'close'), None)
        if closing:
            result['closing'] = closing['status'] in ('Submitted', 'PreSubmitted', 'PendingSubmit', 'PendingCancel')
            result['close_status'] = closing['status']
            if group.get('mode') == 'overnight_entry':
                if closing['status'] in ('Submitted', 'PreSubmitted'): result['status'] = 'working'
                elif closing['status'] == 'Filled' and not result['position']: result['status'] = 'done'
        parents = [r for r in rows if r['role'].split('_')[0] == 'entry']
        result['order_ref'] = group.get('ref')
        result['tif'] = result.get('tif') or (parent.order.tif if parent else 'DAY')
        result['entry_type'] = parent.order.orderType if parent else 'LMT'
        result['allowed_tifs'] = ['DAY', 'GTC']
        if parent and parent.contract.secType == 'STK' and parent.contract.currency == 'USD' and parent.order.action in ('BUY', 'SELL') and parent.order.orderType == 'LMT':
            result['allowed_tifs'].append('OVERNIGHT')
        result['entry_editable'] = bool(parents and result['known'] and not result['position']
            and not group.get('pending_edit') and all(r['filled'] == 0 and
            r['status'] in ('Submitted', 'PreSubmitted') for r in rows))
        result['edit_snapshot'] = [dict(order_id=r['order_id'], price=r['price'], quantity=r['quantity'],
            filled=r['filled'], status=r['status'], tif=trades[r['order_id']].order.tif if r['order_id'] in trades else '') for r in rows]
        if group.get('pending_resize'):
            result['sync_error']=True
            result['scalable']=False
            for key in ('tp_projection','sl_projection'):
                if key in result: result[key]['known']=False
        result['add_allowed'] = bool(result.get('scalable'))
        result['trim_allowed'] = bool(result.get('scalable'))
        scaling_contract = parent.contract if parent else position.contract if position else None
        if scaling_contract and scaling_contract.secType in ('OPT', 'STK', 'FUT'):
            opposite = 'SELL' if (result['position'] or group['side']) > 0 else 'BUY'
            working = [t for t in conn.ib.openTrades() if t.order.account == account and t.contract.conId == cid]
            opposite_working = any(t.order.action == opposite for t in working)
            owned = group.get('origin_position', 0) + sum(
                ((1 if trades[r['order_id']].order.action == 'BUY' else -1) if r['order_id'] in trades
                 else group['side'] * (1 if r['role'].split('_')[0] == 'entry' else -1)) * r['filled']
                for r in rows)
            settled_unprotected = bool(result['known'] and result['position'] and not working
                and not group.get('pending_resize') and not group.get('pending_protection')
                and abs(owned - result['position']) < .000001)
            result['unprotected_scaling'] = settled_unprotected
            result['add_allowed'] = bool(settled_unprotected or scaling_contract.secType == 'FUT' and result.get('scalable'))
            result['trim_allowed'] = bool(result.get('scalable') or settled_unprotected)
            standalone_working=bool(working) and all(t.order.orderRef==group.get('ref') and
                any(r['order_id']==t.order.orderId and r['role'].startswith('trim_') for r in rows) and
                t.order.orderType=='LMT' and t.order.action==opposite and not t.order.ocaGroup and not t.order.parentId and
                t.orderStatus.status in ('Submitted','PreSubmitted') for t in working)
            reserved=sum(max(0,float(t.order.totalQuantity)-float(t.orderStatus.filled)) for t in working)
            result['unprotected_trim']=bool(result['known'] and result['position'] and abs(owned-result['position'])<.000001 and
                (not working or standalone_working) and not any(group.get(k) for k in ('pending_resize','pending_protection','pending_stop_trim','pending_trim_edit')))
            if result['unprotected_trim']:
                result['trim_available']=max(0,abs(result['position'])-reserved)
                result['trim_allowed']=result['trim_available']>=1
                # A sole standalone Trim can be resized back to the entire position.
                result['full_limit_trim_allowed'] = scaling_contract.secType == 'OPT' and len(working) <= 1

            result['independent_add']=bool(scaling_contract.secType=='OPT' and scaling_contract.right=='C' and result['position']<0 and result['known'] and abs(owned-result['position'])<.000001 and
                all(t.order.orderRef==group.get('ref') and t.orderStatus.status in ('Submitted','PreSubmitted') and
                    any(r['order_id']==t.order.orderId and r['role'].split('_')[0] in ('sl','tp','trim') for r in rows) for t in working))
            if result['independent_add']:result['add_allowed']=True
            if opposite_working and scaling_contract.secType=='OPT':result['add_allowed']=False
            if scaling_contract.secType == 'STK':
                from api.services.stock_scaling import eligible, trim_editable
                result['protected_stock_scaling'] = eligible(result, group, trades, working)
                result['stock_trim_editable'] = trim_editable(result, group, working)
                if result['protected_stock_scaling']:
                    result['add_allowed'] = result['trim_allowed'] = True
                    result['trim_available'] = abs(result['position'])
            result['add_block_reason'] = ('option_opposite_orders' if opposite_working and scaling_contract.secType == 'OPT'
                else 'orders_need_reconciliation' if not result['add_allowed'] else '')
        # A settled standalone stop can be split into retained protection and
        # an equal-sized broker OCA stop/Trim pair. No client-side fill resizing.
        active_rows = [r for r in rows if r['status'] not in ('Filled','Cancelled','ApiCancelled')]
        standalone_stops = [r for r in active_rows if r['role'].split('_')[0] == 'sl']
        free_stops=[r for r in standalone_stops if r['order_id'] in trades and not trades[r['order_id']].order.ocaGroup]
        free_stop_quantity=sum(r['quantity']-r['filled'] for r in free_stops)
        result['stop_trim_allowed'] = bool(scaling_contract and scaling_contract.secType == 'OPT'
            and result['known'] and abs(owned-result['position'])<.000001 and not group.get('lots')
            and not group.get('pending_stop_trim') and not group.get('pending_protection')
            and active_rows and all(r['role'].split('_')[0] in ('sl','trim') and r['status'] in ('Submitted','PreSubmitted') for r in active_rows)
            and free_stop_quantity>=1
            and sum(r['quantity']-r['filled'] for r in standalone_stops)==abs(result['position'])
            and len({r['price'] for r in free_stops})==1)
        if result['stop_trim_allowed']:result['trim_available']=free_stop_quantity
        result['trim_allowed'] = bool(result.get('trim_allowed') or result['stop_trim_allowed'])
        if group.get('manual_stop_quantity'):
            result['manual_stop_quantity']=True
            active=[r for r in rows if r['status'] not in ('Filled','Cancelled','ApiCancelled')]
            if result['known'] and active and all(r['status'] in ('Submitted','PreSubmitted') and r['role'].split('_')[0] in ('sl','trim') for r in active):
                result['unprotected_trim']=True
                result['stop_trim_allowed']=False
                result['trim_available']=max(0,abs(result['position'])-sum(r['quantity']-r['filled'] for r in active if r['role'].startswith('trim_')))
                result['trim_allowed']=result['trim_available']>=1
        if group.get('stock_adjustment', {}).get('pending'):
            result['sync_error'] = 'Stock adjustment needs broker reconciliation'
        if group.get('pending_add_edit'):
            result['sync_error'] = 'Add edit needs broker reconciliation'
        if group.get('pending_trim_edit'):
            result['sync_error'] = 'Trim edit needs broker reconciliation'
        if group.get('pending_stop_trim'):
            result['sync_error'] = 'Protected Trim needs broker reconciliation'
        if group.get('simple_adjustments') or (group.get('protection_request') and not group.get('lots') and scaling_contract and scaling_contract.secType in ('OPT','STK')):
            # Use actual chronological executions across all entries and trims.
            # Missing fills mean unknown P/L, never a fabricated zero.
            events={}; complete=True
            for row in rows:
                trade=trades.get(row['order_id'])
                fills=trade_fills(trade) if trade else []
                if sum(float(f.execution.shares) for f in fills)+.000001 < row['filled']:
                    complete=False
                for f in fills:
                    events[f.execution.execId]=(f.time,f.execution.execId,trade.order.action,float(f.execution.shares),float(f.execution.price))
            held=abs(group.get('origin_position',0));cost=held*group.get('origin_entry',0);realized=0.0
            multiplier=float(scaling_contract.multiplier or 1) if scaling_contract else 1
            for _,_,action,quantity,fill_price in sorted(events.values()):
                if action==('BUY' if group['side']==1 else 'SELL'):
                    held+=quantity;cost+=quantity*fill_price
                elif held and quantity<=held:
                    basis=cost/held
                    realized+=(fill_price-basis)*group['side']*quantity*multiplier
                    cost-=basis*quantity;held-=quantity
                else: complete=False
            complete=complete and abs(held-abs(result['position']))<.000001
            basis=cost/held if held else 0
            for role in ('tp','sl'):
                targets=[dict(order_id=r['order_id'],price=r['price'],quantity=max(0,r['quantity']-r['filled']),
                    entry=basis,side=group['side'],multiplier=multiplier) for r in rows
                    if r['role'].split('_')[0]==role and r['status'] in ('Submitted','PreSubmitted')]
                result[role+'_projection']=dict(known=complete and bool(targets),realized=realized,targets=targets)
        if group.get('manual_stop_quantity') and result['position']:
            # BE can create one aggregate stop outside the legacy per-entry lots.
            # Before any exit has filled, the verified current position basis is
            # sufficient even when reconnect recovery has no historical fills.
            # Do not substitute it for missing realized P/L after a trim/exit.
            no_exits = all(r['filled'] == 0 for r in rows if r['role'].split('_')[0] != 'entry')
            if no_exits:
                multiplier = float(scaling_contract.multiplier or 1) if scaling_contract else 0
                stops = [r for r in rows if r['role'].split('_')[0] == 'sl'
                         and r['status'] in ('Submitted', 'PreSubmitted')]
                targets = [dict(order_id=r['order_id'], price=r['price'], quantity=r['quantity']-r['filled'],
                                entry=result['entry'], side=group['side'], multiplier=multiplier) for r in stops]
                known = bool(result['known'] and not result.get('sync_error') and result['entry'] > 0
                    and multiplier > 0 and math.isfinite(multiplier)
                    and abs(owned-result['position']) < .000001
                    and group['side']*result['position'] > 0
                    and targets and all(0 < r['price'] < 1e100 and r['quantity'] > 0 for r in targets)
                    and abs(sum(r['quantity'] for r in targets)-abs(result['position'])) < .000001)
                result['sl_projection'] = dict(known=known, realized=0.0, targets=targets)
        from api.services.chart_position_recovery import checkpoint as position_checkpoint
        boundary = position_checkpoint(self, account, cid)
        if group.get('stock_opening_orders'):
            result['position_history_retained'] = True
        if boundary:
            from api.services.chart_flat_recovery import active_old_order
            result['position_history_retained'] = True
            if active_old_order(boundary, raw_trades, account, cid):
                result.update(known=False, status='unknown', sync_error='A historical order is active again')
                for key in ('add_allowed','trim_allowed','protection_manageable','scalable'):
                    result[key] = False
        if group.get('pending_tif'):
            result.update(broker_pending=True, sync_error='Time in force change awaiting broker confirmation', entry_editable=False)
        self.action_availability(conn, account, scaling_contract, result)
        if attribution_view is not None and not attribution_view['known']:
            result['protection']['status']='unknown'
            result['protection_manageable']=False
            result['scalable']=False
            for key in ('add_allowed','trim_allowed','full_limit_trim_allowed','stop_trim_allowed','unprotected_trim','protection_cancelable','entry_editable','protected_stock_scaling','stock_trim_editable'):
                result[key]=False
        from api.services.chart_position_recovery import recover
        if recover(self, conn, account, cid, group, result):
            return self.state(conn, cid)
        from api.services.chart_day_history import inactive_day_history
        if draft and result.get('sync_error') == ownership_error and not result.get('broker_pending_orders'):
            result['flat_draft'] = draft
        # Buy/Sell can start a separate preview. The selected group's own
        # actions keep their original state; recovery rechecks IB on click.
        if (not result['known'] and result['enabled'] and not result.get('account_position', result['position'])
                and (result.get('flat_draft') or not result.get('sync_error'))
                and not result.get('broker_pending_orders') and not result.get('closing')
                and all(row['status'] in ('Filled', 'Cancelled', 'ApiCancelled', 'Unknown') for row in rows)
                and not any(t.order.account == account and t.contract.conId == cid for t in conn.ib.openTrades())):
            result['can_preview_new_entry'] = True
        # A single unprotected option parent can be canceled after a partial fill.
        # Publish its broker identity separately from the entry amendment capability.
        if (result['known'] and result['position'] and not result.get('sync_error')
                and not result.get('broker_pending') and not group.get('pending_edit')
                and len(rows) == 1 and rows[0]['role'] == 'entry'):
            row = rows[0]
            trade = trades.get(row['order_id'])
            if (trade and trade.contract.secType == 'OPT' and trade.contract.conId == cid
                    and trade.order.account == account and trade.order.orderRef == group.get('ref')
                    and trade.order.orderId == row['order_id'] and not trade.order.parentId
                    and trade.order.clientId == conn.ib.client.clientId
                    and group.get('perms', {}).get('entry')
                    and row['status'] in ('Submitted', 'PreSubmitted') and 0 < row['filled'] < row['quantity']):
                result['partial_entry_cancel'] = dict(order_id=row['order_id'], client_id=trade.order.clientId,
                                                      perm_id=group['perms']['entry'])
        if result.get('entry_editable') and not result.get('broker_pending') and not result.get('sync_error'):
            from api.services.chart_original_entry import descriptor
            original = descriptor(conn, account, cid, group, parent)
            if original:
                result['original_entry'] = original
        if inactive_day_history(self, conn, account, cid, group, result):
            result['inactive_day_history'] = True
        return result

    @staticmethod
    def action_availability(conn, account, contract, result):
        if any(row.get('status') == 'Unknown' for row in result.get('broker_pending_orders', [])):
            result.update(known=False, status='unknown', broker_pending=True, sync_error='External order status needs verification')
            result.setdefault('protection', {})['status'] = 'unknown'
            for name in ('add_allowed','trim_allowed','stop_trim_allowed','protection_manageable','protection_cancelable','entry_editable','scalable'):
                result[name] = False
        # UI hints use the already synchronized broker cache: never block chart
        # updates on collateral reads. Execution still performs fresh validation.
        size = abs(result.get('position', 0))
        ready = bool(result.get('known') and result.get('enabled') and not result.get('closing') and not result.get('sync_error'))
        result['full_limit_trim_allowed'] = bool(ready and result.get('full_limit_trim_allowed')
            and result.get('account_position', result.get('position')) == result.get('position'))
        if not ready:
            result['protected_stock_scaling'] = result['stock_trim_editable'] = False
        result['close_allowed'] = bool(ready and result.get('active') and (not result.get('position_only') or result.get('position_manageable')))
        result['be_allowed'] = bool(ready and size and result.get('entry', 0) > 0 and not result.get('be_applied') and
            (result.get('sl') or contract and contract.secType in ('STK', 'OPT') and (result.get('protection_manageable') or result.get('unprotected_trim'))))
        if not result.get('enabled'):
            for name in ('add_allowed','trim_allowed','protection_manageable','protection_cancelable'):
                result[name] = False
        if not contract: return
        result['add_available'] = max(0, (10 if contract.secType in ('OPT','FUT') else 1000) - size)
        result['trim_available'] = result.get('trim_available', size)
        try:
            if contract.secType == 'OPT' and contract.right == 'C' and result.get('position', 0) < 0:
                standard = contract.currency == 'USD' and contract.multiplier == '100' and contract.tradingClass == contract.symbol
                result['add_available'] = min(result['add_available'], math.floor(unreserved_stock_shares(conn, account, contract, cached=True) / 100)) if standard else 0
            if contract.secType == 'STK' and result.get('position', 0) > 0:
                free = unreserved_stock_shares(conn, account, contract, cached=True)
                reserved = any(p.account == account and p.contract.secType == 'OPT' and p.contract.symbol == contract.symbol and p.contract.right == 'C' and p.position < 0 for p in conn.ib.positions()) or any(t.order.account == account and (t.contract.secType == 'BAG' or t.contract.secType == 'OPT' and t.contract.symbol == contract.symbol and t.contract.right == 'C' and t.order.action == 'SELL') for t in conn.ib.openTrades())
                if reserved:
                    result['be_allowed'] = result['close_allowed'] = False
                    result['trim_available'] = min(result['trim_available'], free) if result.get('unprotected_trim') else 0
        except (ValueError, TypeError, AttributeError):
            result['trim_available'] = 0
            if contract.secType != 'STK' or result.get('position', 0) <= 0: result['add_available'] = 0
            if contract.secType == 'STK': result['be_allowed'] = result['close_allowed'] = False
        if contract.secType == 'STK' and size != int(size):
            # Whole-share adjustments preserve the fractional remainder. Full-position
            # exits and paired protection still require a whole holding.
            for name in ('close_allowed', 'be_allowed', 'protection_manageable', 'protected_stock_scaling'):
                result[name] = False
            if result.get('position', 0) <= 0:
                result['trim_allowed'] = result['unprotected_trim'] = False
        result['add_allowed'] = bool(ready and result.get('add_allowed') and result['add_available'] >= 1)
        result['trim_allowed'] = bool(ready and result.get('trim_allowed') and size > 1 and result['trim_available'] >= 1)

    @staticmethod
    def protection_progress(rows, position, lots=None):
        uncertain = any(r['status'] in ('Unknown', 'Inactive') for r in rows)
        contingent = {'tp': 0, 'sl': 0}
        if not lots:
            # Stock brackets have one parent rather than per-contract lots.
            parent = next((r for r in rows if r['role'] == 'entry'), None)
            if parent and parent['filled'] == 0:
                lots = [dict(entry=parent['order_id'], **{r['role']: r['order_id']
                    for r in rows if r['role'] in ('tp', 'sl')})]
        if lots:
            by_id = {r['order_id']: r for r in rows}
            held = set()
            for lot in lots:
                parent = by_id.get(lot['entry'])
                if parent and parent['filled'] == 0:
                    held.update(lot[r] for r in ('tp', 'sl') if r in lot)
            for row in rows:
                role = row['role'].split('_')[0]
                if row['order_id'] in held and role in contingent and row['status'] in ('Submitted', 'PreSubmitted'):
                    contingent[role] += max(0, row['quantity'] - row['filled'])
            rows = [r for r in rows if r['order_id'] not in held]
        quantities = {role: sum(max(0, r['quantity']-r['filled']) for r in rows
            if r['role'].split('_')[0] == role and r['status'] in ('Submitted','PreSubmitted')) for role in ('tp','sl')}
        size = abs(position)
        return dict(**quantities, pending_entry_tp=contingent['tp'], pending_entry_sl=contingent['sl'], remaining_position=size,
                    status='unknown' if uncertain else 'flat' if size == 0
                    else 'covered' if quantities['tp'] == size and quantities['sl'] == size else 'needs_review')

    def request_status(self, conn, cid, request_id, expected_mode=None):
        """Read-only reconciliation. Never replay a broker write."""
        account = paper_account(conn)
        mode = 'paper' if account.startswith('DU') else 'live'
        if expected_mode is not None and expected_mode != mode:
            raise ValueError('Account changed; refresh before checking this request.')
        result = self._request_status(conn, account, cid, request_id)
        return dict(result, account_mode=mode) if expected_mode is not None else result

    def _request_status(self, conn, account, cid, request_id):
        request_id = str(UUID(request_id))
        with self.database() as db:
            row = db.execute('SELECT body,result FROM chart_paper_requests WHERE id=? AND account=?', (request_id, account)).fetchone()
        if not row:
            # Serialized with execute(): no ledger row means no broker write started.
            # Reserve the UUID as rejected so a delayed HTTP submission cannot run later.
            tombstone = json.dumps(dict(con_id=cid, group_id=self.group_id, not_started=True), sort_keys=True)
            result = json.dumps(dict(success=False, status='rejected', message='Request did not start; no order was sent'))
            with self.database() as db:
                inserted = db.execute('INSERT OR IGNORE INTO chart_paper_requests VALUES(?,?,?,?)',
                                      (request_id, account, tombstone, result)).rowcount
            return dict(confirmed=bool(inserted), status='rejected' if inserted else 'unknown')
        body = json.loads(row[0])
        if body.get('group_id') != self.group_id: raise ValueError('Request order group mismatch')
        if body.get('con_id') != cid: raise ValueError('Request contract mismatch')
        result = json.loads(row[1]) if row[1] else {}
        if body.get('action') == 'reconcile_flat_history':
            if body.get('resume_checkpoint') and result.get('status') in ('acknowledged', 'rejected', 'reconciled'):
                return dict(confirmed=True, status=result['status'])
            with self.database() as db:
                saved = db.execute('SELECT 1 FROM chart_flat_checkpoints WHERE request_id=? AND account=? AND con_id=?', (request_id, account, cid)).fetchone()
                status = 'reconciled' if saved else 'rejected'
                db.execute('UPDATE chart_paper_requests SET result=? WHERE id=? AND account=?',
                           (json.dumps(dict(result, success=bool(saved), status=status, awaiting_broker=False)), request_id, account))
            return dict(confirmed=True, status=status)
        if result.get('operator_release'):
            return dict(confirmed=True,status='released',message='Operator released the lock; original outcome remains unknown')
        legacy_inactive = any(r.get('status') == 'Inactive' for r in result.get('state', {}).get('orders', []))
        pending_close = (self.group(account, cid) or {}).get('close_cancellation', {}).get('request_id') == request_id
        if not pending_close and not legacy_inactive and result.get('status') in ('acknowledged','rejected','working','filled','canceled','pending','done','reconciled'):
            reply = dict(confirmed=True, status=result['status'])
            if result.get('recovery_message'): reply['message'] = result['recovery_message']
            return reply
        original_edit = body.get('action') == 'amend_original_entry'
        price_records = None
        if original_edit:
            # Capture IB's raw terms before inspecting SDK state, even after a disconnect.
            from api.services.chart_order_tif import read
            authoritative = read(conn, account, cid, body)
        elif body.get('action') == 'edit_entry' and 'price' in body and not body.get('cancel'):
            from api.services.chart_original_entry import read_pending_price
            authoritative, price_records = read_pending_price(conn, self.group(account, cid) or {}, request_id)
        else:
            authoritative = conn._bounded_order_read(conn.ib.reqOpenOrders, timeout_seconds=3)
        state = self.state(conn, cid)
        group = self.group(account, cid) or {}
        if not state['known'] and not original_edit:
            return dict(confirmed=False, status='unknown')
        def resolved(status, message=None):
            # Retain the original broker-flat observation when replacing a legacy submit reply.
            if body.get('action') == 'submit':
                from core.archived_order_group import unfilled_submit_at_flat
                if unfilled_submit_at_flat(request_id, result.get('state') or {}):
                    result['initial_flat_submit'] = request_id
            # Persist reconciliation: a later read/restart must not resurrect the lock.
            if group.get('pending_edit') == request_id:
                group.pop('pending_edit'); self.save_group(account, cid, group)
            if group.get('pending_tif') == request_id:
                group.pop('pending_tif'); self.save_group(account, cid, group)
            with self.database() as db:
                db.execute('UPDATE chart_paper_requests SET result=? WHERE id=? AND account=?',
                    (json.dumps(dict(result, success=status != 'rejected', status=status, awaiting_broker=False, state=state,
                                     **(dict(message=message, recovery_message=message) if message else {}))), request_id, account))
            return dict(confirmed=True, status=status, **(dict(message=message) if message else {}))
        if original_edit:
            from api.services.chart_original_entry import reconcile
            status = reconcile(conn, account, cid, body, group, authoritative)
            if status == 'acknowledged' and group.get('pending_edit') == request_id and 'tif' in group:
                group['tif'] = body['tif']
            if status == 'reconciled':
                return resolved(status, 'IB confirms the original order remains working at its previous terms; no request was resent.')
            return resolved(status) if status else dict(confirmed=False, status='unknown')
        if body.get('action') == 'amend_exit_tif':
            from api.services.chart_order_tif import reconcile
            status = reconcile(conn, account, cid, body)
            return resolved(status) if status else dict(confirmed=False, status='unknown')
        # Legacy manual BE on an unadopted holding failed before its durable
        # protection intent (and therefore before placeOrder). Only reconcile
        # this exact no-group case after fresh all-client and position reads.
        if (not group and body.get('action') == 'be' and body.get('manual_stop_quantity') is True
                and str(body.get('expected_ref', '')).startswith('WheelPaper:position:')
                and state.get('position_only') and state.get('order_ref') == body.get('expected_ref')
                and state.get('edit_snapshot') == body.get('expected_snapshot')):
            opened = conn._bounded_order_read(conn.ib.reqAllOpenOrders, timeout_seconds=3)
            positions = conn._bounded_order_read(conn.ib.reqPositions, timeout_seconds=3)
            fresh = self.state(conn, cid)
            if (not self.group(account,cid) and not self.group_choices(account,cid)
                    and fresh.get('known') and fresh.get('position_only')
                    and fresh.get('order_ref') == body.get('expected_ref')
                    and fresh.get('edit_snapshot') == body.get('expected_snapshot')
                    and self.group_size(conn,account,cid,positions) == state.get('position')
                    and not any(t.order.account==account and t.contract.conId==cid and not t.isDone() for t in opened)):
                return resolved('rejected')
            return dict(confirmed=False,status='unknown')
        operation = group.get('stock_adjustment', {})
        if operation.get('id') == request_id and (body.get('action') == operation.get('action') or body.get('action') == 'cancel_trim' and operation.get('action') == 'resize_trim'):
            from api.services.stock_scaling import reconcile as reconcile_stock
            status = reconcile_stock(self, conn, account, cid, group, authoritative)
            if status:
                group = self.group(account, cid)
                group['stock_adjustment']['pending'] = False
                self.save_group(account, cid, group)
                return resolved(status)
            return dict(confirmed=False, status='unknown')
        if body.get('action') == 'manage_broker_order':
            from api.services.chart_broker_orders import reconcile
            status = reconcile(self.path, conn, cid, body)
            return resolved(status) if status != 'unknown' else dict(confirmed=False, status='unknown')
        if body.get('action') in ('cancel_trim','cancel_exit') and body.get('expected_ref') == group.get('ref'):
            roles=('trim',) if body['action']=='cancel_trim' else ('tp','sl','close')
            target=next((r for r in state['orders'] if r['order_id']==body.get('order_id') and r['role'].split('_')[0] in roles),None)
            if target and target['status'] in ('Cancelled','ApiCancelled','Filled'):
                return resolved('filled' if target['status']=='Filled' else 'canceled')
        if body.get('action') == 'submit' and group.get('ref') == 'WheelPaper:' + request_id:
            # Transport loss after sending is not broker rejection. Resolve only
            # a complete, exact fresh broker snapshot; never send missing legs.
            ids = group.get('ids', {})
            working = {t.order.orderId:t for t in authoritative
                if t.order.account == account and t.contract.conId == cid
                and t.order.orderRef == group['ref']
                and t.orderStatus.status in ('Submitted','PreSubmitted')}
            # A fast fill can finish before reconnection: absence from open orders
            # is not rejection. Include only terminal trades resolved by state().
            for oid, trade in getattr(self, '_resolved_trades', {}).items():
                if (trade.order.account == account and trade.contract.conId == cid
                        and trade.order.orderRef == group['ref']
                        and trade.orderStatus.status in ('Filled','Cancelled','ApiCancelled')):
                    working.setdefault(oid, trade)
            if ids and set(ids.values()) <= set(working):
                matches = True
                totals = {}
                for role, oid in ids.items():
                    leg = role.split('_')[0]; trade = working[oid]; order = trade.order
                    totals[leg] = totals.get(leg, 0) + float(order.totalQuantity)
                    kind = body.get('entry_type','LMT') if leg == 'entry' else 'LMT' if leg == 'tp' else 'STP'
                    expected_price = body.get('entry') if leg == 'entry' else body.get(leg)
                    actual_price = order.auxPrice if kind == 'STP' else order.lmtPrice
                    action = 'BUY' if (body.get('side') == 1) == (leg == 'entry') else 'SELL'
                    matches = matches and leg in ('entry','tp','sl') and order.action == action and order.orderType == kind
                    matches = matches and (kind == 'MKT' or actual_price == expected_price)
                    matches = matches and order.tif == (body.get('tif','DAY') if leg == 'entry' else 'GTC')
                expected_legs = {'entry'} | {leg for leg in ('tp','sl') if body.get(leg) is not None}
                if matches and set(totals) == expected_legs and all(q == body.get('quantity') for q in totals.values()):
                    return resolved('reconciled')
        if result.get('awaiting_broker'):
            original = result.get('state', {})
            expected = {r['order_id'] for r in original.get('orders', [])}
            rows = state.get('orders', [])
            working = {t.order.orderId for t in authoritative if t.order.account==account
                       and t.contract.conId==cid and t.order.orderRef==original.get('order_ref')
                       and t.orderStatus.status in ('Submitted','PreSubmitted')}
            terminal = {r['order_id'] for r in rows if r['status'] in ('Filled','Cancelled','ApiCancelled')}
            if expected and state.get('order_ref')==original.get('order_ref') and expected <= working | terminal:
                return resolved('rejected' if state.get('rejected') else 'reconciled')
            return dict(confirmed=False,status='unknown')
        if group.get('pending_add_edit', {}).get('id') == request_id:
            from api.services.chart_add_quantity import reconcile
            status = reconcile(self, account, cid, request_id, state, authoritative)
            return resolved(status) if status else dict(confirmed=False, status='unknown')
        if body.get('action')=='resize_trim' and group.get('pending_trim_edit',{}).get('id')==request_id:
            operation=group['pending_trim_edit'];ids=operation.get('replacement_ids') or operation['ids']
            by_id={r['order_id']:r for r in state['orders']}
            allowed=('Submitted','PreSubmitted','Filled','Cancelled','ApiCancelled') if operation.get('replacement_ids') else ('Filled','Cancelled','ApiCancelled')
            if ids and all(by_id.get(oid,{}).get('status') in allowed for oid in ids):
                group.pop('pending_trim_edit',None);group.pop('pending_protection',None);group.pop('pending_stop_trim',None);self.save_group(account,cid,group)
                return resolved('reconciled')
            return dict(confirmed=False,status='unknown')
        if body.get('action') == 'trim' and group.get('pending_stop_trim', {}).get('id') == request_id:
            operation = group['pending_stop_trim']
            rows_by_id = {r['order_id']:r for r in state['orders']}
            ids = operation.get('ids', [])
            # Cancellation-only recovery ends the request without submitting exits.
            old_ids=operation.get('old_ids',[])
            if not ids and old_ids and all(rows_by_id.get(oid,{}).get('status') in ('Filled','Cancelled','ApiCancelled') for oid in old_ids):
                group.pop('pending_stop_trim',None);group.pop('pending_protection',None);self.save_group(account,cid,group)
                return resolved('canceled')
            # Missing or unsent members remain unknown; reads never replay them.
            if ids and all(rows_by_id.get(oid, {}).get('status') in ('Submitted','PreSubmitted','Filled','Cancelled','ApiCancelled') for oid in ids):
                group.pop('pending_stop_trim', None);self.save_group(account,cid,group)
                return resolved('rejected' if any(rows_by_id[oid]['status']=='Inactive' for oid in ids) else 'reconciled')
            return dict(confirmed=False,status='unknown')
        if body.get('action')=='trim' and group.get('simple_trim',{}).get('request_id')==request_id and group.get('ref')==body.get('expected_ref'):
            oid=group['simple_trim']['order_id']
            row=next((r for r in state['orders'] if r['order_id']==oid),None)
            if row and row['status'] in ('Filled','Cancelled','ApiCancelled'):
                return resolved('rejected' if row['status']=='Inactive' else 'reconciled')
            if any(t.order.orderId==oid and t.order.account==account and t.contract.conId==cid and t.order.orderRef==group['ref'] and t.orderStatus.status in ('Submitted','PreSubmitted') for t in authoritative):
                return resolved('reconciled')
        if body.get('action') == 'close':
            operation = group.get('close_request', {})
            if operation.get('request_id') == request_id:
                oid = operation['order_id']
                candidates = [(t.order.orderId, t) for t in authoritative] + list(getattr(self, '_resolved_trades', {}).items())
                for resolved_id, trade in candidates:
                    order = trade.order
                    if (resolved_id != oid or order.account != account or trade.contract.conId != cid
                            or order.orderRef != group.get('ref')):
                        continue
                    if (order.action != operation['action'] or order.orderType != operation['kind']
                            or float(order.totalQuantity) != operation['quantity']
                            or order.tif != operation['tif']
                            or operation['kind'] == 'LMT' and order.lmtPrice != operation['price']):
                        continue
                    status = trade.orderStatus.status
                    if status in ('Filled','Cancelled','ApiCancelled'):
                        return resolved('rejected' if status == 'Inactive' else 'reconciled')
                    if trade in authoritative and status in ('Submitted','PreSubmitted'):
                        return resolved('reconciled')
                return dict(confirmed=False, status='unknown')
        if body.get('action')=='close' and state['known']:
            cancellation=group.get('close_cancellation',{})
            if cancellation.get('request_id')==request_id:
                rows={r['order_id']:r for r in state['orders']}
                if all(rows.get(oid,{}).get('status') in ('Filled','Cancelled','ApiCancelled')
                       for oid in cancellation['parents']):
                    # Only the cancellation phase ran. Release the uncertainty lock;
                    # never send the remaining close writes from a status read.
                    group.pop('close_cancellation',None);self.save_group(account,cid,group)
                    return resolved('reconciled')
        if body.get('action')=='resize_trim' and state['known'] and group.get('ref')==body.get('expected_ref'):
            operation=group.get('pending_resize',{})
            if operation.get('id')==request_id:
                working={t.order.orderId:t for t in authoritative if t.order.account==account and t.contract.conId==cid and t.order.orderRef==group['ref']}
                rows={r['order_id']:r for r in state['orders']}
                changes=operation['changes']
                if all(rows.get(c['order_id'],{}).get('status')=='Filled' or c['order_id'] in working
                       and working[c['order_id']].orderStatus.status in ('Submitted','PreSubmitted')
                       and working[c['order_id']].order.lmtPrice==c['price'] for c in changes):
                    for change in changes:self.finish_resize_change(account,cid,change,operation['plan_id'])
                    group=self.group(account,cid);group.pop('pending_resize',None);self.save_group(account,cid,group)
                    return resolved('reconciled')
        if body.get('action') == 'cancel_protection' and state['known'] and group.get('ref') == body.get('expected_ref'):
            rows = self.protection_cancel_rows(state,group,body.get('role'))
            if rows and all(r['status'] in ('Filled', 'Cancelled', 'ApiCancelled') for r in rows):
                group['requested_protection']=[r for r in group.get('requested_protection',['tp','sl']) if body.get('role') and r!=body['role']]
                self.save_group(account,cid,group)
                return resolved('canceled')
        if (body.get('action') == 'set_protection' or body.get('action') == 'be' and group.get('protection_request', {}).get('id') == request_id) and state['known'] and group.get('ref') == body.get('expected_ref'):
            operation=group.get('protection_request', {})
            if operation.get('id')==request_id:
                targets=[r for r in state['orders'] if r['order_id'] in operation['ids'].values()]
                if len(targets)==len(operation['ids']) and all(r['status'] in ('Submitted','PreSubmitted','Filled','Cancelled','ApiCancelled') for r in targets):
                    group.pop('pending_protection',None); self.save_group(account,cid,group)
                    return resolved('reconciled')
            elif all(r['status'] in ('Filled','Cancelled','ApiCancelled') for r in state['orders'] if r['role'].split('_')[0] in ('tp','sl')):
                group.pop('pending_protection',None); self.save_group(account,cid,group)
                return resolved('canceled')
        if body.get('action') in ('trim','close') and state['known']:
            adjustment=group.get('adjustment',{})
            ids=set(adjustment.get('latest_orders',[]))
            if adjustment.get('request_id')==request_id and ids:
                working={t.order.orderId:t for t in authoritative if t.order.account==account and t.contract.conId==cid and t.order.orderRef==group.get('ref')}
                rows={r['order_id']:r for r in state['orders']}
                if all(rows.get(oid,{}).get('status')=='Filled' or oid in working and working[oid].orderStatus.status in ('Submitted','PreSubmitted') and working[oid].order.lmtPrice==adjustment.get('target_price') for oid in ids):
                    adjustment['acknowledged']=list(set(adjustment.get('acknowledged',[]))|ids)
                    adjustment['outcome']='acknowledged';self.save_group(account,cid,group)
                    return resolved('reconciled')
        if body.get('action') == 'add' and group.get('ref') == body.get('expected_ref'):
            operation = group.get('simple_add', {})
            if operation.get('request_id') == request_id and operation.get('order_id'):
                oid = operation['order_id']
                candidates = [(t.order.orderId,t) for t in authoritative] + list(getattr(self,'_resolved_trades',{}).items())
                for resolved_id, trade in candidates:
                    order=trade.order
                    if (resolved_id!=oid or order.account!=account or trade.contract.conId!=cid
                        or order.orderRef!=group.get('ref') or order.action!=operation['action']
                        or order.orderType!=operation['kind'] or order.totalQuantity!=operation['quantity']
                        or order.tif!=operation['tif']): continue
                    if order.orderType!='MKT' and getattr(order,'auxPrice' if order.orderType=='STP' else 'lmtPrice')!=operation['price']: continue
                    if trade.orderStatus.status in ('Filled','Cancelled','ApiCancelled'):
                        return resolved('rejected' if trade.orderStatus.status=='Inactive' else 'reconciled')
                    if trade in authoritative and trade.orderStatus.status in ('Submitted','PreSubmitted'):
                        return resolved('reconciled')
                return dict(confirmed=False,status='unknown')
        if body.get('action')=='amend_add' and state['known'] and group.get('ref')==body.get('expected_ref'):
            oid=body.get('order_id')
            lot=next((l for l in (group.get('lots') or group.get('stock_brackets',[])) if l['entry']==oid),None)
            row=next((r for r in state['orders'] if r['order_id']==oid),None)
            if lot and row:
                if row['filled'] or row['status']=='Filled': return resolved('filled')
                if row['status'] in ('Cancelled','ApiCancelled'): return resolved('canceled')
                matches=[t for t in authoritative if t.order.orderId==oid and t.order.account==account
                         and t.contract.conId==cid and t.order.orderRef==group['ref']
                         and t.orderStatus.status in ('Submitted','PreSubmitted') and t.order.orderType in ('LMT','STP')]
                if len(matches)==1 and getattr(matches[0].order,'lmtPrice' if matches[0].order.orderType=='LMT' else 'auxPrice')==body.get('price'):
                    return resolved('reconciled')
        if body.get('action') == 'cancel_add' and state['known'] and group.get('ref') == body.get('expected_ref'):
            lot = next((lot for lot in (group.get('lots') or group.get('stock_brackets', [])) if lot['entry'] == body.get('order_id')), None)
            rows = {r['order_id']: r for r in state['orders']}
            parent = rows.get(body.get('order_id'))
            if lot and parent:
                if parent['status'] == 'Filled' or (parent['filled'] and any(r in lot for r in ('tp','sl'))):
                    return resolved('filled')
                if parent['status'] in ('Cancelled','ApiCancelled') and all(
                        rows.get(lot[r], {}).get('status') in ('Cancelled','ApiCancelled') for r in ('tp','sl') if r in lot):
                    return resolved('canceled')
        if body.get('action') in ('amend','be') and state['known'] and group.get('ref') == body.get('expected_ref'):
            role='sl' if body['action']=='be' else body.get('role')
            if self.legacy_close_amend(group, body): role='close'
            target_ids={oid for key,oid in group.get('ids',{}).items() if key.split('_')[0]==role}
            if body.get('order_id') is not None: target_ids &= {body['order_id']}
            elif role=='tp': target_ids -= {lot['tp'] for lot in group.get('lots',[]) if lot.get('closing')}

            rows=[r for r in state['orders'] if r['order_id'] in target_ids]
            if body.get('restore_trim') and rows and all(r['status']=='Filled' for r in rows):
                self.finish_trim_restore(account,cid,group,body['order_id'])
                return resolved('filled')
            if rows and not state['active'] and not state['position']:
                return resolved('done')
            # Only actual broker snapshot rows can release an uncertain amendment.
            working=[t for t in authoritative if t.order.orderId in target_ids and t.order.account==account
                     and t.contract.conId==cid and t.order.orderRef==group.get('ref')]
            live_rows=[r for r in rows if r['status'] not in ('Filled','Cancelled','ApiCancelled')]
            if body['action']=='amend' and live_rows and {t.order.orderId for t in working}=={r['order_id'] for r in live_rows} and all(
                    t.orderStatus.status in ('Submitted','PreSubmitted') and getattr(t.order,'auxPrice' if role=='sl' else 'lmtPrice')==body.get('price') for t in working):
                if body.get('restore_trim'):
                    self.finish_trim_restore(account,cid,group,body['order_id'])
                if role=='close' and group.get('close_request',{}).get('order_id')==body.get('order_id'):
                    group['close_request']['confirmed_price']=body['price']
                    self.save_group(account,cid,group)
                return resolved('reconciled')
        if body.get('action') == 'edit_entry' and state['known']:
            original = group.get('ref') == body.get('expected_ref')
            if original and group.get('pending_edit') == request_id:
                rows = state.get('orders', [])
                if rows and all(r['role'].split('_')[0] == 'entry' and r['status'] in ('Filled','Cancelled','ApiCancelled') for r in rows) and any(r['filled'] for r in rows):
                    # An amendment/replacement can race with a fill. Terminal
                    # original parents resolve uncertainty, never authorize replay.
                    return resolved('reconciled')
            if original and body.get('cancel') is True and group.get('pending_edit') == request_id:
                rows = state.get('orders', [])
                if rows and all(r['role'].split('_')[0] == 'entry' and r['status'] in ('Filled','Cancelled','ApiCancelled') for r in rows):
                    return resolved('reconciled')
            if original and state['orders'] and not state['position'] and all(
                    r['status'] in ('Cancelled', 'ApiCancelled') and not r['filled'] for r in state['orders']):
                # A delayed cancellation can finish after the replacement timed out.
                # Release the old request, but never submit its replacement on a GET.
                return resolved('canceled', None if body.get('cancel') else
                                'Original entry canceled. No replacement order was submitted.')
            # For a price-only edit, a fresh broker snapshot of that same order
            # resolves uncertainty even if IB retained the old price. Never resend.
            parent_ids = [oid for role, oid in group.get('ids', {}).items() if role.split('_')[0] == 'entry']
            # OVT price changes cancel/replace too; an unchanged working parent
            # cannot resolve that cancellation, even if only price was sent.
            price_only = (group.get('pending_edit') == request_id and 'price' in body and not body.get('cancel')
                and not (group.get('mode') == 'overnight_entry' and state.get('tif') == 'OVERNIGHT'))
            if price_only and any(k in body for k in ('quantity', 'tif')):
                # The full editor includes unchanged size/TIF. Compare its
                # validated original snapshot, never the locally mutated order,
                # before applying the existing price-only recovery rule.
                originals = [r for r in body.get('expected_snapshot', []) if r.get('order_id') in parent_ids]
                price_only = (bool(parent_ids) and len(originals) == len(parent_ids)
                    and {r['order_id'] for r in originals} == set(parent_ids)
                    and all(r.get('filled') == 0 for r in originals)
                    and ('quantity' not in body or body['quantity'] == sum(r['quantity'] for r in originals))
                    and ('tif' not in body or all(r.get('tif') == body['tif'] for r in originals)))
            if original and price_only and len(parent_ids) == 1:
                from api.services.chart_original_entry import confirms_working_parent
                if confirms_working_parent(conn, account, cid, group, parent_ids[0], body, authoritative, price_records):
                    return resolved('reconciled')
                # A locally updated price is not evidence after a timeout.
                return dict(confirmed=False, status='unknown')
            parents = [r for r in state['orders'] if r['role'].split('_')[0] == 'entry']
            identity = group.get('ref') in (body.get('expected_ref'), 'WheelPaper:' + request_id)
            matches = identity and bool(parents) and all(r['status'] in ('Submitted','PreSubmitted') and not r['filled'] for r in parents)
            if 'price' in body: matches = matches and all(r['price'] == body['price'] for r in parents)
            if 'quantity' in body: matches = matches and sum(r['quantity'] for r in parents) == body['quantity']
            if 'tif' in body: matches = matches and state['tif'] == body['tif']
            if body.get('cancel'): matches = identity and all(r['status'] in ('Cancelled','ApiCancelled') and not r['filled'] for r in state['orders'])
            if matches:
                if group.get('pending_edit') == request_id:
                    return resolved('reconciled')
        return dict(confirmed=False,status='unknown')

    def execute(self, conn, cid, body):
        account=paper_account(conn,True)
        request_id=str(UUID(str(body.get('request_id',''))))
        if self.group_id: body=dict(body,group_id=self.group_id)
        encoded=json.dumps(dict(body,con_id=cid),sort_keys=True,allow_nan=False)
        with self.database() as db:
            old=db.execute('SELECT account,body,result FROM chart_paper_requests WHERE id=?',(request_id,)).fetchone()
            if old:
                if old[:2]!=(account,encoded): raise ValueError('Request identifier already used')
                return json.loads(old[2]) if old[2] else dict(success=False,status='unknown',message='Previous request needs broker reconciliation; not replayed')
            db.execute('INSERT INTO chart_paper_requests VALUES(?,?,?,NULL)',(request_id,account,encoded))
        action_returned = False
        try:
            if not account.startswith('DU'):
                from api.services.live_options import validate
                validate(conn,contracts.resolve(conn,cid),body,self.state(conn,cid))
            previous_rejections = {t.order.orderId for t in conn.ib.trades()
                if t.order.account == account and t.contract.conId == cid and t.orderStatus.status == "Inactive"}
            operation_result = self.perform(conn,account,cid,body,request_id)
            action_returned = True
            confirmed_price_edit = body.get('action') in ('amend', 'be', 'amend_add') or (body.get('action') == 'edit_entry'
                and 'price' in body and not any(k in body for k in ('quantity', 'tif', 'cancel')))
            if body.get('cancel') is not True and not confirmed_price_edit: conn.ib.sleep(.2)
            group = self.group(account, cid)
            if group and group.get('adjustment', {}).get('request_id') == request_id:
                group['adjustment']['outcome'] = 'acknowledged'
                self.save_group(account, cid, group)
            state=self.state(conn,cid)
            request_rejected = state.get('rejected', False) and (not state.get('orders') or any(
                r['status'] == 'Inactive' and r['order_id'] not in previous_rejections
                and '_retired_' not in r['role'] for r in state['orders']))
            result=dict(success=not request_rejected,status='rejected' if request_rejected else 'acknowledged',message='IB rejected an order; review Gateway' if request_rejected else 'Request sent; broker status shown on chart',state=state)
            # A prior rejected Add must not turn a broker-confirmed flat close
            # into a rejection. Keep the historical rejection visible in state.
            if (body.get('action') == 'close' and state.get('known')
                    and not state.get('position') and not state.get('active')
                    and state.get('close_progress', {}).get('status') == 'completed'):
                result.update(success=True, status='acknowledged', message='Paper close completed; selected order group is flat' if state.get('group_attribution') is not None else 'Paper close completed; broker position is flat')
            if state.get('broker_pending') and not request_rejected:
                result.update(success=False, status='unknown', awaiting_broker=True,
                    message='Request sent; awaiting broker confirmation. Do not resubmit.')
            if body.get('action') in ('cancel_trim','cancel_exit'):
                target=next((r for r in state['orders'] if r['order_id']==body.get('order_id')), {})
                if target.get('status') in ('Cancelled','ApiCancelled','Filled'):
                    result.update(success=True,status='filled' if target['status']=='Filled' else 'canceled',awaiting_broker=False,message='Exact exit cancellation resolved by broker')
            if body.get('action') == 'cancel_protection':
                result.update(success=True, status='canceled', message='Requested protection cancellation confirmed; position and remaining protection reflect broker state')
            if body.get('action') == 'cancel_add':
                parent = next((r for r in state['orders'] if r['order_id'] == body.get('order_id')), {})
                filled = bool(parent.get('filled') or parent.get('status') == 'Filled')
                result.update(success=True, status='filled' if filled else 'canceled',
                              message='Add filled before cancellation; position and protection retained' if filled else 'Add order canceled; existing position and protection retained')
                if filled and parent.get('status') in ('Cancelled','ApiCancelled') and parent['filled'] < parent['quantity']:
                    result.update(status='canceled',message='Unfilled Add quantity canceled; filled position retained')
            if state.get('mode') == 'overnight_entry':
                status = state['status']
                cancel_requested = (body.get('cancel') is True or body.get('action') == 'cancel_entry'
                    or (body.get('action') == 'manage_entry' and body.get('operation') == 'cancel'))
                result.update(success=status in ('working', 'filled', 'done') or (cancel_requested and status == 'canceled'), status=status,
                    message=(('Paper close order is ' if body.get('action') == 'close' else 'Paper limit order is ') + status +
                             ('. ' + '; '.join(state.get('broker_messages', [])) if status == 'rejected'
                              else '; verify broker status before any further action')))
            if isinstance(operation_result, dict):
                result.update(operation_result)
        except ValueError as error:
            # Validation before perform returns may reject an action. A later
            # read failure (including disconnect) cannot reject a sent order.
            result=(dict(success=False,status='unknown',message='Broker outcome uncertain. Check Gateway; do not resubmit.')
                    if action_returned else dict(success=False,status='rejected',message=str(error)))
        except Exception:
            result=dict(success=False,status='unknown',message='Broker outcome uncertain. Check Gateway; do not resubmit.')
        group = self.group(account, cid)
        if group and group.get('adjustment', {}).get('request_id') == request_id:
            group['adjustment']['outcome'] = result['status']
            self.save_group(account, cid, group)
        with self.database() as db:
            db.execute('UPDATE chart_paper_requests SET result=? WHERE id=?',(json.dumps(result),request_id))
        return result

    def save_group(self, account, cid, group):
        with self.database() as db:
            if self.group_id:
                db.execute('INSERT OR REPLACE INTO chart_paper_independent VALUES(?,?,?,?)',(account,cid,self.group_id,json.dumps(group)))
            else:
                old=db.execute('SELECT orders FROM chart_paper_groups WHERE account=? AND con_id=?',(account,cid)).fetchone()
                if old:
                    previous=json.loads(old[0])
                    if previous.get('ref') and previous['ref']!=group.get('ref'):
                        db.execute('INSERT OR IGNORE INTO chart_paper_group_history VALUES(?,?,?,?)',(account,cid,previous['ref'],old[0]))
                db.execute('INSERT OR REPLACE INTO chart_paper_groups VALUES(?,?,?)',(account,cid,json.dumps(group)))

    def add_lots(self, conn, account, cid, contract, group, qty, kind, entry, tp, sl, entry_kind="entry", unit_quantity=1):
        plan = group.get('pending_add_edit', {}).get('plan') if entry_kind == 'add' else None
        for _ in range(qty):
            index = len(group['lots'])
            values = {r:v for r,v in (('tp',tp),('sl',sl)) if v is not None}
            group['requested_protection'] = list(values)
            ids = {role:conn.ib.client.getReqId() for role in ('entry', *values)}
            for role, oid in ids.items(): group['ids'][role if index==0 else f'{role}_{index}'] = oid
            group.setdefault('entry_kinds', {})[str(ids['entry'])] = entry_kind
            if entry_kind == 'add':
                plan = plan or str(ids['entry'])
                group.setdefault('add_plans', {})[str(ids['entry'])] = plan
            if entry_kind == 'add' and group.get('simple_add') and not values:
                group['simple_add'].update(order_id=ids['entry'],kind=kind,price=entry,
                    quantity=unit_quantity,action='BUY' if group['side']==1 else 'SELL',tif=group.get('tif','DAY'))
            group['lots'].append(ids); self.save_group(account,cid,group)
            buy = 'BUY' if group['side']==1 else 'SELL'; sell = 'SELL' if group['side']==1 else 'BUY'
            parent = MarketOrder(buy,unit_quantity) if kind=='MKT' else (LimitOrder if kind=='LMT' else StopOrder)(buy,unit_quantity,entry)
            parent.orderId=ids['entry']; parent.transmit=not values
            orders=[parent]+[(LimitOrder if r=='tp' else StopOrder)(sell,unit_quantity,v,orderId=ids[r],parentId=ids['entry'],transmit=False) for r,v in values.items()]
            orders[-1].transmit=True
            for order in orders:
                order.account=account;order.tif=group.get('tif', 'DAY') if order is parent else 'GTC';order.orderRef=group['ref']
                order.outsideRth = contract.secType == 'FUT'
            if entry_kind == 'add' and group.get('pending_add_edit'):
                from api.services.chart_add_quantity import intent
                from types import SimpleNamespace
                operation = group['pending_add_edit']
                operation['new_ids'].extend(ids.values())
                operation['expected'].extend(intent(SimpleNamespace(order=order)) for order in orders)
                self.save_group(account,cid,group)
            for order in orders:
                conn.ib.placeOrder(contract,order)

    def exit_lots(self, conn, account, cid, group, lots, trades, price, action, request_id, limit_target=None):
        import copy
        if limit_target is None:
            state=stock_chart.states.get(cid) or stock_chart.active
            if not state or state['con_id']!=cid: raise ValueError('Wait for a current quote')
            # Use the chart's quote freshness rules, independently of its interval.
            contract = trades[lots[0]['tp']].contract
            packet=stock_chart.packet(state,5,'all' if contract.secType == 'FUT' else 'rth')
            if not packet: raise ValueError('Fresh exit quote unavailable')
            quote=packet.get('bid' if group['side']==1 else 'ask')
            # packet() only exposes current, non-delayed Bid/Ask. Its status instead
            # tracks Last trades, which can pause during a quiet ETH market.
            if not quote: raise ValueError('Wait for a live bid/ask')
            target=price(quote)
        else:
            target=price(limit_target)
        old=group.get('adjustment',{})
        for previous in group['lots']:
            if previous.get('closing'): previous.setdefault('exit_action',old.get('action','trim'))
        pairs=dict(zip(old.get('orders',[]),old.get('stops',[])))
        pairs.update({lot['tp']:lot['sl'] for lot in lots})
        group['adjustment'] = dict(action=action, request_id=request_id, orders=list(pairs), stops=list(pairs.values()),
            acknowledged=[oid for oid in old.get('acknowledged',[]) if oid not in {lot['tp'] for lot in lots}],
            latest_orders=[lot['tp'] for lot in lots],target_price=target,outcome='unknown')
        ordinary=next((trades[l['tp']].order.lmtPrice for l in group['lots'] if not l.get('closing') and l.get('tp') in trades and not trades[l['tp']].isDone()),0)
        if ordinary: group['ordinary_tp']=ordinary
        self.save_group(account, cid, group)
        for lot in lots:
            take=trades[lot['tp']];stop=trades[lot['sl']]
            if take.isDone() or stop.isDone(): raise ValueError('Exit changed before adjustment')
            lot.setdefault('original_tp',take.order.lmtPrice)
            lot['closing']=True;lot['exit_action']=action;lot['plan_id']=request_id;self.save_group(account,cid,group)
            order=copy.copy(take.order);order.lmtPrice=target;order.transmit=True
            self.modify_exit(conn,take,order,'lmtPrice')
            group['adjustment']['acknowledged'].append(lot['tp'])
            self.save_group(account, cid, group)

    def finish_trim_restore(self, account, cid, group, oid):
        for lot in group.get('lots',[]):
            if lot.get('tp')==oid:
                lot.pop('closing',None);lot.pop('original_tp',None);lot.pop('exit_action',None);lot.pop('plan_id',None)
        adjustment=group.get('adjustment',{})
        pairs=[(o,stop) for o,stop in zip(adjustment.get('orders',[]),adjustment.get('stops',[])) if o!=oid]
        if pairs:
            adjustment['orders']=[o for o,_ in pairs];adjustment['stops']=[stop for _,stop in pairs]
            adjustment['acknowledged']=[o for o in adjustment.get('acknowledged',[]) if o!=oid]
        else: group.pop('adjustment',None)
        self.save_group(account,cid,group)

    def modify_exit(self, conn, trade, order, field):
        # Keep the broker's parent/OCA fields verbatim. Clearing or rebuilding
        # them during a price amendment causes IB 10326/10327 rejections.
        start=len(trade.log)
        if trade.contract.exchange == 'OVERNIGHT': order.tif = 'DAY'
        # Capture immutable intent: ib_async mutates Trade/Order on local writes
        # and broker callbacks. Their current price alone is not an acknowledgement.
        requested=getattr(order,field)
        def identity_of(t):
            return (t.order.orderId, t.order.account, t.contract.conId, t.order.orderRef,
                    t.order.clientId, t.order.permId or t.orderStatus.permId)
        identity=identity_of(trade)
        # The SDK omits TIF from updates to existing Trade objects. A later
        # price/quantity edit must not undo a DAY/GTC change made in IB.
        from core.order_amendments import broker_tif
        fresh_tif = broker_tif(conn, trade)
        if fresh_tif is not None:
            order.tif = fresh_tif
        from core.order_amendments import chart_price_receipt
        import time

        def confirmed():
            errors=[e.errorCode for e in trade.log[start:] if e.errorCode and e.errorCode not in (399,2109)]
            if errors: raise ValueError(f'IB rejected the order amendment ({errors[-1]}); broker state will be refreshed')
            if trade.orderStatus.status=='Filled' and identity_of(trade)==identity: return True
            return receipt is not None and receipt()

        with chart_price_receipt(conn, trade, order, field) as receipt:
            conn.ib.placeOrder(trade.contract,order)
            deadline=time.monotonic()+3
            if receipt is not None:
                if confirmed(): return
                # Yield for at most one existing poll interval. IB's network event
                # wakes early; snapshot-only adapters need no extra wait.
                (getattr(conn.ib, 'waitOnUpdate', None) or conn.ib.sleep)(.05)
            while True:
                if confirmed(): return
                # A missing callback still uses the existing bounded broker snapshot.
                snapshot=conn._bounded_order_read(conn.ib.reqOpenOrders,timeout_seconds=max(.05,deadline-time.monotonic()))
                if confirmed(): return
                if receipt is None and any(identity_of(t)==identity and t.orderStatus.status in ('Submitted','PreSubmitted')
                                           and getattr(t.order,field)==requested for t in snapshot): return
                if time.monotonic()>=deadline: raise RuntimeError('Broker amendment not confirmed')
                conn.ib.sleep(.05)

    def submit_overnight_entry(self, conn, account, cid, contract, current, body, request_id):
        """Standalone Paper stock entry; venue controls the overnight session, never SMART fallback."""
        import copy
        if contract.secType != 'STK' or contract.currency != 'USD':
            raise ValueError('Overnight entry requires a USD stock')
        if isinstance(body.get('side'), bool) or body.get('side') not in (-1, 1) or body.get('entry_type') != 'LMT':
            raise ValueError('Standalone overnight entry supports BUY or SELL limit orders only')
        qty = body.get('quantity')
        if isinstance(qty, bool) or not isinstance(qty, (int, float)) or not math.isfinite(qty) or qty != int(qty) or not 1 <= qty <= 1000:
            raise ValueError('Quantity must be 1–1000 whole shares')
        if any(body.get(k) is not None for k in ('tp', 'sl')):
            raise ValueError('Standalone overnight entry must not contain TP/SL')
        try: amount = Decimal(str(body.get('entry')))
        except Exception: raise ValueError('Invalid entry price')
        if not amount.is_finite() or amount <= 0: raise ValueError('Invalid entry price')
        conn._bounded_order_read(conn.ib.reqOpenOrders, timeout_seconds=3)
        if not current['known'] or current['active'] or current['position']:
            raise ValueError('Resolve existing chart orders/position before a standalone entry')
        if not self.group_id and any(t.contract.conId == cid and t.order.account == account for t in conn.ib.openTrades()):
            raise ValueError('A working order already exists for this contract')
        tif = body.get('tif', 'OVERNIGHT')
        if tif not in ('DAY', 'GTC', 'OVERNIGHT'): raise ValueError('Unsupported stock TIF')
        routed = copy.copy(contract)
        routed.exchange = 'OVERNIGHT' if tif == 'OVERNIGHT' else 'SMART'
        self.validate_entry_route_price(conn, routed, cid, amount)
        oid = conn.ib.client.getReqId()
        ref = 'WheelPaper:' + request_id
        # Persist ownership before sending. Unknown outcomes remain blocked, never replayed.
        self.save_group(account, cid, dict(ids=dict(entry=oid), side=body['side'], ref=ref,
                                          mode='overnight_entry'))
        order = LimitOrder('BUY' if body['side'] == 1 else 'SELL', int(qty), float(amount), orderId=oid, account=account,
                           tif='DAY' if tif == 'OVERNIGHT' else tif, outsideRth=tif == 'OVERNIGHT', transmit=True, orderRef=ref)
        conn.ib.placeOrder(routed, order)

    def validate_overnight_price(self, conn, routed, cid, amount):
        details = conn._bounded_order_read(conn.ib.reqContractDetails, routed, timeout_seconds=3)
        matches = [d for d in details if d.contract.conId == cid and d.contract.secType == 'STK'
                   and d.contract.currency == 'USD']
        if len(matches) != 1: raise ValueError('Exact overnight contract details unavailable')
        detail = matches[0]
        venues = detail.validExchanges.split(',')
        if 'OVERNIGHT' not in venues: raise ValueError('IB does not advertise OVERNIGHT for this contract')
        ids = detail.marketRuleIds.split(',')
        try: rule_id = int(ids[venues.index('OVERNIGHT')])
        except (IndexError, ValueError): raise ValueError('Overnight price rule unavailable')
        rules = conn._bounded_order_read(conn.ib.reqMarketRule, rule_id, timeout_seconds=3)
        ticks = [r for r in rules if Decimal(str(r.lowEdge)) <= amount and r.increment > 0]
        if not ticks: raise ValueError('Overnight price increment unavailable')
        tick = Decimal(str(max(ticks, key=lambda r:r.lowEdge).increment))
        if amount % tick: raise ValueError('Price does not match overnight tick size')

    def validate_entry_route_price(self, conn, routed, cid, amount):
        if routed.exchange == 'OVERNIGHT':
            return self.validate_overnight_price(conn, routed, cid, amount)
        active = stock_chart.states.get(cid) or stock_chart.active
        rules = active.get('price_rules', []) if active and active['con_id'] == cid else []
        ticks = [r['increment'] for r in rules if Decimal(str(r['low'])) <= amount]
        if not ticks or amount % Decimal(str(ticks[-1])):
            raise ValueError('Wait for a valid contract price increment')

    def edit_entry(self, conn, account, cid, contract, current, group, body, request_id):
        """Edit only a wholly unfilled, exactly identified Paper order group."""
        import copy
        import time
        if 'partial_entry_cancel' in body and (not current.get('partial_entry_cancel')
                or current['partial_entry_cancel'] != body['partial_entry_cancel'] or body.get('cancel') is not True):
            raise ValueError('Remaining entry changed; refresh before canceling')
        if body.get('cancel') is True and current.get('position') and current.get('known'):
            if body.get('expected_ref') != group.get('ref') or body.get('expected_snapshot') != current.get('edit_snapshot'):
                raise ValueError('Order changed; refresh before canceling remaining quantity')
            owned = getattr(self, '_resolved_trades', {})
            rows = current.get('orders', [])
            if not rows or any(r['role'].split('_')[0] != 'entry' for r in rows):
                raise ValueError('Partial protected entry requires separate reconciliation')
            parents = [owned.get(r['order_id']) for r in rows if r['status'] in ('Submitted','PreSubmitted')]
            if not parents or any(t is None or t.order.account != account or t.contract.conId != cid or t.order.orderRef != group.get('ref') for t in parents):
                raise ValueError('Exact remaining entry unavailable')
            group['pending_edit'] = request_id
            self.save_group(account,cid,group)
            for trade in parents: conn.ib.cancelOrder(trade.order)
            deadline = time.monotonic()+4
            while any(not t.isDone() for t in parents) and time.monotonic()<deadline: conn.ib.sleep(.05)
            if any(t.orderStatus.status not in ('Filled','Cancelled','ApiCancelled') for t in parents):
                raise RuntimeError('Remaining entry cancellation needs reconciliation')
            group.pop('pending_edit',None);self.save_group(account,cid,group)
            return
        if not current.get('entry_editable') or body.get('expected_ref') != group.get('ref'):
            raise ValueError('Entry is no longer editable; refresh chart')
        if body.get('expected_snapshot') != current.get('edit_snapshot'):
            raise ValueError('Order changed; refresh chart before editing')
        trades = self._resolved_trades
        owned = [trades[oid] for oid in group['ids'].values()]
        if any(t.order.account != account or t.contract.conId != cid or
               t.order.orderRef != group['ref'] for t in owned):
            raise ValueError('Order ownership mismatch')
        parents = [trades[oid] for role, oid in group['ids'].items() if role.split('_')[0] == 'entry']
        quantity = body.get('quantity', sum(t.order.totalQuantity for t in parents))
        option_replacement = None
        if body.get('cancel') is not True:
            limit = 1000 if contract.secType == 'STK' else 10
            if isinstance(quantity, bool) or not isinstance(quantity, (int, float)) or not math.isfinite(quantity) or quantity != int(quantity) or not 1 <= quantity <= limit:
                raise ValueError('Invalid order quantity')
            extra=quantity-sum(t.order.totalQuantity for t in parents)
            if extra>0 and group['side']==-1:
                # Existing parents already reserve their shares. Reject excess
                # before canceling them; replacement rechecks full coverage later.
                require_call_coverage(conn,account,contract,extra)
            tif = body.get('tif', current['tif'])
            overnight = group.get('mode') == 'overnight_entry'
            if tif not in current.get('allowed_tifs', ['DAY', 'GTC']):
                raise ValueError('OVT requires a USD stock limit entry')
            to_overnight = tif == 'OVERNIGHT'
            if to_overnight and not overnight and body.get('confirm_remove_protection') is not True:
                raise ValueError('Confirm replacing the bracket with an OVT entry without TP/SL')
            try: amount = Decimal(str(body.get('price', current['entry'])))
            except Exception: raise ValueError('Invalid entry price')
            if not amount.is_finite() or amount <= 0: raise ValueError('Invalid entry price')
            if to_overnight:
                routed = copy.copy(contract); routed.exchange = 'OVERNIGHT'
                self.validate_overnight_price(conn, routed, cid, amount)
            else:
                if contract.secType == 'OPT':
                    routes = {t.contract.exchange for t in parents if t.contract.exchange}
                    if len(routes) > 1:
                        raise ValueError('Working option entries have different routes; review the order group')
                    if routes and contract.exchange not in routes:
                        contract = copy.copy(contract)
                        contract.exchange = next(iter(routes))
                    # Older iPhones can encode an unchanged limit one float away from
                    # the broker price. Reuse that price, still subject to the route grid.
                    requested_price = body.get('price')
                    working_price = current['entry']
                    if isinstance(requested_price, float) and math.nextafter(requested_price, working_price) == working_price:
                        amount = Decimal(str(working_price))
                    prices = [amount]
                    if extra != 0 or tif != current['tif']:
                        prices.extend(value for value in (current['tp'], current['sl']) if value)
                    rules = option_entry_price_rules(conn, contract, prices)
                    if not all(option_price_on_grid(value, rules) for value in prices):
                        raise ValueError('Price does not match the option route tick size')
                    # Keep the exact contract and rules across cancellation and replacement.
                    # Switching charts must not strand the already canceled entry.
                    option_replacement = (contract, rules)
                else:
                    active = stock_chart.states.get(cid) or stock_chart.active
                    rules = active.get('price_rules', []) if active and active['con_id'] == cid else []
                    ticks = [r['increment'] for r in rules if Decimal(str(r['low'])) <= amount]
                    if not ticks or amount % Decimal(str(ticks[-1])): raise ValueError('Invalid contract tick size')
                if not overnight and ((current['tp'] and group['side'] * (current['tp'] - float(amount)) <= 0) or (current['sl'] and group['side'] * (current['sl'] - float(amount)) >= 0)):
                    raise ValueError('Entry must stay between TP and SL; adjust protection first')
        # Contract validation pumps broker events. Recheck all fills before any write.
        fresh = self.state(conn, cid)
        if (not fresh.get('entry_editable') or fresh['edit_snapshot'] != current['edit_snapshot']
                or option_replacement and (fresh.get('order_ref') != group['ref'] or paper_account(conn, True) != account)):
            raise ValueError('Order changed while validating; refresh chart')
        if body.get('action') == 'amend_original_entry':
            from api.services.chart_original_entry import amend
            return amend(self, conn, account, cid, group, body, request_id,
                         dict(price=float(amount), quantity=quantity, tif=tif))
        group['pending_edit'] = request_id
        self.save_group(account, cid, group)
        try:
            structural = (body.get('cancel') is True or quantity != sum(t.order.totalQuantity for t in parents) or tif != current['tif']
                or (current['tif'] == 'OVERNIGHT' and float(amount) != current['entry']))
            if not structural:
                for trade in parents:
                    if trade.isDone() or trade.orderStatus.filled or trade.fills:
                        raise RuntimeError('Entry filled during amendment')
                    amended = copy.copy(trade.order)
                    field = 'auxPrice' if amended.orderType == 'STP' else 'lmtPrice'
                    setattr(amended, field, float(amount)); amended.transmit = True
                    self.modify_exit(conn, trade, amended, field)

            else:
                # Quantity/TIF changes replace the entire unfilled bracket. Cancel parents
                # first; never remove protection if a fill races with cancellation.
                for trade in parents: conn.ib.cancelOrder(trade.order)
                deadline = time.monotonic() + 4
                while any(not t.isDone() for t in parents) and time.monotonic() < deadline: conn.ib.sleep(.05)
                fresh = self.state(conn, cid)
                if any(t.orderStatus.status not in ('Cancelled', 'ApiCancelled') for t in parents) or fresh['position'] or any(r['filled'] for r in fresh['orders']):
                    raise RuntimeError('Cancellation/fill needs reconciliation; protection retained')
                for trade in owned:
                    if trade not in parents and not trade.isDone(): conn.ib.cancelOrder(trade.order)
                deadline = time.monotonic() + 4
                while any(not t.isDone() for t in owned) and time.monotonic() < deadline: conn.ib.sleep(.05)
                fresh = self.state(conn, cid)
                if any(t.orderStatus.status not in ('Cancelled', 'ApiCancelled') for t in owned) or fresh['position'] or any(r['filled'] for r in fresh['orders']):
                    raise RuntimeError('Original bracket not fully canceled; replacement blocked')
                if body.get('cancel') is True:
                    group.pop('pending_edit', None)
                    self.save_group(account, cid, group)
                    return
                if overnight or to_overnight:
                    replacement = dict(action='submit', mode='overnight_entry', side=group['side'],
                        entry_type='LMT', entry=float(amount), quantity=int(quantity), tif=tif)
                else:
                    replacement = dict(action='submit', side=group['side'], entry_type=current['entry_type'],
                        entry=float(amount), quantity=int(quantity), tp=current['tp'] or None, sl=current['sl'] or None, tif=tif)
                self.perform(conn, account, cid, replacement, request_id, option_replacement=option_replacement)
            latest = self.group(account, cid)
            latest.pop('pending_edit', None)
            self.save_group(account, cid, latest)
        except Exception as error:
            latest = self.group(account, cid)
            if isinstance(error, ValueError) and not structural and len(parents) == 1:
                from api.services.chart_original_entry import read_pending_price, confirms_working_parent
                confirmed, records = read_pending_price(conn, latest, request_id)
                if (latest.get('pending_edit') == request_id
                        and confirms_working_parent(conn, account, cid, latest, parents[0].order.orderId, body, confirmed, records)):
                    latest.pop('pending_edit', None); self.save_group(account,cid,latest)
                    raise ValueError(str(error)) from error
            latest['pending_edit'] = request_id
            self.save_group(account, cid, latest)
            # At least one broker write may have happened. Do not offer a blind retry.
            raise RuntimeError('Entry amendment needs broker reconciliation') from error

    @staticmethod
    def pending_add_lot(group, oid, trades):
        lot = next((lot for lot in (group.get('lots') or group.get('stock_brackets', []))
                    if lot['entry'] == oid), None)
        if lot:
            return lot
        # Independent call Adds have an exact persisted parent, but no bracket
        # lot. Recover only that parent; never infer ownership from the position.
        if (group.get('simple_add', {}).get('order_id') == oid
                and group.get('entry_kinds', {}).get(str(oid)) == 'add'
                and any(role.split('_')[0] == 'entry' and value == oid
                        for role, value in group.get('ids', {}).items())
                and not any(t.order.parentId == oid for t in trades.values())):
            return dict(entry=oid)
        return None

    def cancel_add(self, conn, account, cid, body):
        """Cancel one owned, unfilled unit parent; never cancel its protection directly."""
        conn._bounded_order_read(conn.ib.reqOpenOrders, timeout_seconds=3)
        current = self.state(conn, cid)
        group = self.group(account, cid) or {}
        if not current['known'] or body.get('expected_ref') != group.get('ref'):
            raise ValueError('Order identity/status changed; refresh before canceling the add')
        oid = body.get('order_id')
        if isinstance(oid, bool) or not isinstance(oid, int):
            raise ValueError('Exact add order ID required')
        trades = getattr(self, '_resolved_trades', {})
        lot = self.pending_add_lot(group, oid, trades)
        if not lot:
            raise ValueError('This is not an owned add order')
        parent = trades.get(oid)
        if (not parent or parent.contract.conId != cid or parent.order.account != account
                or parent.order.orderRef != group.get('ref')):
            raise ValueError('Exact add order unavailable')
        if group.get('entry_kinds',{}).get(str(oid))=='entry' and (parent.orderStatus.filled or parent.orderStatus.status=='Filled'):
            raise ValueError('Original entry is already filled; protection retained')
        unprotected_stock = parent.contract.secType in ('STK','OPT','FUT') and not any(r in lot for r in ('tp','sl'))
        if parent.contract.secType == 'STK' and parent.orderStatus.filled and parent.orderStatus.status != 'Filled' and not unprotected_stock:
            raise ValueError('Partially filled stock Add needs protection reconciliation before cancellation')
        if parent.orderStatus.status == 'Filled' or (parent.orderStatus.filled and not unprotected_stock):
            return  # Fill won the race; never remove filled-unit protection.
        if parent.orderStatus.status not in ('Cancelled', 'ApiCancelled', 'PendingCancel'):
            if parent.orderStatus.status not in ('Submitted', 'PreSubmitted'):
                raise ValueError('Add order is not currently cancelable')
            conn.ib.cancelOrder(parent.order)
        import time
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            if parent.orderStatus.status == 'Filled' or (parent.orderStatus.filled and not unprotected_stock):
                return
            children = [trades.get(lot[r]) for r in ('tp', 'sl') if r in lot]
            if parent.orderStatus.status in ('Cancelled', 'ApiCancelled') and all(
                    t and t.orderStatus.status in ('Cancelled', 'ApiCancelled') for t in children):
                return
            conn.ib.sleep(.05)
        raise RuntimeError('Add cancellation is awaiting broker confirmation')

    @staticmethod
    def protection_cancel_rows(state, group, role):
        planned={lot.get('tp') for lot in group.get('lots',[]) if lot.get('closing')}
        return [r for r in state['orders']
                if r['role'].split('_')[0] in ((role,) if role else ('tp','sl'))
                and not (role=='tp' and r['order_id'] in planned)]

    def cancel_protection(self, conn, account, cid, body):
        conn._bounded_order_read(conn.ib.reqOpenOrders, timeout_seconds=3)
        current = self.state(conn, cid)
        group = self.group(account, cid)
        if not group or body.get('expected_ref') != group.get('ref') or not current['known']:
            raise ValueError('Protection identity/status changed; refresh before canceling')
        role = body.get('role')
        if role not in (None, 'tp', 'sl'): raise ValueError('Invalid protection role')
        if body.get('confirm_remove_protection') is not True:
            raise ValueError('Confirm removal of both TP and SL; the position will be unprotected')
        terminal = ('Filled', 'Cancelled', 'ApiCancelled')
        if any(r['role'].split('_')[0] == 'entry' and r['status'] not in terminal for r in current['orders']):
            raise ValueError('Finish or cancel pending entries before removing protection')
        rows = self.protection_cancel_rows(current,group,role)
        if not rows: raise ValueError('No owned protection orders')
        trades = getattr(self, '_resolved_trades', {})
        targets = []
        for row in rows:
            if row['status'] in terminal: continue
            trade = trades.get(row['order_id'])
            if (not trade or trade.order.account != account or trade.contract.conId != cid
                    or trade.order.orderRef != group['ref']):
                raise ValueError('Exact protection order unavailable')
            targets.append(trade)
        for trade in targets:
            if not trade.isDone(): conn.ib.cancelOrder(trade.order)
        deadline = time.monotonic() + 4
        while any(not t.isDone() for t in targets) and time.monotonic() < deadline:
            conn.ib.sleep(.05)
        fresh = self.state(conn, cid)
        if not fresh['known'] or any(r['status'] not in terminal for r in self.protection_cancel_rows(fresh,group,role)):
            raise RuntimeError('Protection cancellation awaiting broker confirmation; do not resubmit')
        group=self.group(account,cid)
        group['requested_protection']=[r for r in group.get('requested_protection',['tp','sl']) if role and r!=role]
        self.save_group(account,cid,group)

    @staticmethod
    def require_no_call_reservation(conn, account, contract):
        positions = conn._bounded_order_read(conn.ib.reqPositions, timeout_seconds=3)
        orders = conn._bounded_order_read(conn.ib.reqAllOpenOrders, timeout_seconds=3)
        def related(c):
            return c.secType == 'OPT' and c.symbol == contract.symbol and c.right == 'C'
        if any(p.account == account and related(p.contract) and (not math.isfinite(float(p.position)) or p.position < 0) for p in positions):
            raise ValueError('Close covered CALLs before selling shares.')
        if any(t.order.account == account and (t.contract.secType == 'BAG' or
               related(t.contract) and t.order.action == 'SELL') and not t.isDone() for t in orders):
            raise ValueError('Close covered CALLs before selling shares.')

    def adopt_existing_position(self, conn, account, cid, current, body):
        """Claim an unchanged holding; fractional stock supports whole-share Add/Trim.

        Reads may deliver callbacks, so recheck both the fresh position and chart
        snapshot after all-client order reconciliation. This creates no IB order.
        """
        adjustment_only = (body.get('action') == 'add' and current.get('stock_add_only')
                           or body.get('action') == 'trim' and current.get('stock_trim_only'))
        if not (current.get('position_manageable') or adjustment_only) or not current.get('known'):
            raise ValueError('Existing position is not ready for management')
        if body.get('expected_ref') != current.get('order_ref') or body.get('expected_position') != current.get('position'):
            raise ValueError('Position changed; reopen position management')
        positions = conn._bounded_order_read(conn.ib.reqPositions, timeout_seconds=3)
        opened = conn._bounded_order_read(conn.ib.reqAllOpenOrders, timeout_seconds=3)
        actual = sum(float(p.position) for p in positions if p.account == account and p.contract.conId == cid)
        fresh = self.state(conn, cid)
        if (actual != current['position'] or fresh.get('edit_snapshot') != current.get('edit_snapshot')
                or fresh.get('order_ref') != current.get('order_ref') or not (fresh.get('position_manageable') or adjustment_only and fresh.get('stock_add_only' if body.get('action') == 'add' else 'stock_trim_only'))
                or self.group(account, cid) or self.group_choices(account, cid)):
            raise ValueError('Position changed during reconciliation')
        if any(t.order.account == account and t.contract.conId == cid and not t.isDone() for t in opened):
            raise ValueError('Other working orders require reconciliation before managing this position')
        group = dict(ids={}, side=current['side'], ref=current['order_ref'],
                     origin_position=actual, origin_entry=current['entry'], requested_protection=[])
        self.save_group(account, cid, group)
        return group

    def set_protection(self, conn, account, cid, contract, current, group, body, request_id, price):
        """Explicit replacement for a settled, fully owned position. Never replay writes.

        Existing exits are canceled and reconciled before fresh standalone GTC
        exits are sent. The user confirms this cancellation gap in the editor.
        """
        terminal = ('Filled','Cancelled','ApiCancelled')
        if not group and current.get('position_only'):
            # User explicitly requests exits for the current broker holding. Check
            # every API client's open orders before claiming this position.
            others=conn._bounded_order_read(conn.ib.reqAllOpenOrders,timeout_seconds=3)
            if any(t.order.account==account and t.contract.conId==cid for t in others):
                raise ValueError('Existing working orders must be reconciled before adding TP/SL')
            fresh=self.state(conn,cid)
            if fresh.get('order_ref')!=current.get('order_ref') or fresh.get('edit_snapshot')!=current.get('edit_snapshot'):
                raise ValueError('Position changed; reopen TP/SL')
            if self.group(account,cid): raise ValueError('Protection group changed; refresh')
            group=dict(ids={},side=current['side'],ref=current['order_ref'],origin_position=current['position'],origin_entry=current['entry'],requested_protection=[])
        if not group or body.get('expected_ref') != group.get('ref') or not current.get('protection_manageable'):
            raise ValueError('Wait for settled entries and a known owned position')
        if body.get('expected_snapshot') != current['edit_snapshot']:
            raise ValueError('Orders changed; reopen protection settings')
        if body.get('confirm_replace_protection') is not True:
            raise ValueError('Confirm replacing existing exits; protection may be interrupted')
        values = {r:price(body[r]) for r in ('tp','sl') if body.get(r) is not None}
        if 'tp' in values and group['side']*(values['tp']-current['entry']) <= 0:
            raise ValueError('TP must be on the profitable side of entry')
        if len(values)==2 and group['side']*(values['tp']-values['sl']) <= 0:
            raise ValueError('TP and SL cannot cross')
        owned = group.get('origin_position',0)+sum((1 if r['role'].split('_')[0]=='entry' else -1)*r['filled'] for r in current['orders'])*group['side']
        if abs(owned-current['position']) > .000001 or owned*group['side'] <= 0:
            raise ValueError('Position differs from owned fills; reconcile before protecting')
        trades = self._resolved_trades
        if any(self.other_group_order(conn,account,cid,t,group) for t in conn.ib.openTrades() if t.order.account==account and t.contract.conId==cid):
            raise ValueError('Other working orders exist; reconcile before protecting')
        if any(t.order.account!=account or t.contract.conId!=cid or t.order.orderRef!=group['ref'] for oid,t in trades.items() if oid in group['ids'].values()):
            raise ValueError('Protection ownership mismatch')
        fresh=self.state(conn,cid)
        if fresh['edit_snapshot']!=current['edit_snapshot'] or fresh['position']!=current['position']:
            raise ValueError('Position changed while validating')
        group['pending_protection'] = request_id
        self.save_group(account,cid,group)
        try:
            targets=[trades[r['order_id']] for r in current['orders'] if r['role'].split('_')[0] in ('tp','sl') and r['status'] not in terminal]
            for t in targets:
                if not t.isDone(): conn.ib.cancelOrder(t.order)
            deadline=time.monotonic()+4
            while any(not t.isDone() for t in targets) and time.monotonic()<deadline: conn.ib.sleep(.05)
            fresh=self.state(conn,cid)
            if not fresh['known'] or any(not t.isDone() for t in targets): raise RuntimeError('Cancellation unconfirmed')
            # A fill during cancellation invalidates the requested quantity. Do not replace.
            if fresh['position']!=current['position'] or any(r['filled']!=old['filled'] for r,old in zip(fresh['orders'],current['orders'])):
                raise RuntimeError('Fill raced protection replacement; reconcile before another action')
            positions=conn._bounded_order_read(conn.ib.reqPositions,timeout_seconds=3)
            actual=self.group_size(conn,account,cid,positions)
            if actual!=fresh['position']: raise RuntimeError('Position reconciliation incomplete')
            verified=self.state(conn,cid)
            if verified['edit_snapshot']!=fresh['edit_snapshot'] or verified['position']!=actual:
                raise RuntimeError('Orders changed during position reconciliation')
            if any(self.other_group_order(conn,account,cid,t,group) for t in conn.ib.openTrades() if t.order.account==account and t.contract.conId==cid):
                raise RuntimeError('Other working orders appeared during reconciliation')
            if body.get('be_create') and contract.secType == 'STK':
                self.require_no_call_reservation(conn, account, contract)
                checked = self.state(conn, cid)
                if checked['edit_snapshot'] != verified['edit_snapshot'] or checked['position'] != actual:
                    raise RuntimeError('Position changed while validating')
            # Archive old IDs to retain fills and reconnect history; new roles own the new exits.
            for role in list(group['ids']):
                if role.split('_')[0] in ('tp','sl') and '_retired_' not in role:
                    archived=role+'_retired_'+str(group['ids'][role])
                    group['ids'][archived]=group['ids'].pop(role)
                    if role in group.get('perms',{}): group['perms'][archived]=group['perms'].pop(role)
                    if role in group.get('terminal',{}):
                        group['terminal'][archived]=dict(group['terminal'].pop(role),role=archived)
            group.pop('lots',None); group.pop('adjustment',None); group.pop('mode',None)
            group['requested_protection']=list(values)
            ids={r:conn.ib.client.getReqId() for r in values}
            group['ids'].update(ids)
            if group.get('pending_trim_edit'):group['pending_trim_edit'].setdefault('replacement_ids',[]).extend(ids.values())
            group['protection_request']=dict(id=request_id,ids=ids)
            self.save_group(account,cid,group)
            # Standalone OCA exits have no bracket parent: transmit each member.
            # Both writes are issued on the owner thread without yielding; OCA type 2
            # retains broker-side overfill protection. Never replay an unknown member.
            for role,value in values.items():
                order=(LimitOrder if role=='tp' else StopOrder)('SELL' if actual>0 else 'BUY',abs(actual),value,
                    orderId=ids[role],account=account,tif='GTC',orderRef=group['ref'],transmit=True,
                    ocaGroup=('WheelExit:'+request_id) if len(values)==2 else '',ocaType=2 if len(values)==2 else 0)
                order.outsideRth=contract.secType=='FUT'
                conn.ib.placeOrder(contract,order)
            deadline=time.monotonic()+3
            while ids:
                snapshot=conn._bounded_order_read(conn.ib.reqOpenOrders,timeout_seconds=max(.05,deadline-time.monotonic()))
                confirmed={t.order.orderId for t in snapshot if t.order.account==account and t.contract.conId==cid and t.order.orderRef==group['ref'] and t.orderStatus.status in ('Submitted','PreSubmitted')}
                fresh=self.state(conn,cid)
                done={r['order_id'] for r in fresh['orders'] if r['status'] in terminal}
                if set(ids.values()) <= confirmed | done: break
                if time.monotonic()>=deadline: raise RuntimeError('New exits not yet confirmed')
                conn.ib.sleep(.05)
            group.pop('pending_protection',None); self.save_group(account,cid,group)
        except Exception as error:
            raise RuntimeError('Protection replacement needs broker reconciliation; do not resubmit') from error

    def trim_standalone_stop(self, conn, account, cid, contract, current, group, body, request_id, price):
        if body.get('expected_ref') != group['ref'] or body.get('expected_position') != current['position']:
            raise ValueError('Position changed; reopen Trim')
        qty = body.get('quantity')
        size = abs(current['position'])
        if isinstance(qty,bool) or not isinstance(qty,(int,float)) or not math.isfinite(qty) or qty != int(qty) or not 1 <= qty < size:
            raise ValueError('Trim must leave a whole position')
        target = price(body['exit_price']) if 'exit_price' in body else None
        if target is not None and (body.get('exit_type') != 'LMT' or group['side']*(target-current['sl']) <= 0):
            raise ValueError('Trim limit cannot cross the stop')
        # Only repartition unallocated stops; existing Trim/OCA slices remain intact.
        active=[r for r in current['orders'] if r['status'] not in ('Filled','Cancelled','ApiCancelled')]
        free=[r for r in active if r['role'].split('_')[0]=='sl' and r['order_id'] in self._resolved_trades and not self._resolved_trades[r['order_id']].order.ocaGroup]
        free_size=sum(r['quantity']-r['filled'] for r in free)
        if qty>free_size or not free or any(r['status'] not in ('Submitted','PreSubmitted') for r in free):raise ValueError('Trim exceeds unallocated stop quantity')
        stop_price=free[0]['price']
        if any(r['price']!=stop_price for r in free):raise ValueError('Unallocated stop prices differ')
        targets=[self._resolved_trades[r['order_id']] for r in free]
        group['pending_stop_trim']=dict(id=request_id,ids=[],old_ids=[r['order_id'] for r in free]);self.save_group(account,cid,group)
        for t in targets:conn.ib.cancelOrder(t.order)
        deadline=time.monotonic()+3
        while any(not t.isDone() for t in targets):
            if time.monotonic()>=deadline:raise RuntimeError('Stop cancellation unconfirmed')
            conn.ib.sleep(.05)
        fresh=self.state(conn,cid)
        positions=conn._bounded_order_read(conn.ib.reqPositions,timeout_seconds=3)
        actual=self.group_size(conn,account,cid,positions)
        checked=self.state(conn,cid);by_id={r['order_id']:r for r in checked['orders']}
        if actual!=current['position'] or checked['position']!=actual or any(by_id[r['order_id']]['filled']!=r['filled'] for r in current['orders']):
            raise RuntimeError('Fill raced stop repartition; reconcile')
        if any(t.order.account==account and t.contract.conId==cid and self.other_group_order(conn,account,cid,t,group) for t in conn.ib.openTrades()):raise RuntimeError('Other orders appeared')
        group=self.group(account,cid)
        for r in free:
            role=r['role'];group['ids'][role+'_retired_'+str(r['order_id'])]=group['ids'].pop(role)
            if role in group.get('perms',{}):group['perms'][role+'_retired_'+str(r['order_id'])]=group['perms'].pop(role)
            if role in group.get('terminal',{}):group['terminal'][role+'_retired_'+str(r['order_id'])]=dict(group['terminal'].pop(role),role=role+'_retired_'+str(r['order_id']))
        action='SELL' if actual>0 else 'BUY'
        keep_id,stop_id,trim_id=[conn.ib.client.getReqId() for _ in range(3)]
        oca='WheelTrim:'+request_id
        keep=StopOrder(action,free_size-qty,stop_price,orderId=keep_id,transmit=True)
        stop=StopOrder(action,qty,stop_price,orderId=stop_id,ocaGroup=oca,ocaType=2,transmit=True)
        trim=(LimitOrder(action,qty,target) if target is not None else MarketOrder(action,qty))
        trim.orderId=trim_id;trim.ocaGroup=oca;trim.ocaType=2;trim.transmit=True
        group['ids'].update({'sl_trim_'+str(stop_id):stop_id,'trim_'+str(trim_id):trim_id})
        if free_size>qty:group['ids']['sl']=keep_id
        sent_ids=([keep_id] if free_size>qty else [])+[stop_id,trim_id]
        group['requested_protection']=['sl'];group['split_stop_trim']=True;group['simple_adjustments']=True
        group['pending_stop_trim']=dict(id=request_id,ids=sent_ids)
        if group.get('pending_trim_edit'):group['pending_trim_edit'].setdefault('replacement_ids',[]).extend(sent_ids)
        self.save_group(account,cid,group)
        # Equal-sized OCA members let IB reduce the stop on partial Trim fills;
        # the retained stop is outside that group and cannot be canceled by Trim.
        for order in ((keep,stop,trim) if free_size>qty else (stop,trim)):
            order.account=account;order.orderRef=group['ref'];order.tif='GTC'
            conn.ib.placeOrder(contract,order)
        snapshot=conn._bounded_order_read(conn.ib.reqOpenOrders,timeout_seconds=3)
        confirmed={t.order.orderId for t in snapshot if t.order.account==account and t.contract.conId==cid
            and t.order.orderRef==group['ref'] and t.orderStatus.status in ('Submitted','PreSubmitted','Filled','Cancelled','ApiCancelled')}
        terminal={r['order_id'] for r in self.state(conn,cid)['orders'] if r['status'] in ('Filled','Cancelled','ApiCancelled')}
        if not set(sent_ids) <= confirmed | terminal:
            raise RuntimeError('Protected Trim awaiting broker confirmation; do not resubmit')
        group=self.group(account,cid);group.pop('pending_stop_trim',None);self.save_group(account,cid,group)

    @staticmethod
    def legacy_close_amend(group, body):
        # Installed clients used the TP route for every pending exit handle.
        # Only the exact recorded Close can be reclassified; ordinary TP stays TP.
        return bool(group and body.get('action')=='amend' and body.get('role')=='tp'
            and not body.get('restore_trim') and isinstance(body.get('order_id'),int)
            and body['order_id']==group.get('ids',{}).get('close')
            and body.get('expected_ref')==group.get('ref'))

    def amend_close_limit(self, conn, account, cid, current, group, body, price):
        oid=body.get('order_id')
        if (not group or not current['known'] or current.get('sync_error')
                or body.get('expected_ref')!=group.get('ref') or oid!=group['ids'].get('close')):
            raise ValueError('Exact working Close unavailable; refresh')
        row=next((r for r in current['orders'] if r['order_id']==oid and r['role']=='close'),None)
        trade=self._resolved_trades.get(oid)
        if (not row or row['status'] not in ('Submitted','PreSubmitted') or not trade
                or trade.order.orderId!=oid or trade.order.account!=account
                or trade.contract.conId!=cid or trade.order.orderRef!=group['ref']
                or trade.order.orderType!='LMT'):
            raise ValueError('Exact working Close limit unavailable; refresh')
        expected_position=body.get('expected_position')
        if self.legacy_close_amend(group,body) and 'expected_position' not in body:
            # The old payload contains remaining exit quantity, but no position.
            # Accept it only when the exact Close still covers the whole position.
            remaining=row['quantity']-row['filled']
            if remaining<=0 or current['position']!=group['side']*remaining:
                raise ValueError('Close no longer covers the position; refresh before moving')
            expected_position=group['side']*remaining
        if (body.get('expected_price')!=row['price']
                or body.get('expected_quantity')!=row['quantity']-row['filled']
                or expected_position!=current['position']):
            raise ValueError('Close changed; refresh before moving')
        target=price(body.get('price'))
        positions=conn._bounded_order_read(conn.ib.reqPositions,timeout_seconds=3)
        actual=self.group_size(conn,account,cid,positions)
        fresh=self.state(conn,cid)
        if (not fresh['known'] or fresh.get('sync_error') or fresh['position']!=actual
                or actual!=current['position'] or fresh['edit_snapshot']!=current['edit_snapshot']
                or self._resolved_trades.get(oid) is not trade
                or not actual or row['quantity']-row['filled']>abs(actual)
                or trade.order.action!=('SELL' if actual>0 else 'BUY')):
            raise ValueError('Position or Close changed; refresh before moving')
        import copy
        order=copy.copy(trade.order);order.lmtPrice=target;order.transmit=True
        self.modify_exit(conn,trade,order,'lmtPrice')
        group=self.group(account,cid)
        if group.get('close_request',{}).get('order_id')==oid:
            # Preserve the original request price for uncertain-submit recovery.
            group['close_request']['confirmed_price']=target
            self.save_group(account,cid,group)

    @staticmethod
    def check_full_trim_orders(conn, account, cid, editing=None):
        from core.order_amendments import broker_order_key
        def terms(trade):
            order = trade.order
            return (broker_order_key(order.orderId, trade.contract, order), order.totalQuantity,
                    trade.orderStatus.filled, order.lmtPrice, order.parentId, order.ocaGroup)

        expected = terms(editing) if editing is not None else None
        opened = conn._bounded_order_read(conn.ib.reqAllOpenOrders, timeout_seconds=3)
        if not isinstance(opened, (list, tuple)):
            raise ValueError('Waiting for open orders before full-size Trim')
        working = [t for t in opened if t.order.account == account and t.contract.conId == cid and not t.isDone()]
        if editing is None:
            if working:
                raise ValueError('Other working orders exist; reopen the limit Trim')
        elif (len(working) != 1 or terms(working[0]) != expected
                or working[0].orderStatus.status not in ('Submitted', 'PreSubmitted')):
            raise ValueError('Working Trim changed; reopen the quantity editor')

    def edit_standalone_trim(self, conn, account, cid, contract, current, group, body, request_id, price):
        expected=body.get('expected_orders',[])
        oid=body.get('order_id') or (expected[0].get('order_id') if len(expected)==1 else None)
        row=next((r for r in current.get('pending_exits',[]) if r['order_id']==oid and r.get('standalone')),None)
        if not row or body.get('expected_ref')!=group['ref'] or row['status'] not in ('Submitted','PreSubmitted'):
            raise ValueError('Exact working Trim unavailable; refresh')
        check=expected[0] if expected else dict(price=body.get('expected_price'),quantity=body.get('expected_quantity'))
        if check.get('price')!=row['price'] or check.get('quantity')!=row['quantity']:
            raise ValueError('Trim changed; reopen editor')
        trade=self._resolved_trades.get(oid)
        if not trade or trade.order.account!=account or trade.order.orderRef!=group['ref'] or trade.contract.conId!=cid:
            raise ValueError('Trim ownership mismatch')
        if body['action']=='amend':
            import copy
            target=price(body.get('price'))
            if current.get('sl') and group['side']*(target-current['sl'])<=0: raise ValueError('Trim limit cannot cross the stop')
            order=copy.copy(trade.order);order.lmtPrice=target;order.transmit=True
            return self.modify_exit(conn,trade,order,'lmtPrice')
        qty=body.get('quantity');size=abs(current['position'])
        full_size = qty == size
        if (body.get('expected_position') != current['position'] or isinstance(qty, bool)
                or not isinstance(qty, int) or not 0 <= qty <= size
                or (full_size and (not current.get('full_limit_trim_allowed') or trade.order.ocaGroup or trade.order.parentId))):
            raise ValueError('Invalid remaining Trim quantity or changed position')
        if qty==row['quantity']:return
        if contract.secType == 'STK' and current.get('stock_trim_editable'):
            from api.services.stock_scaling import adjust
            return adjust(self,conn,account,cid,contract,current,group,
                dict(body,exit_type='LMT',exit_price=row['price']),request_id,price)
        if qty==0:
            return self.perform(conn,account,cid,dict(action='cancel_trim',order_id=oid,expected_ref=group['ref']),request_id)
        if not trade.order.ocaGroup and not trade.order.parentId:
            import copy
            reserved=sum(r['quantity'] for r in current.get('pending_exits',[]) if r['order_id']!=oid)
            if qty+reserved>size:raise ValueError('Trim exceeds unallocated position')
            if full_size:
                self.check_full_trim_orders(conn, account, cid, editing=trade)
            positions=conn._bounded_order_read(conn.ib.reqPositions,timeout_seconds=3)
            actual=self.group_size(conn,account,cid,positions)
            fresh=self.state(conn,cid)
            if (actual != current['position'] or fresh['edit_snapshot'] != current['edit_snapshot']
                    or (full_size and (not fresh.get('full_limit_trim_allowed') or fresh.get('order_ref') != group['ref']))):
                raise ValueError('Orders changed; reopen Trim quantity editor')
            order=copy.copy(trade.order);order.totalQuantity=qty+float(trade.orderStatus.filled)
            return self.modify_exit(conn,trade,order,'totalQuantity')
        active=[r for r in current['orders'] if r['status'] not in ('Filled','Cancelled','ApiCancelled')]
        if any(r['role'].split('_')[0] not in ('trim','sl') for r in active) or any(r['status'] not in ('Submitted','PreSubmitted') for r in active):
            raise ValueError('Wait for other orders to reconcile')
        if any(t.order.account==account and t.contract.conId==cid and self.other_group_order(conn,account,cid,t,group) for t in conn.ib.openTrades()):
            raise ValueError('Other working orders need reconciliation')
        plans=[(r['quantity']-r['filled'],r['price']) for r in active if r['role'].split('_')[0]=='trim' and r['order_id']!=oid]
        if qty+sum(q for q,_ in plans)>size:raise ValueError('Trim exceeds unallocated position')
        if qty:plans.append((qty,row['price']))
        stop_prices={r['price'] for r in active if r['role'].split('_')[0]=='sl'}
        if len(stop_prices)>1:raise ValueError('Stop prices differ; reconcile protection first')
        stop_price=next(iter(stop_prices),None)
        if stop_price and sum(r['quantity']-r['filled'] for r in active if r['role'].split('_')[0]=='sl')!=size:
            raise ValueError('Stop coverage needs reconciliation')
        if contract.secType=='STK' and current['position']>0 and stop_price:self.require_no_call_reservation(conn,account,contract)
        group['pending_trim_edit']=dict(id=request_id,ids=[r['order_id'] for r in active])
        self.save_group(account,cid,group)
        for r in active:
            t=self._resolved_trades.get(r['order_id'])
            if not t or t.isDone():raise RuntimeError('Order changed before cancellation')
            conn.ib.cancelOrder(t.order)
        deadline=time.monotonic()+3
        while any(not self._resolved_trades[r['order_id']].isDone() for r in active):
            if time.monotonic()>=deadline:raise RuntimeError('Exit cancellation unconfirmed; do not replay')
            conn.ib.sleep(.05)
        fresh=self.state(conn,cid)
        positions=conn._bounded_order_read(conn.ib.reqPositions,timeout_seconds=3)
        actual=self.group_size(conn,account,cid,positions)
        by_id={r['order_id']:r for r in fresh['orders']}
        if actual!=current['position'] or fresh['position']!=actual or any(by_id[r['order_id']]['filled']!=r['filled'] for r in active):
            raise RuntimeError('Fill raced Trim edit; reconcile before replacement')
        group=self.group(account,cid)
        if stop_price:
            self.set_protection(conn,account,cid,contract,fresh,group,dict(expected_ref=group['ref'],expected_snapshot=fresh['edit_snapshot'],confirm_replace_protection=True,sl=stop_price),request_id,price)
        group=self.group(account,cid)
        for qty,limit in plans:
            fresh=self.state(conn,cid)
            group=self.group(account,cid)
            replacement=dict(action='trim',quantity=qty,exit_type='LMT',exit_price=limit,expected_ref=group['ref'],expected_position=actual)
            if stop_price:
                self.trim_standalone_stop(conn,account,cid,contract,fresh,group,replacement,request_id,price)
            else:
                if contract.secType=='STK' and actual>0 and qty>unreserved_stock_shares(conn,account,contract):raise RuntimeError('Stock coverage changed during Trim edit')
                new_id=conn.ib.client.getReqId()
                group['ids']['trim_'+str(new_id)]=new_id
                group['pending_trim_edit']['replacement_ids']=[new_id];self.save_group(account,cid,group)
                conn.ib.placeOrder(contract,LimitOrder('SELL' if actual>0 else 'BUY',qty,limit,orderId=new_id,account=account,orderRef=group['ref'],tif='DAY'))
        group=self.group(account,cid);group.pop('pending_trim_edit',None);self.save_group(account,cid,group)

    def resize_trim(self, conn, account, cid, current, group, body, request_id, price):
        import copy
        if not group or not current['known'] or not current.get('scalable') or body.get('expected_ref')!=group['ref']:
            raise ValueError('Trim ownership/protection changed; refresh')
        if body.get('expected_position')!=current['position']:
            raise ValueError('Position changed; reopen quantity editor')
        expected=body.get('expected_orders')
        if not isinstance(expected,list) or not expected: raise ValueError('Exact trim orders required')
        ids=[r.get('order_id') for r in expected if isinstance(r,dict)]
        if len(ids)!=len(expected) or len(set(ids))!=len(ids): raise ValueError('Invalid trim selection')
        rows={r['order_id']:r for r in current.get('pending_exits',[])}
        if any(oid not in rows or rows[oid]['action']!='trim' or rows[oid]['status'] not in ('Submitted','PreSubmitted')
               or item.get('price')!=rows[oid]['price'] or item.get('quantity')!=rows[oid]['quantity']
               for oid,item in zip(ids,expected)): raise ValueError('Trim plan changed; reopen editor')
        if any(rows[oid]['quantity']!=1 for oid in ids): raise ValueError('Wait for partial fills to reconcile before changing quantity')
        plans={rows[oid]['plan_id'] for oid in ids}
        if len(plans)!=1 or {r['order_id'] for r in rows.values() if r['plan_id'] in plans and r['price']==rows[ids[0]]['price']}!=set(ids):
            raise ValueError('Select the complete trim plan')
        qty=body.get('quantity')
        if isinstance(qty,bool) or not isinstance(qty,int) or not 0<=qty<=len(ids)+current.get('trim_available',0):
            raise ValueError('Quantity exceeds unreserved filled position')
        if len({rows[oid]['price'] for oid in ids})!=1: raise ValueError('Plan prices differ; manage the individual orders')
        target=price(rows[ids[0]]['price'])
        if any(r['status'] in ('PendingSubmit','PendingCancel','Unknown') for r in current['orders']):
            raise ValueError('Wait for stable broker order status')
        if group.get('adjustment',{}).get('outcome') in ('unknown','rejected'):
            raise ValueError('Previous exit needs reconciliation')
        trades=getattr(self,'_resolved_trades',{})
        owned=sum(group['side']*(1 if r['role'].split('_')[0]=='entry' else -1)*r['filled'] for r in current['orders'])
        if abs(owned-current['position'])>.000001: raise ValueError('Position differs from owned fills')
        free=[]
        for lot in group['lots']:
            parent,take,stop=(trades.get(lot.get(r)) for r in ('entry','tp','sl'))
            if parent and take and stop and parent.orderStatus.status=='Filled' and not lot.get('closing') and all(t.orderStatus.status in ('Submitted','PreSubmitted') for t in (take,stop)):
                free.append(lot)
        if qty>len(ids)+len(free): raise ValueError('Filled quantity changed')
        changes=[]
        for oid in ids[qty:]:
            changes.append(dict(order_id=oid,price=price(rows[oid]['restore_price']),restore=True))
        additions=free[:max(0,qty-len(ids))]
        for lot in additions: changes.append(dict(order_id=lot['tp'],price=target,restore=False,original_price=trades[lot['tp']].order.lmtPrice))
        if not changes:return
        for change in changes:
            t=trades.get(change['order_id'])
            if not t or t.order.account!=account or t.contract.conId!=cid or t.order.orderRef!=group['ref']:
                raise ValueError('Exact owned exit unavailable')
            lot=next(l for l in group['lots'] if l.get('tp')==change['order_id'])
            stop=trades.get(lot['sl'])
            if not stop or stop.orderStatus.status not in ('Submitted','PreSubmitted') or group['side']*(change['price']-stop.order.auxPrice)<=0:
                raise ValueError('Trim target cannot cross its protective stop')
        group['pending_resize']=dict(id=request_id,changes=changes,plan_id=next(iter(plans)))
        self.save_group(account,cid,group)
        try:
            for change in changes:
                t=trades[change['order_id']]
                lot=next(l for l in group['lots'] if l.get('tp')==change['order_id'])
                stop=trades.get(lot['sl'])
                if t.orderStatus.status not in ('Submitted','PreSubmitted') or t.orderStatus.filled or not stop or stop.orderStatus.status not in ('Submitted','PreSubmitted') or stop.orderStatus.filled:
                    raise RuntimeError('Exit filled during quantity change')
                order=copy.copy(t.order);order.lmtPrice=change['price'];order.transmit=True
                self.modify_exit(conn,t,order,'lmtPrice')
                self.finish_resize_change(account,cid,change,next(iter(plans)))
            fresh=self.group(account,cid);fresh.pop('pending_resize',None);self.save_group(account,cid,fresh)
        except Exception as error:
            raise RuntimeError('Quantity change needs reconciliation; do not replay') from error

    def finish_resize_change(self, account, cid, change, plan_id):
        group=self.group(account,cid);oid=change['order_id']
        if change['restore']:
            self.finish_trim_restore(account,cid,group,oid)
        else:
            lot=next(l for l in group['lots'] if l.get('tp')==oid)
            lot.setdefault('original_tp',change.get('original_price') or group.get('ordinary_tp'))
            lot.update(closing=True,exit_action='trim',plan_id=plan_id)
            adjustment=group['adjustment']
            if oid not in adjustment['orders']:
                adjustment['orders'].append(oid);adjustment['stops'].append(lot['sl'])
            if oid not in adjustment['acknowledged']:adjustment['acknowledged'].append(oid)
            self.save_group(account,cid,group)

    def cancel_trims_after_stop(self, conn):
        """Explicit Paper policy: stop-filled flat groups cancel only their Trim orders."""
        account=paper_account(conn,True)
        if not account.startswith('DU'):return
        with self.database() as db:
            groups=db.execute('SELECT con_id,orders FROM chart_paper_groups WHERE account=?',(account,)).fetchall()
        for cid,encoded in groups:
            group=json.loads(encoded)
            if not group.get('manual_stop_quantity'):continue
            cached={t.order.orderId:t for t in conn.ib.trades() if t.order.account==account and t.contract.conId==cid and t.order.orderRef==group.get('ref')}
            stop_id=group['ids'].get('sl')
            recorded=group.get('terminal',{}).get('sl',{})
            if not (stop_id in cached and cached[stop_id].orderStatus.status=='Filled' or recorded.get('order_id')==stop_id and recorded.get('status')=='Filled'):continue
            positions=conn._bounded_order_read(conn.ib.reqPositions,timeout_seconds=3)
            if any(p.account==account and p.contract.conId==cid and p.position for p in positions):continue
            opened=conn._bounded_order_read(conn.ib.reqAllOpenOrders,timeout_seconds=3)
            sent=group.setdefault('stop_cleanup_sent',[])
            for role,oid in group['ids'].items():
                if not role.startswith('trim_') or oid in sent:continue
                trade=next((t for t in opened if t.order.orderId==oid and t.order.account==account and t.contract.conId==cid and t.order.orderRef==group['ref'] and t.order.clientId==conn.ib.client.clientId and t.orderStatus.status in ('Submitted','PreSubmitted')),None)
                if not trade:continue
                sent.append(oid);self.save_group(account,cid,group)
                conn.ib.cancelOrder(trade.order)

    def perform(self, conn, account, cid, body, request_id, *, option_replacement=None):
        from api.services.chart_position_recovery import guard
        guard(self, conn, account, cid)
        from api.services.chart_flat_recovery import latest, reconcile, active_old_order
        if body.get('action') == 'reconcile_flat_history':
            return reconcile(self, conn, account, cid, body, request_id)
        checkpoint = latest(self, account, cid)
        if checkpoint:
            if (self.group(account, cid) or {}).get('ref') in checkpoint['references']:
                raise ValueError('Historical group is read-only; choose a new independent order group')
            opened = conn._bounded_order_read(conn.ib.reqAllOpenOrders, timeout_seconds=3)
            if not isinstance(opened, (list, tuple)) or active_old_order(checkpoint, opened, account, cid):
                raise ValueError('Historical orders need reconciliation before any new operation')
            positions = conn._bounded_order_read(conn.ib.reqPositions, timeout_seconds=3)
            if not isinstance(positions, (list, tuple)):
                raise ValueError('Complete broker positions are required after flat recovery')
        pending_add = (self.group(account, cid) or {}).get('pending_add_edit')
        if (self.group(account, cid) or {}).get('pending_tif'):
            raise ValueError('Previous time in force change needs broker reconciliation; do not resubmit')
        if pending_add and pending_add.get('id') != request_id:
            raise ValueError('Previous Add edit needs broker reconciliation; do not resubmit')
        if (self.group(account, cid) or {}).get('stock_adjustment', {}).get('pending'):
            raise ValueError('Previous stock adjustment needs reconciliation; do not resubmit')
        attribution=self.group_projection(conn,account,cid)
        if attribution is not None and not attribution['known']:
            raise ValueError('Group ownership needs reconciliation; no order write allowed')
        if body.get('action') == 'manage_broker_order':
            from api.services.chart_broker_orders import manage
            return manage(self.path, conn, account, cid, body)
        if body.get('action') == 'amend_exit_tif':
            from api.services.chart_order_tif import amend
            return amend(self, conn, account, cid, body, request_id)
        if body.get('action')=='release_stale_lock':
            if not account.startswith('DU') or body.get('acknowledge_unknown') is not True:
                raise ValueError('Explicit Paper recovery acknowledgement required')
            opened=conn._bounded_order_read(conn.ib.reqAllOpenOrders,timeout_seconds=3)
            positions=conn._bounded_order_read(conn.ib.reqPositions,timeout_seconds=3)
            if any(t.order.account==account and t.contract.conId==cid and not t.isDone() for t in opened):
                raise ValueError('Working orders remain; resolve them before manual recovery')
            current=self.state(conn,cid);group=self.group(account,cid) or {}
            actual=self.group_size(conn,account,cid,positions)
            missing=[r for r in current['orders'] if r['status']=='Unknown']
            if (body.get('expected_ref')!=group.get('ref') or actual!=body.get('expected_position') or actual!=current['position'] or
                not missing or sorted(r['order_id'] for r in missing)!=sorted(body.get('order_ids',[])) or
                any(r['role'].split('_')[0]!='sl' or r['filled'] or group.get('perms',{}).get(r['role']) for r in missing) or
                any(r['status'] not in ('Unknown','Filled','Cancelled','ApiCancelled') for r in current['orders'])):
                raise ValueError('Recovery snapshot changed or unresolved order has broker identity')
            owned=group.get('origin_position',0)+sum(group['side']*(1 if r['role'].split('_')[0]=='entry' else -1)*r['filled'] for r in current['orders'])
            if owned!=actual:raise ValueError('Fills and position do not reconcile')
            # Explicit operator waiver, NOT a broker cancellation. Preserve all evidence.
            group.setdefault('operator_releases',[]).append(dict(request_id=request_id,position=actual,orders=missing,time=time.time()))
            for r in missing:group['ids'].pop(r['role'])
            for key in ('pending_stop_trim','pending_trim_edit','pending_protection','pending_edit'):
                group.pop(key,None)
            self.save_group(account,cid,group)
            with self.database() as db:
                for rid,encoded,result in db.execute('SELECT id,body,result FROM chart_paper_requests WHERE account=?',(account,)).fetchall():
                    original=json.loads(encoded);outcome=json.loads(result) if result else {}
                    if rid!=request_id and original.get('con_id')==cid and original.get('group_id')==self.group_id and outcome.get('status')=='unknown':
                        outcome['operator_release']=request_id
                        db.execute('UPDATE chart_paper_requests SET result=? WHERE id=? AND account=?',(json.dumps(outcome),rid,account))
            return
        if body.get('action')=='resize_stop':
            import copy
            conn._bounded_order_read(conn.ib.reqOpenOrders,timeout_seconds=3)
            current=self.state(conn,cid);group=self.group(account,cid) or {}
            oid=body.get('order_id');trade=getattr(self,'_resolved_trades',{}).get(oid)
            if (not trade or group.get('ref')!=body.get('expected_ref') or
                not any(r['order_id']==oid and r['role']=='sl' for r in current['orders']) or
                trade.order.account!=account or trade.contract.conId!=cid or trade.order.orderRef!=group.get('ref') or
                trade.order.orderType!='STP' or trade.order.ocaGroup or trade.order.parentId or
                trade.orderStatus.status not in ('Submitted','PreSubmitted')):
                raise ValueError('Exact working standalone stop required')
            qty=body.get('quantity');old=float(trade.order.totalQuantity);filled=float(trade.orderStatus.filled)
            if isinstance(qty,bool) or not isinstance(qty,(int,float)) or not math.isfinite(qty) or qty!=int(qty) or qty<=filled:
                raise ValueError('Stop total quantity must be a whole number above filled quantity')
            if body.get('expected_quantity')!=old or body.get('expected_price')!=trade.order.auxPrice:
                raise ValueError('Stop changed; refresh quantity editor')
            def stop_snapshot(target=trade):
                order=target.order
                return (order.orderId,order.clientId,order.permId or target.orderStatus.permId,
                    order.account,target.contract.conId,order.orderRef,order.action,order.orderType,
                    order.parentId,order.ocaGroup,order.totalQuantity,order.auxPrice,target.orderStatus.filled)
            original=stop_snapshot()
            if qty>old:
                others=conn._bounded_order_read(conn.ib.reqAllOpenOrders,timeout_seconds=3)
                if not current['known'] or current.get('sync_error') or any(t.order.account==account and t.contract.conId==cid and stop_snapshot(t)[:6]!=original[:6] for t in others):
                    raise ValueError('Reconcile other exits before increasing stop quantity')
            # These reads pump broker events. Check position after the order read,
            # then reject changed/canceled/filled stops before the single amendment.
            positions=conn._bounded_order_read(conn.ib.reqPositions,timeout_seconds=3)
            if trade.orderStatus.status not in ('Submitted','PreSubmitted') or stop_snapshot()!=original:
                raise ValueError('Stop changed while validating; refresh quantity editor')
            position=sum(float(p.position) for p in positions if p.account==account and p.contract.conId==cid)
            if not math.isfinite(position) or not position or (trade.order.action=='SELL')!=(position>0) or qty-filled>abs(position):
                raise ValueError('Stop quantity exceeds remaining position')
            order=copy.copy(trade.order);order.totalQuantity=qty
            self.modify_exit(conn,trade,order,'totalQuantity')
            return
        if body.get('action') in ('cancel_trim','cancel_exit'):
            conn._bounded_order_read(conn.ib.reqOpenOrders,timeout_seconds=3)
            current=self.state(conn,cid);group=self.group(account,cid) or {}
            oid=body.get('order_id')
            allowed_roles=('trim',) if body['action']=='cancel_trim' else ('tp','sl','close')
            if body['action']=='cancel_trim' and current.get('stock_trim_editable'):
                pending=next((r for r in current.get('pending_exits',[]) if r['order_id']==oid),None)
                if pending:
                    return self.perform(conn,account,cid,dict(body,action='resize_trim',quantity=0,
                        expected_position=current['position'],expected_orders=[dict(order_id=oid,
                        price=pending['price'],quantity=pending['quantity'])]),request_id)
            if body['action']=='cancel_exit' and body.get('confirm_remove_protection') is not True:
                raise ValueError('Confirm removal of this protection order')
            row=next((r for r in current['orders'] if r['order_id']==oid and r['role'].split('_')[0] in allowed_roles and '_retired_' not in r['role']),None)
            trade=getattr(self,'_resolved_trades',{}).get(oid)
            if not row or not trade or body.get('expected_ref')!=group.get('ref') or trade.order.account!=account or trade.contract.conId!=cid or trade.order.orderRef!=group.get('ref'):
                raise ValueError('Exact owned exit required')
            if trade.orderStatus.status in ('Cancelled','ApiCancelled','Filled'):return
            if trade.orderStatus.status not in ('Submitted','PreSubmitted','PendingCancel'):raise ValueError('Exit status needs reconciliation')
            if trade.orderStatus.status!='PendingCancel':conn.ib.cancelOrder(trade.order)
            deadline=time.monotonic()+4
            while trade.orderStatus.status not in ('Cancelled','ApiCancelled','Filled'):
                if time.monotonic()>=deadline:raise RuntimeError('Exit cancellation unconfirmed; do not replay')
                conn.ib.sleep(.05)
            return
        pending=self.group(account,cid) or {}
        if pending.get('pending_trim_edit'): raise ValueError('Previous Trim edit needs broker reconciliation')
        if pending.get('pending_resize'): raise ValueError('Previous quantity change needs broker reconciliation')
        if body.get('action') == 'cancel_protection':
            return self.cancel_protection(conn, account, cid, body)
        if body.get('action') == 'cancel_add' and 'expected_orders' not in body:
            return self.cancel_add(conn, account, cid, body)
        if attribution is None and body.get('action') in ('close','be','add','trim','resize_trim') and any(t.contract.conId==cid and t.order.account==account and t.order.orderRef in {g['ref'] for g in self.group_choices(account,cid) if g['id'] != (self.group_id or '')} for t in conn.ib.openTrades()):
            raise ValueError('Multiple order groups: manage each order separately; position actions require reconciliation')
        if body.get('action') == 'edit_entry' and body.get('cancel') is True:
            # A pure cancellation needs exact broker identity, not new contract/price rules.
            conn._bounded_order_read(conn.ib.reqOpenOrders, timeout_seconds=3)
            current = self.state(conn, cid)
            group = self.group(account, cid)
            if not group: raise ValueError('No owned entry')
            owned = getattr(self, '_resolved_trades', {})
            parent = next((owned.get(oid) for role, oid in group['ids'].items()
                           if role.split('_')[0] == 'entry' and owned.get(oid)), None)
            if not parent or parent.order.account != account or parent.contract.conId != cid or parent.order.orderRef != group.get('ref'):
                raise ValueError('Exact owned order unavailable')
            return self.edit_entry(conn, account, cid, parent.contract, current, group, body, request_id)
        if body.get('entry_type') == 'STP' and (body.get('tif') == 'OVERNIGHT' or body.get('mode') == 'overnight_entry'):
            raise ValueError('OVT supports limit orders only; STP is unavailable')
        contract = option_replacement[0] if option_replacement else contracts.resolve(conn, cid)
        if contract.secType not in ('STK','FUT','OPT'): raise ValueError('This contract supports chart viewing only')
        if body.get('action')!='submit':
            # Refresh canonical broker fields before copying an active order.
            conn._bounded_order_read(conn.ib.reqOpenOrders,timeout_seconds=3)
        current=self.state(conn,cid)
        if (contract.secType == 'STK' and abs(current.get('position', 0)) % 1
                and (body.get('action') in ('close', 'be', 'set_protection')
                     or body.get('action') == 'trim' and not (current.get('position', 0) > 0 and current.get('unprotected_trim')))):
            raise ValueError('Fractional holding supports whole-share Add and unprotected long-stock Trim only')
        if self.group(account,cid) and self.group(account,cid).get('stock_adjustment', {}).get('pending'):
            raise ValueError('Previous stock adjustment needs reconciliation; do not resubmit')
        if self.group(account,cid) and self.group(account,cid).get('pending_stop_trim'):
            raise ValueError('Previous protected Trim needs reconciliation; do not submit another action')
        action=body.get('action')
        if contract.secType == 'STK' and current.get('position', 0) > 0 and (action in ('close', 'resize_trim') or action == 'trim' and not current.get('unprotected_trim')):
            # Shared by native and web: reject before canceling exits or selling coverage.
            self.require_no_call_reservation(conn, account, contract)
        if body.get('mode') == 'overnight_entry':
            if action != 'submit': raise ValueError('Overnight entry mode only supports submit')
            return self.submit_overnight_entry(conn, account, cid, contract, current, body, request_id)
        group = self.group(account, cid)
        close_amend=action=='amend' and (body.get('role')=='close' or self.legacy_close_amend(group,body))
        if action in ('edit_entry', 'amend_original_entry'):
            if action == 'amend_original_entry' and (body.get('cancel') or not current.get('original_entry')):
                raise ValueError('Original standalone entry is no longer available')
            if not group: raise ValueError('No owned entry')
            return self.edit_entry(conn, account, cid, contract, current, group, body, request_id)
        if group and group.get('mode') == 'overnight_entry' and action == 'close':
            if not current['position'] or body.get('expected_ref') != group.get('ref'):
                raise ValueError('Explicit filled-position reference required; cancel an unfilled entry instead')
        # Fresh submissions use their own mode after checking the prior order is resolved.
        if (group and group.get('mode') == 'overnight_entry' and action not in ('close', 'submit', 'set_protection')
                and not close_amend):
            if action == 'manage_entry':
                import copy
                if not current['known'] or body.get('expected_ref') != group.get('ref'):
                    raise ValueError('Order identity changed; refresh Orders')
                trade = getattr(self, '_resolved_trades', {}).get(group['ids']['entry'])
                if not trade or trade.order.account != account or trade.contract.conId != cid or trade.order.orderRef != group['ref']:
                    raise ValueError('Exact owned order unavailable')
                if trade.orderStatus.status not in ('Submitted', 'PreSubmitted'):
                    raise ValueError('Wait for a confirmed working order')
                if trade.contract.exchange not in ('OVERNIGHT', 'SMART') or trade.order.orderType != 'LMT':
                    raise ValueError('Order route/type changed; verify Gateway')
                if body.get('operation') == 'cancel':
                    conn.ib.cancelOrder(trade.order)
                    return
                if body.get('operation') != 'amend': raise ValueError('Unsupported entry operation')
                if trade.orderStatus.filled or trade.fills:
                    raise ValueError('Entry has fills; refresh before changing it')
                if body.get('expected_price') != trade.order.lmtPrice:
                    raise ValueError('Order price changed; refresh Orders')
                try: amount = Decimal(str(body.get('price')))
                except Exception: raise ValueError('Invalid entry price')
                if not amount.is_finite() or amount <= 0: raise ValueError('Invalid entry price')
                self.validate_entry_route_price(conn, trade.contract, cid, amount)
                # Validation can pump broker events; recheck before the write.
                if trade.isDone() or trade.orderStatus.filled or trade.fills or trade.orderStatus.status not in ('Submitted','PreSubmitted'):
                    raise ValueError('Order changed while validating; refresh Orders')
                if trade.contract.exchange == 'OVERNIGHT':
                    return self.edit_entry(conn, account, cid, contract, current, group,
                        dict(price=float(amount), expected_ref=group['ref'], expected_snapshot=current['edit_snapshot']), request_id)
                amended = copy.copy(trade.order)
                amended.lmtPrice = float(amount)
                self.modify_exit(conn, trade, amended, 'lmtPrice')
                return
            if action != 'cancel_entry':
                raise ValueError('Standalone overnight entry has no TP/SL; only explicit entry cancellation is supported')
            trade = getattr(self, '_resolved_trades', {}).get(group['ids']['entry'])
            if not trade: raise ValueError('Entry status needs Gateway reconciliation')
            if trade.isDone(): raise ValueError('Entry is already finished')
            conn.ib.cancelOrder(trade.order)
            return
        def price(value):
            if isinstance(value,bool): raise ValueError('Invalid price')
            try: number=float(value)
            except (TypeError,ValueError): raise ValueError('Invalid price')
            if not math.isfinite(number) or number<=0: raise ValueError('Invalid price')
            if option_replacement:
                rules = option_replacement[1]
            else:
                state = stock_chart.states.get(cid) or stock_chart.active
                rules = state.get('price_rules', []) if state and state['con_id'] == cid else []
            increments=[r['increment'] for r in rules if r['low']<=number]
            if not increments: raise ValueError('Wait for contract price increments')
            tick=Decimal(str(increments[-1])); amount=Decimal(str(number))
            if abs(amount/tick-(amount/tick).to_integral_value())>Decimal('0.000001'): raise ValueError('Price does not match contract tick size')
            return number
        if action == 'resize_add' or action in ('amend_add', 'cancel_add') and 'expected_orders' in body:
            from api.services.chart_add_quantity import edit
            return edit(self, conn, account, cid, contract, body, request_id, price)
        if close_amend:
            return self.amend_close_limit(conn,account,cid,current,group,body,price)
        standalone_id=body.get('order_id') or ((body.get('expected_orders') or [{}])[0].get('order_id'))
        if action in ('amend','resize_trim') and any(r['order_id']==standalone_id and r.get('standalone') for r in current.get('pending_exits',[])):
            return self.edit_standalone_trim(conn,account,cid,contract,current,group,body,request_id,price)
        if action=='resize_trim':
            return self.resize_trim(conn,account,cid,current,group,body,request_id,price)
        if action=='amend_add':
            if not group or not current['known'] or body.get('expected_ref')!=group.get('ref'):
                raise ValueError('Add identity/status changed; refresh before amending')
            oid=body.get('order_id')
            row=next((r for r in current['orders'] if r['order_id']==oid),None)
            trades=getattr(self,'_resolved_trades',{})
            lot=self.pending_add_lot(group,oid,trades)
            parent=trades.get(oid)
            if not lot or not row or not parent or parent.contract.conId!=cid or parent.order.account!=account or parent.order.orderRef!=group['ref']:
                raise ValueError('Exact owned add order required')
            if row['filled'] or row['status'] not in ('Submitted','PreSubmitted') or parent.order.orderType not in ('LMT','STP'):
                raise ValueError('Add filled or is no longer amendable')
            if body.get('expected_price')!=row['price'] or body.get('expected_quantity')!=row['quantity']:
                raise ValueError('Add changed; refresh before moving')
            target=price(body.get('price'))
            take,stop=trades.get(lot.get('tp')),trades.get(lot.get('sl'))
            unprotected_add = contract.secType in ('OPT', 'STK', 'FUT') and not any(r in lot for r in ('tp','sl'))
            if unprotected_add:
                if any(t.order.account == account and t.contract.conId == cid and t.order.action != parent.order.action for t in conn.ib.openTrades()):
                    raise ValueError('Option Add cannot be amended while opposite orders are working')
            else:
                if not take or not stop or any(t.isDone() or t.orderStatus.status not in ('Submitted','PreSubmitted') for t in (take,stop)):
                    raise ValueError('Add protection needs reconciliation')
                if group['side']*(take.order.lmtPrice-target)<=0 or group['side']*(stop.order.auxPrice-target)>=0:
                    raise ValueError('Add price must lie between its TP and SL')
            import copy
            order=copy.copy(parent.order)
            field='lmtPrice' if order.orderType=='LMT' else 'auxPrice'
            setattr(order,field,target);order.transmit=True
            self.modify_exit(conn,parent,order,field)
            return
        if action == 'be' and 'reviewed_be_price' in body:
            if (body.get('expected_ref') != current.get('order_ref') or body.get('expected_position') != current.get('position')
                    or body.get('expected_snapshot') != current.get('edit_snapshot')):
                raise ValueError('Position or order changed; review break-even again')
        if action == 'be' and contract.secType in ('STK', 'OPT'):
            if contract.secType == 'STK': self.require_no_call_reservation(conn, account, contract)
            if not current.get('sl'):
                if not current.get('known') or not (current.get('protection_manageable') or current.get('unprotected_trim')) or not current.get('position', 0):
                    raise ValueError('Wait for settled entries and a known owned position')
                if body.get('expected_ref') != current.get('order_ref') or body.get('expected_snapshot') != current.get('edit_snapshot'):
                    raise ValueError('Orders changed; reopen protection settings')
                base = current['entry']
                if not math.isfinite(base) or base <= 0: raise ValueError('Wait for a valid position cost basis')
                chart = stock_chart.states.get(cid) or stock_chart.active
                rules = chart.get('price_rules', []) if chart and chart['con_id'] == cid else []
                ticks = [r['increment'] for r in rules if r['low'] <= base]
                if not ticks: raise ValueError('Wait for contract tick size')
                tick = Decimal(str(ticks[-1]))
                sign = 1 if current['position'] > 0 else -1
                target = price(float((Decimal(str(base))/tick).to_integral_value(rounding=ROUND_CEILING if sign > 0 else ROUND_FLOOR)*tick + sign*tick))
                if 'reviewed_be_price' in body and body['reviewed_be_price'] != target:
                    raise ValueError('Break-even price changed; review it again')
                if group and current.get('unprotected_trim') and body.get('manual_stop_quantity') is True:
                    positions=conn._bounded_order_read(conn.ib.reqPositions,timeout_seconds=3)
                    opened=conn._bounded_order_read(conn.ib.reqAllOpenOrders,timeout_seconds=3)
                    actual=self.group_size(conn,account,cid,positions)
                    fresh=self.state(conn,cid)
                    if actual!=current['position'] or fresh['edit_snapshot']!=current['edit_snapshot'] or not fresh.get('unprotected_trim') or any(t.order.account==account and t.contract.conId==cid and self.other_group_order(conn,account,cid,t,group) and not t.isDone() for t in opened):
                        raise ValueError('Position or orders changed before BE')
                    oid=conn.ib.client.getReqId()
                    order=StopOrder('SELL' if actual>0 else 'BUY',abs(actual),target,orderId=oid,account=account,orderRef=group['ref'],tif='GTC',transmit=True)
                    if 'sl' in group['ids']:
                        old=group['ids'].pop('sl');group['ids']['sl_retired_'+str(old)]=old
                        if 'sl' in group.get('terminal',{}):group['terminal']['sl_retired_'+str(old)]=dict(group['terminal'].pop('sl'),role='sl_retired_'+str(old))
                        if 'sl' in group.get('perms',{}):group['perms']['sl_retired_'+str(old)]=group['perms'].pop('sl')
                    group['ids']['sl']=oid;group['manual_stop_quantity']=True;group['requested_protection']=['sl']
                    self.save_group(account,cid,group)
                    conn.ib.placeOrder(contract,order)
                    return
                request = dict(body, sl=target, tp=current.get('tp') or None, confirm_replace_protection=True, be_create=True)
                return self.set_protection(conn,account,cid,contract,current,group,request,request_id,price)
        if action=='set_protection':
            return self.set_protection(conn,account,cid,contract,current,group,body,request_id,price)
        if action=='submit':
            if current['active'] or not current['known']: raise ValueError('An existing chart order needs resolution first')
            if current['position'] or (not self.group_id and any(t.contract.conId==cid and t.order.account==account for t in conn.ib.openTrades())):
                raise ValueError('Close existing position/orders for this contract before starting a new bracket')
            tif=body.get('tif', 'DAY')
            if tif not in ('DAY', 'GTC'): raise ValueError('Unsupported bracket TIF')
            side=body.get('side'); qty=body.get('quantity')
            if isinstance(side,bool) or isinstance(qty,bool) or side not in (-1,1) or not isinstance(qty,(int,float)) or not math.isfinite(qty) or qty!=int(qty) or not 1<=qty<=(10 if contract.secType in ('FUT','OPT') else 1000): raise ValueError('Invalid paper order size or side')
            entry=price(body.get('entry')); tp=price(body['tp']) if body.get('tp') is not None else None; sl=price(body['sl']) if body.get('sl') is not None else None
            if (tp is not None and side*(tp-entry)<=0) or (sl is not None and side*(sl-entry)>=0): raise ValueError('TP and SL must be on opposite sides of entry')
            if body.get('entry_type') not in ('LMT','STP'): raise ValueError('Unsupported entry type')
            if side == -1: require_call_coverage(conn,account,contract,int(qty))
            from api.services.chart_position_recovery import retire_completed
            previous = self.group(account, cid)
            retire_completed(self, conn, account, cid, previous)
            flat_predecessor = {}
            if (previous and not self.group_id and current.get('order_ref') == previous['ref']
                    and current.get('group_choices') == [dict(id='', ref=previous['ref'])]
                    and current.get('account_position', current['position']) == 0
                    and not current.get('sync_error') and current.get('close_progress', {}).get('status') == 'completed'):
                flat_predecessor['flat_predecessor'] = previous['ref']
            if contract.secType == 'FUT' or contract.secType == 'OPT' and (qty == 1 or not (tp is not None or sl is not None)):
                group=dict(ids={},lots=[],side=side,ref='WheelPaper:'+request_id,tif=tif,**flat_predecessor)
                aggregate = contract.secType == 'OPT' and tp is None and sl is None
                self.add_lots(conn,account,cid,contract,group,1 if aggregate else int(qty),body['entry_type'],entry,tp,sl,
                              unit_quantity=int(qty) if aggregate else 1)
                return
            buy='BUY' if side==1 else 'SELL'; sell='SELL' if side==1 else 'BUY'
            values = {r:v for r,v in (('tp',tp),('sl',sl)) if v is not None}
            ids={role:conn.ib.client.getReqId() for role in ('entry', *values)}
            parent=(LimitOrder if body['entry_type']=='LMT' else StopOrder)(buy,qty,entry,orderId=ids['entry'],transmit=not values)
            orders=[parent]+[(LimitOrder if r=='tp' else StopOrder)(sell,qty,v,orderId=ids[r],parentId=ids['entry'],transmit=False) for r,v in values.items()]
            orders[-1].transmit=True
            self.save_group(account,cid,dict(ids=ids,side=side,ref='WheelPaper:'+request_id,requested_protection=list(values),entry_kinds={str(ids['entry']):'entry'},**flat_predecessor))
            for order in orders:
                order.account=account;order.tif=tif if order is parent else 'GTC';order.orderRef='WheelPaper:'+request_id
                conn.ib.placeOrder(contract,order)
            return
        if not current['known']: raise ValueError('Orders need Gateway reconciliation before another action')
        group=self.group(account,cid)
        if not group and (current.get('position_manageable') or action == 'add' and current.get('stock_add_only') or action == 'trim' and current.get('stock_trim_only')) and action in ('add','trim','close'):
            # Validate the explicit limit before persisting ownership or canceling anything.
            if not account.startswith('DU') or ('entry' if action == 'add' else 'exit_price') in body:
                price(body.get('entry') if action == 'add' else body.get('exit_price'))
            group=self.adopt_existing_position(conn,account,cid,current,body)
            current=self.state(conn,cid)
        if not group: raise ValueError('No chart bracket for this contract')
        trades=getattr(self,'_resolved_trades',{})
        full_limit_trim = action == 'trim' and body.get('full_limit_trim') is True
        if full_limit_trim and not (current.get('full_limit_trim_allowed') and body.get('exit_type') == 'LMT'
                and body.get('exit_price') is not None and body.get('quantity') == abs(current['position'])):
            raise ValueError('Position or protection changed; reopen the limit Trim')
        if action in ('add', 'trim') and contract.secType == 'STK' and current.get('protected_stock_scaling'):
            from api.services.stock_scaling import adjust
            return adjust(self, conn, account, cid, contract, current, group, body, request_id, price)
        if action == 'add' and (contract.secType == 'OPT' or contract.secType in ('STK','FUT') and not current.get('scalable')):
            if body.get('expected_ref') != group.get('ref'):
                raise ValueError('Order identity changed; refresh before adding')
            if contract.secType=='OPT' and any(t.order.account==account and t.contract.conId==cid and t.order.action!=('BUY' if current['position']>0 else 'SELL') for t in conn.ib.openTrades()):
                raise ValueError('IB forbids opposite working orders on this US option: cancel TP/SL/Trim and wait for cancellation before Add')
            if not (current.get('unprotected_scaling') or current.get('independent_add')):
                raise ValueError('Wait for reconciled position and owned working orders before Add')
            qty = body.get('quantity')
            maximum = 10 if contract.secType in ('OPT','FUT') else 1000
            if isinstance(qty, bool) or not isinstance(qty, (int, float)) or not math.isfinite(qty) or qty != int(qty) or not 1 <= qty <= maximum - abs(current['position']):
                raise ValueError(f'Invalid adjustment quantity; maximum total is {maximum}')
            kind = body.get('entry_type', 'MKT')
            if kind not in ('LMT', 'STP', 'MKT'):
                raise ValueError('Unsupported add order type')
            if body.get('side', group['side']) != group['side'] or current['position'] * group['side'] <= 0:
                raise ValueError('Add direction must match the current position')
            if group['side'] == -1: require_call_coverage(conn,account,contract,int(qty))
            target = 0 if kind == 'MKT' else price(body.get('entry'))
            # Cash/coverage reads can pump fills and external order callbacks.
            fresh=self.state(conn,cid)
            if fresh.get('position')!=current['position'] or fresh.get('edit_snapshot')!=current['edit_snapshot'] or not (fresh.get('unprotected_scaling') or fresh.get('independent_add')):
                raise ValueError('Position/orders changed while checking collateral; refresh before adding')
            if body.get('expected_position') is not None and body['expected_position']!=fresh['position']:
                raise ValueError('Position changed; reopen Add')
            if current.get('independent_add'):
                oid=conn.ib.client.getReqId()
                order=MarketOrder('SELL',int(qty)) if kind=='MKT' else (LimitOrder if kind=='LMT' else StopOrder)('SELL',int(qty),target)
                order.orderId=oid;order.account=account;order.orderRef=group['ref'];order.tif=group.get('tif','DAY');order.transmit=True
                group['ids']['entry_'+str(oid)]=oid;group.setdefault('entry_kinds',{})[str(oid)]='add'
                group['simple_add']=dict(request_id=request_id,order_id=oid,kind=kind,price=target,quantity=int(qty),action='SELL',tif=order.tif)
                self.save_group(account,cid,group)
                conn.ib.placeOrder(contract,order)
                return
            if not group.get('lots'):
                group['lots'] = [dict(entry=oid) for role, oid in group['ids'].items() if role.split('_')[0] == 'entry']
            group['simple_add'] = dict(request_id=request_id)
            self.add_lots(conn, account, cid, contract, group, 1, kind, target, None, None, entry_kind='add', unit_quantity=int(qty))
            return
        if action == 'trim' and current.get('stop_trim_allowed'):
            return self.trim_standalone_stop(conn,account,cid,contract,current,group,body,request_id,price)
        if action == 'trim' and contract.secType in ('OPT','STK','FUT') and current.get('unprotected_trim'):
            if body.get('expected_ref') != group.get('ref') or body.get('expected_position') != current['position']:
                raise ValueError('Position changed; reopen Trim')
            target = price(body['exit_price']) if 'exit_price' in body and body.get('exit_type') == 'LMT' else None
            if ('exit_price' in body or 'exit_type' in body) and target is None:
                raise ValueError('Priced Trim requires a valid limit price')
            qty=body.get('quantity')
            size = abs(current['position'])
            if (isinstance(qty,bool) or not isinstance(qty,(int,float)) or not math.isfinite(qty)
                    or qty != int(qty) or not 1 <= qty <= size or (qty == size and not full_limit_trim)):
                raise ValueError('Trim quantity must be whole shares/contracts and leave a position; use Close for a full exit')
            # No cancellations, no reverse order overlap, and no automatic replay.
            if full_limit_trim:
                self.check_full_trim_orders(conn, account, cid)
            positions=conn._bounded_order_read(conn.ib.reqPositions,timeout_seconds=3)
            actual=self.group_size(conn,account,cid,positions)
            fresh=self.state(conn,cid)
            if actual!=current['position'] or fresh['position']!=actual or not fresh.get('unprotected_trim') or fresh['edit_snapshot']!=current['edit_snapshot']:
                raise ValueError('Position/orders changed before Trim; reconcile first')
            if (qty > fresh.get('trim_available', 0) or
                    full_limit_trim and (not fresh.get('full_limit_trim_allowed') or fresh.get('order_ref') != group['ref'])):
                raise ValueError('Trim exceeds unreserved position quantity')
            if contract.secType == 'STK' and actual > 0:
                available=unreserved_stock_shares(conn,account,contract)
                if qty > available+1e-8:
                    raise ValueError(f'Trim exceeds unreserved shares ({available:g}); shares are reserved for covered CALLs or stock sell orders')
            oid=conn.ib.client.getReqId()
            order=(LimitOrder('SELL' if actual>0 else 'BUY',int(qty),target) if target is not None else MarketOrder('SELL' if actual>0 else 'BUY',int(qty)))
            order.orderId=oid;order.account=account;order.tif='DAY';order.orderRef=group['ref'];order.outsideRth=contract.secType=='FUT'
            group['ids']['trim_'+str(oid)]=oid
            group['simple_adjustments']=True
            group['simple_trim']=dict(request_id=request_id,order_id=oid)
            self.save_group(account,cid,group)
            conn.ib.placeOrder(contract,order)
            return
        if action in ('add','trim'):
            if body.get('expected_ref') is not None and body['expected_ref'] != group.get('ref'):
                raise ValueError('Order identity changed; refresh before adjusting')
            if not current.get('scalable'): raise ValueError('Add/Trim requires active paired protection; use an independent order or Close')
            if not group.get('lots'):
                raise ValueError('This older bracket cannot be scaled without replacing protection; start a new protected futures bracket')
            qty = body.get('quantity')
            if isinstance(qty,bool) or not isinstance(qty,(int,float)) or not math.isfinite(qty) or qty != int(qty) or qty < 1:
                raise ValueError('Invalid adjustment quantity')
            size = abs(current['position'])
            if not size or current['position'] * group['side'] <= 0: raise ValueError('No filled chart position')
            priced_trim = action == 'trim' and 'exit_price' in body
            if priced_trim:
                if body.get('expected_ref') != group.get('ref') or body.get('expected_position') != current['position']:
                    raise ValueError('Position changed; reopen the priced exit')
                if body.get('exit_type') != 'LMT': raise ValueError('Priced trim supports limit orders only')
                target=price(body.get('exit_price'))
                if group['side']*(target-current['sl']) <= 0:
                    raise ValueError('Exit limit cannot cross the protective stop')
                if qty > size: raise ValueError('Exit quantity exceeds remaining position')
            elif action == 'trim' and qty >= size: raise ValueError('Trim must leave a position; use Close Position')
            owned = sum(group['side'] * (1 if row['role'].split('_')[0] == 'entry' else -1) * row['filled']
                        for row in current['orders'])
            if abs(owned-current['position']) > .000001: raise ValueError('Position differs from chart fills; reconcile Gateway')
            if any(self.other_group_order(conn,account,cid,t,group) for t in conn.ib.openTrades() if t.contract.conId==cid and t.order.account==account):
                raise ValueError('Other working orders exist; review Gateway')
            if group.get('adjustment',{}).get('outcome') in ('unknown','rejected'):
                raise ValueError('Previous exit needs reconciliation before another adjustment')
            live = []
            reserved=[]
            for lot in group['lots']:
                parent, take, stop = [trades.get(lot[r]) for r in ('entry','tp','sl')]
                if not all((parent,take,stop)): raise ValueError('Lot status needs reconciliation')
                if (parent.orderStatus.status in ('Cancelled','ApiCancelled') and not parent.orderStatus.filled
                        and all(t.orderStatus.status in ('Cancelled','ApiCancelled') and not t.orderStatus.filled for t in (take,stop))):
                    continue
                if (parent.orderStatus.status in ('Submitted','PreSubmitted') and not parent.orderStatus.filled
                        and all(t.orderStatus.status in ('Submitted','PreSubmitted') and not t.orderStatus.filled for t in (take,stop))):
                    continue
                if parent.orderStatus.status != 'Filled': raise ValueError('Wait for all entry orders to finish')
                if take.orderStatus.status == 'Filled' or stop.orderStatus.status == 'Filled': continue
                if take.isDone() or stop.isDone() or take.orderStatus.status not in ('Submitted','PreSubmitted') or stop.orderStatus.status not in ('Submitted','PreSubmitted'):
                    raise ValueError('An exit needs reconciliation before another adjustment')
                if lot.get('closing'):
                    if lot['tp'] not in group.get('adjustment',{}).get('acknowledged',[]): raise ValueError('Trim outcome needs reconciliation')
                    reserved.append(lot)
                else: live.append(lot)
            if len(live)+len(reserved) != size: raise ValueError('Protected lot count differs from position')
            if action=='trim' and qty>len(live):
                raise ValueError('Trim quantity exceeds unreserved position')
            if action == 'add':
                if body.get('expected_ref') is not None and body['expected_ref'] != group.get('ref'):
                    raise ValueError('Order identity changed; refresh before adding')
                kind = body.get('entry_type', 'MKT')
                if kind not in ('MKT', 'LMT', 'STP'):
                    raise ValueError('Unsupported add order type')
                if group['side'] == -1: require_call_coverage(conn,account,contract,int(qty))
                target = 0 if kind == 'MKT' else price(body.get('entry'))
                tp, sl = price(current.get('add_tp') or current['tp']), price(current['sl'])
                if kind != 'MKT':
                    if body.get('expected_ref') != group.get('ref') or body.get('side') != group['side']:
                        raise ValueError('Priced add must match the current position and order identity')
                    if body.get('expected_tp') != tp or body.get('expected_sl') != sl:
                        raise ValueError('Protection prices changed; reopen the add order')
                    if group['side'] * (tp-target) <= 0 or group['side'] * (sl-target) >= 0:
                        raise ValueError('Add price must lie between the current TP and SL')
                self.add_lots(conn,account,cid,contract,group,int(qty),kind,target,tp,sl,entry_kind='add')
            else:
                self.exit_lots(conn,account,cid,group,live[:int(qty)],trades,price,action,request_id,limit_target=target if priced_trim else None)
            return
        if action in ('amend','be'):
            if body.get('expected_ref') is not None and body['expected_ref'] != group.get('ref'):
                raise ValueError('Order identity changed; refresh before amending protection')
            if body.get('restore_trim') and (action!='amend' or body.get('role')!='tp' or not isinstance(body.get('order_id'),int)):
                raise ValueError('Exact trim order required')
            role='sl' if action=='be' else body.get('role')
            if role not in ('tp','sl'): raise ValueError('Only TP and SL can be amended')
            # BE can add one aggregate stop to entry-only lots. Its identity is
            # stored at group level; it must not be searched for in each lot.
            manual_stop = role == 'sl' and group.get('manual_stop_quantity')
            if manual_stop:
                trade=trades.get(group['ids'].get('sl'))
            else:
                trade=next((trades.get(lot.get(role)) for lot in group.get('lots',[]) if trades.get(lot.get(role)) and not trades[lot[role]].isDone()),None) if group.get('lots') else next((trades.get(r['order_id']) for r in current['orders'] if r['role'].split('_')[0]==role and r['status'] in ('Submitted','PreSubmitted')),None)
            if not trade or trade.isDone(): raise ValueError('Exit order is no longer working')
            if action=='be':
                if not current['position']: raise ValueError('BE requires a filled position')
                if not math.isfinite(current['entry']) or current['entry'] <= 0: raise ValueError('Wait for a valid position cost basis')
                base=current['entry']; chart_state=stock_chart.states.get(cid) or stock_chart.active
                rules=chart_state.get('price_rules',[]) if chart_state and chart_state['con_id']==cid else []
                ticks=[r['increment'] for r in rules if r['low']<=base]
                if not ticks: raise ValueError('Wait for contract tick size')
                tick=Decimal(str(ticks[-1])); sign=1 if current['position']>0 else -1
                rounded=(Decimal(str(base))/tick).to_integral_value(rounding=ROUND_CEILING if sign>0 else ROUND_FLOOR)*tick
                new_price=price(float(rounded+sign*tick))
                if 'reviewed_be_price' in body and body['reviewed_be_price'] != new_price:
                    raise ValueError('Break-even price changed; review it again')
            else: new_price=price(body.get('price'))
            if action=='be' and not group.get('lots') and group['side']*(current['sl']-new_price)>=0: return
            other=current['tp'] if role=='sl' else current['sl']
            if other>0 and group['side']*((other-new_price) if role=='sl' else (new_price-other))<=0: raise ValueError('TP and SL cannot cross')
            if 'reviewed_legs' in body:
                reviewed = sorted([[r['order_id'], r['price'], r['quantity'], r['filled']] for r in current['orders']
                                   if r['role'].split('_')[0] == role and r['status'] in ('Submitted', 'PreSubmitted')])
                if not reviewed or reviewed != body['reviewed_legs']:
                    raise ValueError('The selected protection changed; review its current price')
            # Initial TP is held (transmit=False) until the last bracket leg.
            # A later amendment must be transmitted on its own.
            if body.get('order_id') is not None:
                wanted=body['order_id']
                row=next((r for r in current.get('pending_exits',[]) if r['order_id']==wanted),None)
                if role!='tp' or not row or row['status'] not in ('Submitted','PreSubmitted') or body.get('expected_ref')!=group.get('ref'):
                    raise ValueError('Exact working trim exit required')
                if body.get('expected_price')!=row['price'] or body.get('expected_quantity')!=row['quantity']:
                    raise ValueError('Trim changed; refresh before moving')
                if body.get('restore_trim') and (not row.get('restore_price') or new_price!=row['restore_price']):
                    raise ValueError('Original TP changed; refresh before canceling trim')
                targets=[trades.get(wanted)]
            elif manual_stop:
                targets=[trade]
            else:
                targets=[trades.get(lot.get(role)) for lot in group['lots'] if role!='tp' or not lot.get('closing')] if group.get('lots') else [trades.get(r['order_id']) for r in current['orders'] if r['role'].split('_')[0]==role and r['status'] in ('Submitted','PreSubmitted')]
            if not any(t and not t.isDone() for t in targets): raise ValueError('No remaining exit at this level')
            for target in targets:
                if not target or target.isDone(): continue
                if action=='be' and group['side']*(target.order.auxPrice-new_price)>=0: continue
                import copy
                amended=copy.copy(target.order)
                if role=='sl': amended.auxPrice=new_price
                else: amended.lmtPrice=new_price
                amended.transmit=True;self.modify_exit(conn,target,amended,'auxPrice' if role=='sl' else 'lmtPrice')
            if role=='tp' and body.get('order_id') is None:
                group['ordinary_tp']=new_price;self.save_group(account,cid,group)
            if body.get('restore_trim'):
                self.finish_trim_restore(account,cid,group,body['order_id'])
            return
        if action == 'close' and 'exit_price' in body:
            if body.get('exit_type') != 'LMT' or body.get('expected_position') != current.get('position'):
                raise ValueError('Priced Close requires a matching position and limit type')
            price(body['exit_price'])
        if action == 'close' and body.get('expected_ref') is not None and body['expected_ref'] != group.get('ref'):
            raise ValueError('Order identity changed; refresh before closing')
        if action=='close' and group.get('lots') and current.get('scalable') and current.get('protection', {}).get('status') == 'covered':
            pending_parents=[trades[lot['entry']] for lot in group['lots']
                             if lot['entry'] in trades and not trades[lot['entry']].isDone()]
            if pending_parents:
                group['close_cancellation']=dict(request_id=request_id,parents=[t.order.orderId for t in pending_parents])
                self.save_group(account,cid,group)
            for parent in pending_parents:
                conn.ib.cancelOrder(parent.order)
            if pending_parents:
                deadline=time.monotonic()+4
                while any(not t.isDone() for t in pending_parents) and time.monotonic()<deadline:
                    conn.ib.sleep(.05)
                if any(t.orderStatus.status not in ('Filled','Cancelled','ApiCancelled') for t in pending_parents):
                    raise RuntimeError('Entry cancellation needs reconciliation; protection retained')
                # A pending Add can fill while its cancellation is in flight.
                # Re-read the position and protect/exit that unit in this same request.
                current=self.state(conn,cid)
                trades=self._resolved_trades
                if not current['known']:
                    raise RuntimeError('Entry outcome needs reconciliation; protection retained')
                group.pop('close_cancellation',None);self.save_group(account,cid,group)
            live=[]
            for lot in group['lots']:
                parent,take,stop=[trades.get(lot[r]) for r in ('entry','tp','sl')]
                if not all((parent,take,stop)): raise RuntimeError('Lot status needs reconciliation')
                if take.orderStatus.status=='Filled' or stop.orderStatus.status=='Filled': continue
                if parent.orderStatus.status=='Filled':
                    if take.isDone() or stop.isDone(): raise RuntimeError('Protection needs reconciliation')
                    live.append(lot)
                elif not parent.isDone():
                    raise RuntimeError('Entry cancellation needs reconciliation')
            if len(live)!=abs(current['position']):
                raise RuntimeError('Position changed during close; protection retained')
            if live: self.exit_lots(conn,account,cid,group,live,trades,price,action,request_id,limit_target=price(body['exit_price']) if 'exit_price' in body else None)
            return
        if action=='close':
            pending_close = trades.get(group['ids'].get('close'))
            if pending_close and not pending_close.isDone(): raise ValueError('Close order already working')
            working=[t for t in trades.values() if t.order.orderId in group['ids'].values() and not t.isDone()]
            if working:
                group['close_cancellation'] = dict(request_id=request_id, parents=[t.order.orderId for t in working])
                self.save_group(account,cid,group)
            for trade in working: conn.ib.cancelOrder(trade.order)
            deadline=time.monotonic()+4
            while any(not t.isDone() for t in working) and time.monotonic()<deadline: conn.ib.sleep(.05)
            if any(not t.isDone() for t in working): raise RuntimeError('Cancellation not confirmed')
            positions=conn._bounded_order_read(conn.ib.reqPositions,timeout_seconds=3)
            # Cancellation/position reads can deliver fills. Reconcile again and
            # include confirmed history, even if reconnect discarded Trade objects
            # or reset their temporary order IDs. Keep the broker quantity guard.
            fresh=self.state(conn,cid)
            refreshed_group=self.group(account,cid)
            if (not fresh['known'] or fresh.get('sync_error') or not refreshed_group
                or refreshed_group.get('ref')!=group.get('ref')
                or refreshed_group['ids']!=group['ids']
                or any(r['status'] not in ('Filled','Cancelled','ApiCancelled') for r in fresh['orders'])):
                raise ValueError('Orders need Gateway reconciliation before closing')
            group=refreshed_group
            trades=self._resolved_trades
            expected = group.get('origin_position',0)+sum(
                ((1 if trades[r['order_id']].order.action=='BUY' else -1) if r['order_id'] in trades
                 else group['side']*(1 if r['role'].split('_')[0]=='entry' else -1))*r['filled']
                for r in fresh['orders'])
            actual = self.group_size(conn,account,cid,positions)
            if abs(expected - actual) > .000001 or abs(fresh['position'] - actual) > .000001:
                raise ValueError('Position and executions are not synchronized; review before closing')
            if actual:
                if any(t.contract.conId==cid and t.order.account==account and self.other_group_order(conn,account,cid,t,group) for t in conn.ib.openTrades()): raise ValueError('Other working orders exist; review Gateway')
                order=MarketOrder('SELL' if actual>0 else 'BUY',abs(actual),account=account,tif='DAY',orderRef=group.get('ref','WheelPaper:'+request_id))
                if not account.startswith('DU') or 'exit_price' in body:
                    if body.get('exit_type')=='LMT' and 'exit_price' in body:
                        target=price(body['exit_price'])
                    else:
                        chart_state=stock_chart.states.get(cid) or stock_chart.active
                        quote=stock_chart.packet(chart_state,5,'rth') if chart_state and chart_state.get('con_id')==cid else {}
                        target=quote.get('bid' if actual>0 else 'ask') if quote else None
                    if not target: raise ValueError('Fresh executable quote required for Live limit close')
                    target=price(target)
                    tif = 'GTC' if contract.secType == 'OPT' and 'exit_price' in body else 'DAY'
                    order=LimitOrder('SELL' if actual>0 else 'BUY',abs(actual),target,account=account,tif=tif,orderRef=group.get('ref','WheelPaper:'+request_id))
                old_close=group['ids'].get('close')
                if old_close:
                    retired='close_retired_'+str(old_close)
                    group['ids'][retired]=old_close
                    if 'close' in group.get('perms',{}):
                        group['perms'][retired]=group['perms'].pop('close')
                    if 'close' in group.get('terminal',{}):
                        group['terminal'][retired]=dict(group['terminal'].pop('close'),role=retired)
                order.orderId=conn.ib.client.getReqId();group['ids']['close']=order.orderId
                group.pop('close_cancellation', None)
                group['close_request'] = dict(request_id=request_id, order_id=order.orderId,
                    action=order.action, kind=order.orderType, quantity=float(order.totalQuantity),
                    tif=order.tif, price=order.lmtPrice if order.orderType == 'LMT' else None)
                self.save_group(account,cid,group)
                if group.get('mode') == 'overnight_entry':
                    import copy
                    contract = copy.copy(contract); contract.exchange = 'SMART'
                conn.ib.placeOrder(contract,order)
            elif group.get('close_cancellation'):
                # All cancellations and the zero position were confirmed above.
                group.pop('close_cancellation', None)
                self.save_group(account,cid,group)
            return
        raise ValueError('Unsupported paper chart action')
