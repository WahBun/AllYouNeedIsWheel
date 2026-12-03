"""Optional, display-only RTH minutes from an already authenticated IBKR Web API.
No brokerage logins, tick subscriptions, account switches, or order endpoints.
"""
import asyncio
from bisect import bisect_left
from datetime import datetime
import json
import logging
import math
import os
import ssl
import threading
import time
from urllib.parse import urlencode, urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, HTTPSHandler, ProxyHandler

from api.services.chart_sessions import NY, cme_regular, session_windows


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def eligible(contract):
    return (contract.currency == 'USD' and contract.conId > 0 and
            ((contract.secType == 'STK' and contract.symbol == 'QQQ') or
             (cme_regular(contract) and contract.symbol in ('MES','MNQ') and
              bool(contract.localSymbol and contract.lastTradeDateOrContractMonth))))


class IBWebHistory:
    def __init__(self, origin):
        u = urlsplit(origin)
        if (u.scheme != 'https' or u.hostname not in ('localhost','127.0.0.1','::1') or
                u.path not in ('','/') or u.query or u.fragment or u.username or u.password):
            raise ValueError('Expected the HTTPS loopback origin of an authenticated IBKR Web API')
        self.root = origin.rstrip('/') + '/v1/api/iserver/'
        self.slots = threading.BoundedSemaphore(3)

    def __call__(self, account, cid, symbol, local, exchange):
        # All contracts share this limit. Never queue a broker/order worker here.
        if not self.slots.acquire(blocking=False):
            raise OSError('Independent history busy')
        try:
            return self.fetch(account, cid, symbol, local, exchange)
        finally:
            self.slots.release()

    def fetch(self, account, cid, symbol, local, exchange):
        tls = ssl.create_default_context(cafile=os.environ.get('WHEEL_IBKR_HISTORY_CA') or None)
        http = build_opener(ProxyHandler({}), _NoRedirect(), HTTPSHandler(context=tls))
        def get(path):
            with http.open(self.root + path, timeout=4) as res:
                raw = res.read(500_001)
            if len(raw) > 500_000:
                raise ValueError('Oversize IBKR history reply')
            reply = json.loads(raw)
            if not isinstance(reply, dict):
                raise ValueError('Unexpected IBKR reply')
            return reply
        def verify():
            r = get('accounts')
            if (r.get('selectedAccount') != account or not isinstance(r.get('accounts'), list)
                    or account not in r['accounts']):
                raise ValueError('Independent history account mismatch')
        verify()
        # Wheel's CME RTH includes the quarter hour after the cash close.
        # Request all exchange trades and clip to Wheel's session in closed_minutes.
        outside = exchange == 'CME'
        r = get('marketdata/history?' + urlencode(dict(conid=cid, exchange=exchange, period='1d',
                bar='1min', source='Last', outsideRth=str(outside).lower())))
        verify()
        if (r.get('symbol') not in (symbol, local) or r.get('conid',cid) != cid or
                r.get('barLength') != 60 or r.get('outsideRth') is not outside or r.get('mktDataDelay') != 0 or
                r.get('mdAvailability') not in ('S','R','RP','Rp','RB','RPB','RpB') or
                r.get('source', 'Last') != 'Last' or not isinstance(r.get('data'),list)):
            raise ValueError('Unexpected IBKR history metadata')
        return r['data']


def closed_minutes(rows, start, cutoff):
    out = {}
    for r in rows:
        ts = r['t']
        if type(ts) is not int or ts % 60000: raise ValueError('Invalid minute timestamp')
        t = ts // 1000
        if not start <= t < cutoff: continue
        o,h,l,c = (r[k] for k in 'ohlc')
        if (t in out or not all(type(x) in (int,float) and math.isfinite(x) and x > 0 for x in (o,h,l,c))
                or not l <= min(o,c) <= max(o,c) <= h):
            raise ValueError('Invalid closed trade minute')
        out[t] = dict(time=t,open=o,high=h,low=l,close=c,volume=None,volume_status='unknown',volume_unit='unknown')
    return out


