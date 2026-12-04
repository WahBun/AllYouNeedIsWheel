"""Preview-only replay of an IB Gateway history timeout using captured IBKR Last bars.
Default replay is offline. An optional Pro preview reads existing published candles only.
"""
import argparse
import json
import math
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from flask import abort, redirect, request
from api.services.chart_sessions import NY, session_windows
from api.services.stock_chart import aggregate
from ops.private_web_preview import create_demo, EPOCH

CONTRACTS = {
    320227571: ('QQQ', 'STK', 'SMART'), 4815747: ('NVDA', 'STK', 'SMART'),
    72539702: ('TQQQ', 'STK', 'SMART'), 515416632: ('ESZ6', 'FUT', 'CME'),
    815824257: ('MESZ6', 'FUT', 'CME'), 815824267: ('MNQZ6', 'FUT', 'CME'),
}
INTERVALS = (1, 5, 15, 60)


def load_capture(path):
    j = json.loads(path.read_text())
    if (CONTRACTS.get(j['id']) != (j['symbol'], j['sec'], j['ex']) or
            j['source'] != 'Last' or j['rth'] is not True or len(j['rows']) < 2):
        raise ValueError('Unexpected contract or historical source')
    minutes = []
    for t, o, h, l, c, _volume in j['rows']:
        if (type(t) is not int or t % 60 or (minutes and t <= minutes[-1]['time']) or
                not all(type(x) in (int,float) and math.isfinite(x) and x > 0 for x in (o,h,l,c)) or
                not l <= min(o,c) <= max(o,c) <= h):
            raise ValueError('Invalid minute bar')
        minutes.append(dict(time=t, open=o, high=h, low=l, close=c,
                            volume=None, volume_status='unknown', volume_unit='unknown'))
    # The newest source bar was potentially in flight at collection. Never age it into history.
    minutes.pop()
    first, last = [datetime.fromtimestamp(minutes[i]['time'], NY).date().isoformat() for i in (0,-1)]
    windows = session_windows(first, last, j['sec'] == 'FUT')
    return j['id'], [b for b in minutes if any(a <= b['time'] < z for a,z in windows)], windows


def merged_minutes(gateway, captured, *, timeout):
    """Operate on display bars only. Any existing Gateway minute takes precedence."""
    if not timeout:
        return gateway
    merged = {b['time']: b for b in captured}
    merged.update({b['time']: b for b in gateway})
    return [merged[t] for t in sorted(merged)]


def resolve_display_history(native_history, alternate, existing):
    """The secondary reader is lazy. Only an actual timeout may select it."""
    try:
        return native_history(), 'Gateway'
    except TimeoutError:
        return merged_minutes(existing, alternate(), timeout=True), 'IBKR Last historical capture'


def replay_timeout(cid):
    # Reproduce the independent Gateway timeout offline, without querying the broker.
    raise TimeoutError(f'Gateway history unavailable for {cid}')


