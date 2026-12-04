"""Pro preview only. Read an existing Wheel publication; never open an IB subscription."""
import json
import math
import threading
import time
from datetime import datetime
from urllib.error import URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler

from flask import Response, abort, request
from api.services.chart_sessions import NY
from api.services.stock_chart import aggregate
from ops.private_web_preview import EPOCH

LIVE_SOURCES = {'IB Last tick-by-tick', 'IB RT Trade Volume'}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def verified_reader(origin):
    u = urlsplit(origin)
    if u.scheme != 'https' or not u.hostname or u.username or u.password or u.path not in ('','/') or u.query or u.fragment:
        raise ValueError('Expected a private HTTPS origin')
    http = build_opener(ProxyHandler({}), NoRedirect())
    def read(path):
        with http.open(origin.rstrip('/') + '/api/' + path, timeout=1.5) as res:
            raw = res.read(2_000_001)
            if len(raw) > 2_000_000: raise ValueError('Unexpected payload size')
            return json.loads(raw)
    profile = read('account/profiles')
    if profile.get('selected') != 'live' or profile.get('verified') is not True or not profile.get('epoch'):
        raise ValueError('No verified Live account')
    epoch = profile['epoch']
    def latest(cid):
        return read(f'portfolio/stock-chart-latest/{cid}?' + urlencode(dict(interval=1, session='rth',epoch=epoch)))
    return latest, epoch


def positive(x):
    return type(x) in (float, int) and math.isfinite(x) and x > 0


class PublishedChart:
    def __init__(self, reader, epoch, cid, name, sec, seed, windows, clock=time.time):
        self.reader, self.epoch, self.cid, self.name, self.sec = reader, epoch, cid, name, sec
        self.clock = clock
        self.minutes = {b['time']: b for b in seed}
        self.last_seed = seed[-1]['time']
        self.windows = windows
        self.start, self.end = next((a,z) for a,z in windows if a <= self.last_seed < z)
        self.next_read = 0
        self.tick = 0
        self.available = False
        self.lock = threading.Lock()

    def accept(self, p, now):
        stamp = p.get('last_tick')
        if not (p.get('account_epoch') == self.epoch and p.get('con_id') == self.cid and
                p.get('local_symbol') == self.name and p.get('security_type') == self.sec and
                p.get('currency') == 'USD' and p.get('interval') == 1 and p.get('session') == 'rth' and
                p.get('source') in LIVE_SOURCES and p.get('status') == 'live' and p.get('mode') == 'snapshot' and
                positive(stamp) and self.tick <= stamp and self.start <= stamp < self.end and
                positive(p.get('server_time')) and -1 <= now-p['server_time'] < 3 and -1 <= now-stamp < 10):
            raise ValueError('No current matching trade publication')
        tail = {}
        for b in p['bars']:
            t = b['time']
            if type(t) is not int or t % 60: raise ValueError('Invalid minute')
            if t <= self.last_seed or not self.start <= t < self.end: continue
            o,h,l,c = (b[k] for k in ('open','high','low','close'))
            if not all(positive(v) for v in (o,h,l,c)) or not l <= min(o,c) <= max(o,c) <= h:
                raise ValueError('Invalid OHLC')
            if t in tail or t > int(stamp)//60*60: raise ValueError('Invalid trade minute')
            tail[t] = dict(time=t, open=o,high=h,low=l,close=c, volume=None,
                           volume_status='unknown',volume_unit='unknown')
        if int(stamp)//60*60 not in tail: raise ValueError('Missing traded minute')
        self.minutes.update(tail)
        self.tick, self.available = stamp, True

    def sample(self):
        with self.lock:
            now = self.clock()
            if self.start <= now < self.end and now >= self.next_read:
                try:
                    self.accept(self.reader(self.cid), self.clock())
                    self.next_read = self.clock() + .35
                except (URLError, OSError, ValueError, KeyError, TypeError):
                    self.available = False
                    self.next_read = self.clock() + 2
            return [self.minutes[t] for t in sorted(self.minutes)], self.tick

    def description(self):
        with self.lock:
            now = self.clock()
            fresh = self.available and 0 <= now-self.tick < 10 and self.start <= now < self.end
            through = min(int(now)//60*60, self.end)
            missing = sum(t not in self.minutes for t in range(self.start,through,60))
            end = self.tick if self.tick else self.last_seed+60
            clock = datetime.fromtimestamp(end, NY).strftime('%H:%M:%S ET')
            text = ('Live trades' if fresh else 'Last available data') + ' · ' + clock
            if missing: text += f' · {missing} missing closed minutes'
            return dict(text=text, fresh=fresh, missing=missing)

    def packet(self, minutes, tick, span):
        return dict(con_id=self.cid, symbol=self.name, local_symbol=self.name, security_type=self.sec,
                    exchange='CME' if self.sec=='FUT' else 'SMART', currency='USD', interval=span, session='rth',
                    generation='read-only-preview',account_epoch=EPOCH, mode='snapshot',history_expanded=True,
                    bars=aggregate(minutes, span,self.windows), server_time=self.clock(),last_tick=tick or None,
                    bid=None, ask=None, quote_expires_at=None)

    def stream(self, spans):
        # One local sample for the four panes. Closing the tab ends the generator and all reads.
        def events():
            previous = {}
            sequence = 0
            while True:
                rows, tick = self.sample()
                sequence += 1
                for span in spans:
                    p = self.packet(rows,tick,span)
                    bars = p['bars']
                    old = previous.get(span)
                    if old and bars[-1]['time'] >= old[-1]['time']:
                        prior = {b['time']:b for b in old}
                        changed = [b for b in bars if b != prior.get(b['time'])]
                        if len(changed) <= 2 and all(b['time'] >= old[-1]['time'] for b in changed):
                            p.update(mode='delta', bars=changed or bars[-1:])
                    previous[span] = bars
                    yield 'data: ' + json.dumps(dict(p,sequence=sequence),separators=(',',':')) + '\n\n'
                time.sleep(.45)
        return Response(events(), mimetype='text/event-stream',headers={'Cache-Control':'no-store','X-Accel-Buffering':'no'})

    def handle(self):
        path = request.path
        if path == '/preview-feed-state': return self.description()
        if not path.startswith('/api/portfolio/stock-chart'): return None
        endpoint, _, number = path.rpartition('/')
        if endpoint not in ('/api/portfolio/stock-chart', '/api/portfolio/stock-chart-latest','/api/portfolio/stock-chart-stream'): return None
        if number != str(self.cid): abort(404)
        if endpoint.endswith('-stream'):
            try:
                contexts = json.loads(request.args['contexts'])
                if not isinstance(contexts,list) or not 1 <= len(contexts) <= 4: raise ValueError()
                spans = []
                for c in contexts:
                    if c['cid'] != self.cid or c['session'] != 'rth' or c['interval'] not in (1,5,15,60): raise ValueError()
                    spans.append(c['interval'])
                if len(set(spans)) != len(spans) or request.args.get('epoch') != EPOCH: raise ValueError()
            except (ValueError,TypeError,KeyError): abort(400)
            return self.stream(spans)
        span = request.args.get('interval',5,type=int)
        if span not in (1,5,15,60) or request.args.get('session','rth') != 'rth': abort(404)
        return self.packet(*self.sample(),span)