class RthBackfill:
    def __init__(self, reader, state, current, publish):
        self.read, self.state, self.current, self.publish = reader, state, current, publish
        self.extra, self.view, self.signature, self.native = {}, [], None, None
        self.check_at, self.task, self.day = 0, None, None
        self.account = state['conn'].account_id
        self.closed = False

    def valid(self):
        s = self.state
        conn = s['conn']
        return (not self.closed and self.current() and conn.is_connected() and conn.ib.client is s['client']
                and conn.account_id == self.account and isinstance(self.account,str) and self.account.startswith('U')
                and self.account in conn.ib.managedAccounts() and getattr(s['ticker'],'marketDataType',None)==1
                and not s.get('history_permission_denied') and not s.get('permission_errors'))

    def close(self):
        self.closed = True
        if self.task: self.task.cancel()
        self.extra.clear()
        self.native = self.signature = None
        self.view = []

    def displayed(self, bars, now):
        if self.closed: return bars
        if now >= self.check_at:
            self.check_at = now + 15
            today = datetime.fromtimestamp(now,NY).date().isoformat()
            if self.day != today:
                self.day = today
                self.extra = {}
                self.signature = None
            if self.valid() and self.task is None:
                contract = self.state['contract']
                windows = session_windows(today,today,cme_regular(contract))
                if windows and windows[0][0] <= now < windows[0][1]:
                    start = windows[0][0]
                    cutoff = int(now)//60*60
                    idx = bisect_left(bars,start,key=lambda b:b['time'])
                    present = {b['time'] for b in bars[idx:]}
                    partial = self.state.get('rth_partial_minute')
                    if partial not in self.state['timed_trades'].settled: present.discard(partial)
                    present.update(self.extra)
                    if any(t not in present for t in range(start,cutoff,60)):
                        args = (self.account,contract.conId,contract.symbol,contract.localSymbol,
                                'CME' if cme_regular(contract) else 'SMART')
                        self.task = asyncio.get_event_loop().create_task(self.fill(args,start,cutoff,today))
        if not self.extra or not self.valid(): return bars
        # Native bars remain shared by reference so same-minute trades take the normal tail path.
        sig = (len(bars),bars[0]['time'] if bars else None,bars[-1]['time'] if bars else None,
               self.state.get('history_revision',0))
        if self.native is not bars or self.signature != sig:
            self.native = bars
            rows = dict(self.extra)
            partial = self.state.get('rth_partial_minute')
            rows.update((b['time'],b) for b in bars if b['time'] != partial or
                        partial not in self.extra or partial in self.state['timed_trades'].settled)
            self.view = [rows[t] for t in sorted(rows)]
            self.signature = sig
        return self.view

    async def fill(self,args,start,cutoff,day):
        try:
            raw = await asyncio.to_thread(self.read,*args)
            rows = closed_minutes(raw,start,cutoff)
            if not self.valid() or self.day != day or datetime.fromtimestamp(time.time(),NY).date().isoformat()!=day:
                return
            if not rows: raise ValueError('No closed RTH minutes')
            changed = any(self.extra.get(t) != b for t,b in rows.items())
            self.extra.update(rows)
            self.check_at = time.time()+60
            if changed:
                self.signature = None
                self.state['history_revision'] = self.state.get('history_revision',0)+1
                self.publish()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.check_at = time.time()+90
            logging.getLogger('autotrader.api').warning('RTH chart history unavailable for %s (%s)',args[1],type(exc).__name__)
        finally:
            self.task = None


def configured_reader():
    origin = os.environ.get('WHEEL_IBKR_HISTORY_ORIGIN')
    source = os.environ.get('WHEEL_IBKR_HISTORY_SOURCE')
    if source:
        if source != 'ibkr-mcp' or origin:
            logging.getLogger('autotrader.api').warning('Conflicting RTH history settings; using Gateway history')
            return None
        from api.services.chart_ibkr_mcp import IBKRConnectorHistory
        return IBKRConnectorHistory()
    if not origin: return None
    try:
        return IBWebHistory(origin)
    except ValueError:
        logging.getLogger('autotrader.api').warning('Invalid RTH history origin; using Gateway history')
        return None