def create_preview(source, captures, *, read_gateway=replay_timeout, publication=None):
    data = {}
    for path in captures:
        cid, bars, windows = load_capture(path)
        if not bars or cid in data: raise ValueError('Empty or duplicate capture')
        data[cid] = bars, windows
    if not data: raise ValueError('No captures')
    overlay = None
    if publication:
        if len(data) != 1: raise ValueError('Use one active chart capture for the live preview')
        from ops.preview_published_chart import PublishedChart
        cid, (bars, windows) = next(iter(data.items()))
        overlay = PublishedChart(*publication, cid, *CONTRACTS[cid][:2], bars, windows)
    app = create_demo(source)
    @app.before_request
    def history_only():
        if request.method not in ('GET','HEAD'): abort(405)
        if overlay:
            result = overlay.handle()
            if result is not None: return result
        path = request.path
        if path == '/': return redirect('/superchart?con_id='+str(next(iter(data)))+'&session=rth')
        if path == '/api/portfolio/bootstrap': return dict(positions=[],summary={},connection=dict(mode='demo', account_epoch=EPOCH))
        if path == '/api/portfolio/chart-contracts':
            q = request.args.get('q','').upper()
            exact = request.args.get('con_id',type=int)
            return dict(contracts=[dict(con_id=cid,symbol=name,local_symbol=name,label=name,security_type=sec,exchange=ex)
                    for cid,(name,sec,ex) in CONTRACTS.items() if cid in data and (not q or q in name) and exact in (cid,None)])
        if path.startswith(('/api/portfolio/stock-chart/','/api/portfolio/stock-chart-latest/')):
            cid = int(path.rsplit('/',1)[-1]) if path.rsplit('/',1)[-1].isdigit() else 0
            span = request.args.get('interval',5,type=int)
            if cid not in data or span not in INTERVALS or request.args.get('session','rth') != 'rth': abort(404)
            capture, windows = data[cid]
            try:
                minutes, history_source = resolve_display_history(lambda: read_gateway(cid), lambda: capture, [])
            except PermissionError:
                abort(403)
            if not minutes:
                return dict(error='No historical bars available'), 503
            bars = aggregate(minutes, span, windows)
            name, sec, ex = CONTRACTS[cid]
            return dict(symbol=name,local_symbol=name,security_type=sec,exchange=ex,currency='USD',
                        con_id=cid,interval=span,session='rth',bars=bars,account_epoch=EPOCH,
                        mode='snapshot',history_expanded=True,history_source=history_source,
                        as_of=minutes[-1]['time']+60, bid=None,ask=None,quote_expires_at=None)
    @app.after_request
    def label(res):
        if request.path == '/superchart' and res.status_code == 200:
            cid=request.args.get('con_id',type=int)
            if cid not in data: cid=next(iter(data))
            stamp=datetime.fromtimestamp(data[cid][0][-1]['time']+60,NY).strftime('%b %d %H:%M ET')
            html=res.get_data(as_text=True)
            a=html.index('<span style="white-space:nowrap;color:var(--accent)">Demo')
            b=html.index('<span hidden id="connection">',a)
            options = ''.join(f'<option value="{k}" {"selected" if k==cid else ""}>{CONTRACTS[k][0]}</option>' for k in data)
            controls = (f'<span style="color:var(--accent)" title="IBKR Last historical snapshot">Read only · {stamp}</span>'
                        f"""<select aria-label="Historical instrument" onchange="location.search='?con_id='+this.value+'&amp;session=rth'">{options}</select>""")
            if overlay:
                controls = '<span id="preview-trade-status">Read only · Waiting for Live trades</span>'
                html = html.replace('window.EventSource=undefined;', '')
                html = html.replace('</body>', """<script>(()=>{const label=document.getElementById('preview-trade-status');
                    async function show(){try{const r=await fetch('/preview-feed-state',{cache:'no-store'});
                    if(!r.ok)throw Error();label.textContent='Read only · '+(await r.json()).text;}
                    catch{label.textContent='Read only · Feed unavailable';}}
                    show();setInterval(show,1000);})();</script></body>""",1)
                a=html.index('<span style="white-space:nowrap;color:var(--accent)">Demo')
                b=html.index('<span hidden id="connection">',a)
            html = html[:a] + controls + html[b:]
            html = html.replace('<head>', """<head><script>try{if(!localStorage.getItem('wheel.chart-layout'))
                localStorage.setItem('wheel.chart-layout',JSON.stringify({count:4,active:0,syncVersion:1,links:{symbol:true,session:true}}))}
                catch(e){}</script>""", 1)
            res.set_data(html)
        return res
    return app


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--source',type=Path,default=ROOT)
    p.add_argument('--published-origin',help='Existing private Live Wheel HTTPS origin (one active instrument, read only)');p.add_argument('--port',type=int,default=8776);p.add_argument('captures',type=Path,nargs='+');a=p.parse_args()
    publication=None
    if a.published_origin:
        from ops.preview_published_chart import verified_reader
        publication=verified_reader(a.published_origin)
    create_preview(a.source,a.captures,publication=publication).run(host='127.0.0.1',port=a.port,threaded=True,use_reloader=False,debug=False)
