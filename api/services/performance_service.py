"""Read-only daily Flex TWR and price-index comparison, separate from the IB queue."""
import csv
import io
import json
import math
import os
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo


class PerformanceError(ValueError):
    pass


class FlexRequestError(PerformanceError):
    """Keep broker reply text private; expose only recognized error codes."""
    instructions = {
        '1012': 'The Flex token expired. Use the current token from IBKR.',
        '1013': 'Check the token IP restriction against the Mini internet connection.',
        '1014': 'Check the Activity Flex Query configured on Mini.',
        '1015': 'Check that you pasted the current Flex token, not the Query ID.',
        '1025': 'Too many failed attempts. Wait before validating again.',
    }

    def __init__(self, fallback, code):
        super().__init__(fallback)
        self.code = code if code in self.instructions else None

    def validation_message(self):
        if not self.code:
            return str(self)
        return f"IBKR Flex ({self.code}): {self.instructions[self.code]}"


def number(value):
    try:
        result = float(str(value).replace(',', '').rstrip('%'))
    except (TypeError, ValueError):
        raise PerformanceError('Missing or invalid daily TWR/NAV.') from None
    if not math.isfinite(result):
        raise PerformanceError('Non-finite daily TWR/NAV.')
    return result


def day(value):
    value = str(value).strip()
    try:
        return datetime.strptime(value, '%Y%m%d').date() if len(value) == 8 else date.fromisoformat(value)
    except ValueError:
        raise PerformanceError('Unsupported Flex date format; use yyyyMMdd or yyyy-MM-dd.') from None


def parse_flex(text, account):
    """Require explicit account and unambiguous daily rows; never infer TWR from NAV."""
    if not account:
        raise PerformanceError('Configure the performance account on the backend.')
    rows = []
    excluded = False
    if text.lstrip().startswith('<'):
        root = ET.fromstring(text)
        for statement in root.iter('FlexStatement'):
            if statement.get('accountId') != account:
                continue
            for item in statement.iter('ChangeInNAV'):
                rows.append({k.lower(): v for k, v in item.attrib.items()})
    else:
        headers = {}
        for values in csv.reader(io.StringIO(text.lstrip('\ufeff'))):
            if len(values) < 2:
                continue
            if values[0] == 'MSG' and 'excluded' in ' '.join(values[1:]).lower():
                import re
                excluded = excluded or bool(re.search(r'(?<![A-Za-z0-9])' + re.escape(account) + r'(?![A-Za-z0-9])', ' '.join(values[1:])))
            if values[0] == 'HEADER':
                headers[values[1]] = values[2:]
            elif values[0] == 'DATA' and values[1] == 'CNAV':
                row = {k.lower(): v.strip() for k, v in zip(headers.get('CNAV', []), values[2:])}
                if row.get('clientaccountid') == account:
                    rows.append(row)
    if excluded:
        raise PerformanceError('IBKR excluded the configured account from this Flex report. Previous history is retained; a complete report is required.')
    if not rows:
        raise PerformanceError('The configured account is missing from this Flex report. Previous history is retained.')
    points = {}
    for row in sorted(rows, key=lambda item: item.get('todate', '')):
        start, end = day(row.get('fromdate', '')), day(row.get('todate', ''))
        if start != end:
            continue  # Whole-period totals are not daily observations.
        model = row.get('model', '')
        if model not in ('', 'All', 'All Models'):
            continue
        twr, nav = number(row.get('twr')), number(row.get('endingvalue'))
        if nav == 0 and twr == 0 and not points:
            continue  # Empty pre-funding dates are not investment history.
        if twr <= -100 or nav <= 0:
            raise PerformanceError('Daily NAV/TWR cannot form a valid cumulative return.')
        item = {'date': end.isoformat(), 'twr': twr, 'nav': nav}
        if item['date'] in points:
            raise PerformanceError('Duplicate daily TWR rows; use a single account/base-currency report.')
        points[item['date']] = item
    if len(points) < 2:
        raise PerformanceError('Flex needs daily Change in NAV with TWR (Breakout by Day).')
    return [points[key] for key in sorted(points)]


def parse_benchmark(text, series):
    result = {}
    for row in csv.DictReader(io.StringIO(text.lstrip('\ufeff'))):
        raw = row.get(series)
        if raw in (None, '', '.'):
            continue
        value = number(raw)
        if value <= 0:
            raise PerformanceError('Invalid benchmark close.')
        result[day(row.get('DATE', row.get('observation_date', ''))).isoformat()] = value
    if len(result) < 2:
        raise PerformanceError('Benchmark daily history unavailable.')
    return result


def curves(daily, spx, ndx):
    wealth, accumulated = 1.0, {}
    for row in daily:
        wealth *= 1 + row['twr'] / 100
        if not math.isfinite(wealth) or wealth <= 0:
            raise PerformanceError('Invalid compounded TWR.')
        accumulated[row['date']] = wealth
    if len(accumulated) < 2:
        raise PerformanceError('Not enough account history.')
    # A late benchmark must not truncate reported account returns or prevent the
    # existing live P&L estimate from using the latest reported NAV. Missing
    # index observations stay unavailable; never carry a close into a new date.
    return [{'date': d, 'portfolio': accumulated[d], 'spx': spx.get(d), 'nq100': ndx.get(d)}
            for d in sorted(accumulated)]


def period_view(points, period, today=None):
    today = today or datetime.now(ZoneInfo('America/New_York')).date()
    starts = {'1W': today - timedelta(days=7), 'MTD': today.replace(day=1),
              '1M': today - timedelta(days=30), '3M': today - timedelta(days=90),
              'YTD': today.replace(month=1, day=1), '1Y': today - timedelta(days=365), 'ALL': date.min}
    if period not in starts:
        raise PerformanceError('Unsupported period.')
    start = starts[period]
    end = today
    retained_mtd_month = None
    if period == 'MTD':
        from api.services.chart_sessions import session_windows
        if not session_windows(start.isoformat(), today.isoformat()):
            previous_end = start - timedelta(days=1)
            previous_start = previous_end.replace(day=1)
            first, last = previous_start.isoformat(), previous_end.isoformat()
            if any(first <= p['date'] <= last for p in points):
                start, end = previous_start, previous_end
                retained_mtd_month = start.strftime('%Y-%m')
    prior = [p for p in points if day(p['date']) < start]
    selected = [p for p in points if start <= day(p['date']) <= end]
    if prior:
        selected.insert(0, prior[-1])
    if not selected:
        raise PerformanceError('Not enough reported data for this period.')
    base = selected[0]
    result = {'points': [{'date': p['date'], **{k: (p[k] / base[k] - 1) * 100
                    if p[k] is not None and base[k] is not None else None
                    for k in ('portfolio', 'spx', 'nq100')}} for p in selected],
            'start': base['date'], 'end': selected[-1]['date'],
            'limited_history': period != 'ALL' and day(base['date']) >= start,
            'awaiting_report': len(selected) == 1}
    if retained_mtd_month:
        result['retained_mtd_month'] = retained_mtd_month
    return result


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def download(url, *, direct_https=False):
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'Wheel/0.2', 'Cache-Control': 'no-cache'})
        handlers = [NoRedirect]
        if direct_https:
            handlers.insert(0, urllib.request.ProxyHandler({}))
        with urllib.request.build_opener(*handlers).open(req, timeout=20) as response:
            content = response.read(32 * 1024 * 1024 + 1)
        if len(content) > 32 * 1024 * 1024:
            raise PerformanceError('Report exceeds size limit.')
        return content.decode('utf-8-sig')
    except Exception:
        # Never expose the request URL (Flex puts its secret in the query).
        raise PerformanceError('Performance data download failed; check backend connectivity/configuration.') from None


def fetch_flex(config):
    base = 'https://ndcdyn.interactivebrokers.com/AccountManagement/FlexWebService/'
    token, query = config.get('token'), config.get('query_id')
    if not token or not query:
        raise PerformanceError('Configure Flex token and query_id on the backend.')
    # Match the complete annual Flex window used by AnalyticsStudio. IB may
    # exclude an account from short incremental reports even when the full
    # report contains that account's latest daily NAV/TWR.
    end = datetime.now(ZoneInfo('America/New_York')).date() - timedelta(days=1)
    start = end - timedelta(days=364)
    def fetch(action, q):
        params = {'t': token, 'q': q, 'v': '3'}
        if action == 'SendRequest':
            params.update(fd=start.strftime('%Y%m%d'), td=end.strftime('%Y%m%d'))
        url = base + action + '?' + urllib.parse.urlencode(params)
        # Mini may opt into direct HTTPS for Flex only. No automatic retry on
        # another route: IBKR can count failed requests across a shared proxy.
        if config.get('flex_direct_https') is True:
            return download(url, direct_https=True)
        return download(url)
    root = ET.fromstring(fetch('SendRequest', query))
    reference = root.findtext('ReferenceCode')
    if root.findtext('Status') != 'Success' or not reference:
        raise FlexRequestError('IBKR could not generate the Flex report; check query and token.',
                               root.findtext('ErrorCode'))
    # Keep polling the same reference: full multi-account reports can take
    # over a minute. This runs off the Gateway thread and preserves old data.
    for wait in (1, 2, 4, 8, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10):
        time.sleep(wait)
        text = fetch('GetStatement', reference)
        if not text.lstrip().startswith('<FlexStatementResponse'):
            return text
        status = ET.fromstring(text)
        if status.findtext('ErrorCode') not in ('1019', '1018'):
            raise FlexRequestError('IBKR rejected the Flex report request.', status.findtext('ErrorCode'))
    raise PerformanceError('Flex report is still generating; retry later.')


class PerformanceService:
    """One background read; bounded cache retries never occupy the IB owner."""
    def __init__(self):
        self.lock = threading.Lock()
        self.pending = False
        self.points = None
        self.updated = None
        self.error = None
        self.retry_at = 0
        self.context = None
        self.latest = None
        self.ib_closes = {}

    def read(self, config, period, include_unmatched=False, force=False):
        if period not in ('MTD', 'YTD', 'ALL'):
            return {'error': 'Unsupported period.'}, 400
        if not config.get('account_id') or not (config.get('report_path') or (config.get('token') and config.get('query_id'))):
            return {'error': 'Performance history is not configured on this backend.'}, 503
        context = json.dumps(config, sort_keys=True)
        with self.lock:
            if self.context != context:
                if self.pending:
                    return {'status': 'loading'}, 202
                self.context, self.points, self.updated, self.error, self.retry_at = context, None, None, None, 0
                self.latest = None
                self.ib_closes = {}
                self.restore(config)
            from api.services.performance_benchmarks import latest
            for series, values in latest(config.get('history_path')).items():
                self.ib_closes.setdefault(series, {}).update(values)
            if self.points:
                for point in self.points:
                    for field, series in (('spx', 'SP500'), ('nq100', 'NASDAQ100')):
                        value = self.ib_closes.get(series, {}).get(point['date'])
                        if value is not None:
                            point[field] = value
            now = time.time()
            benchmark_lag = bool(self.points and any(self.points[-1][k] is None for k in ('spx', 'nq100')))
            # Retry delayed public observations without holding a stale six-hour
            # snapshot. Explicit Refresh is bounded and never overlaps a fetch.
            ttl = 300 if benchmark_lag or self.error else 21600
            stale = self.updated is None or now - self.updated >= ttl
            refresh_requested = force and (self.updated is None or now - self.updated >= 60)
            if (stale or refresh_requested) and not self.pending and now >= self.retry_at:
                self.pending = True
                threading.Thread(target=self.refresh, args=(dict(config),), daemon=True, name='performance-history').start()
            if self.points is None:
                return ({'error': self.error}, 503) if self.error else ({'status': 'loading'}, 202)
            try:
                # Older installed clients require numeric benchmark fields.
                points = self.points if include_unmatched else [p for p in self.points
                    if all(p[k] is not None for k in ('spx', 'nq100'))]
                payload = period_view(points, period)
            except PerformanceError as error:
                return {'error': str(error)}, 422
            warning = self.error
            if warning and warning.startswith('Benchmark') and all(
                    p[k] is not None for p in self.points for k in ('spx', 'nq100')):
                warning = None
            if include_unmatched and any(payload['points'][-1][k] is None for k in ('spx', 'nq100')):
                warning = warning or 'Benchmark history is delayed or unavailable; portfolio history includes the latest report.'
            payload.update(status='ready', refreshing=self.pending, stale=stale, warning=warning,
                           fetched_at=datetime.fromtimestamp(self.updated, timezone.utc).isoformat(),
                           source='IBKR daily TWR / IBKR SPX, NDX daily closes; FRED retained history fallback (price indices)',
                           benchmark_sources={field: ('IBKR' if payload['end'] in self.ib_closes.get(series, {})
                               else 'FRED' if payload['points'][-1][field] is not None else None)
                               for field, series in (('spx', 'SP500'), ('nq100', 'NASDAQ100'))}, latest=self.latest)
            return payload, 200

    def restore(self, config):
        """Serve the account-scoped archive immediately, then refresh in background."""
        import sqlite3
        from pathlib import Path
        path = config.get('history_path')
        if not path:
            return
        try:
            uri = Path(os.path.expanduser(path)).resolve().as_uri() + '?mode=ro'
            with sqlite3.connect(uri, uri=True, timeout=1) as db:
                daily = [dict(zip(('date', 'twr', 'nav'), row)) for row in db.execute(
                    'SELECT day,twr,nav FROM daily_performance WHERE account=? ORDER BY day', (config['account_id'],))]
                try:
                    spx = dict(db.execute("SELECT day,close FROM benchmark_close WHERE series='SP500'"))
                    ndx = dict(db.execute("SELECT day,close FROM benchmark_close WHERE series='NASDAQ100'"))
                except sqlite3.Error:
                    spx, ndx = {}, {}
                from api.services.performance_benchmarks import archived
                self.ib_closes = archived(db)
                spx.update(self.ib_closes.get('SP500', {}))
                ndx.update(self.ib_closes.get('NASDAQ100', {}))
            self.points = curves(daily, spx, ndx)
            self.latest = daily[-1]
            # Archive age is unknown: never claim this is freshly downloaded.
            self.updated = 0
        except (sqlite3.Error, PerformanceError, OSError, IndexError):
            pass

    def refresh(self, config):
        try:
            if config.get('report_path'):
                with open(os.path.expanduser(config['report_path']), encoding='utf-8-sig') as file:
                    text = file.read(32 * 1024 * 1024)
            else:
                text = fetch_flex(config)
            daily = parse_flex(text, config['account_id'])
            from api.services.chart_execution_reports import archive_execution_details
            try:
                archive_execution_details(text, config)
            except Exception:
                pass  # Optional execution metadata cannot prevent performance refresh.
            from api.services.execution_record_history import archive_mtd
            try:
                archive_mtd(text, config, daily)
            except Exception:
                pass  # Invalid execution coverage must not replace known history.
            from api.services.performance_analytics import archive_analytics
            try:
                archive_analytics(text, config, daily)
            except Exception:
                pass  # Report analytics never interrupt TWR or order history.
            from api.services.stock_cost_service import archive_costs
            try:
                archive_costs(text, config)
            except Exception:
                pass  # Optional stock snapshots must not prevent performance refresh.
            # Upsert each daily record, preserving history outside the current Flex window.
            import sqlite3
            if not config.get('history_path'):
                raise PerformanceError('Configure a private history_path for persistent daily history.')
            history_path = os.path.expanduser(config['history_path'])
            os.makedirs(os.path.dirname(os.path.abspath(history_path)), exist_ok=True)
            with sqlite3.connect(history_path) as db:
                db.execute('CREATE TABLE IF NOT EXISTS daily_performance (account TEXT, day TEXT, twr REAL, nav REAL, PRIMARY KEY(account,day))')
                db.executemany('INSERT OR REPLACE INTO daily_performance VALUES (?,?,?,?)', [(config['account_id'], p['date'], p['twr'], p['nav']) for p in daily])
                daily = [dict(zip(('date','twr','nav'), row)) for row in db.execute('SELECT day,twr,nav FROM daily_performance WHERE account=? ORDER BY day', (config['account_id'],))]
            os.chmod(history_path, 0o600)
            def benchmark(series):
                from api.services.performance_benchmarks import archived
                with sqlite3.connect(history_path) as db:
                    broker = archived(db).get(series, {})
                if all(p['date'] in broker for p in daily):
                    return broker
                query = urllib.parse.urlencode({'id': series, 'cosd': daily[0]['date'], 'coed': daily[-1]['date']})
                url = 'https://fred.stlouisfed.org/graph/fredgraph.csv?' + query
                try:
                    content = download(url)
                except PerformanceError:
                    # Same bounded system-curl fallback as AnalyticsStudio; public data only.
                    import subprocess
                    try:
                        result = subprocess.run(['/usr/bin/curl', '--fail', '--silent', '--max-time', '20', url], capture_output=True, timeout=22, check=True)
                        content = result.stdout.decode('utf-8-sig')
                    except Exception:
                        raise PerformanceError('Benchmark history unavailable; account history is retained.') from None
                fresh = parse_benchmark(content, series)
                with sqlite3.connect(history_path) as db:
                    db.execute('CREATE TABLE IF NOT EXISTS benchmark_close (series TEXT, day TEXT, close REAL, PRIMARY KEY(series,day))')
                    db.executemany('INSERT OR REPLACE INTO benchmark_close VALUES (?,?,?)', [(series, d, value) for d, value in fresh.items()])
                    return dict(db.execute('SELECT day,close FROM benchmark_close WHERE series=? ORDER BY day', (series,)))
            def available_benchmark(series):
                try:
                    return benchmark(series), None
                except Exception:
                    # Flex has already succeeded. Retain its latest daily row
                    # even if an independent benchmark provider is unavailable.
                    try:
                        with sqlite3.connect(history_path) as db:
                            saved = dict(db.execute('SELECT day,close FROM benchmark_close WHERE series=? ORDER BY day', (series,)))
                    except sqlite3.Error:
                        saved = {}
                    return saved, 'Benchmark history unavailable; showing retained observations.'
            with ThreadPoolExecutor(max_workers=2) as pool:
                (spx, spx_error), (ndx, ndx_error) = list(pool.map(available_benchmark, ['SP500', 'NASDAQ100']))
            from api.services.performance_benchmarks import archived
            with sqlite3.connect(history_path) as db:
                ib_closes = archived(db)
            spx.update(ib_closes.get('SP500', {}))
            ndx.update(ib_closes.get('NASDAQ100', {}))
            if all(p['date'] in spx and p['date'] in ndx for p in daily):
                spx_error = ndx_error = None
            points = curves(daily, spx, ndx)
            with self.lock:
                self.ib_closes = ib_closes
                self.points, self.updated, self.error = points, time.time(), spx_error or ndx_error
                self.retry_at = 0
                self.latest = daily[-1]
        except Exception as error:
            with self.lock:
                self.error = str(error) if isinstance(error, PerformanceError) else 'Performance history could not be parsed.'
                self.retry_at = time.time() + 60
        finally:
            with self.lock:
                self.pending = False


def configuration():
    path = os.environ.get('WHEEL_PERFORMANCE_CONFIG', os.path.expanduser('~/Library/Application Support/Wheel/performance/config.json'))
    if not os.path.isfile(path):
        return {}
    with open(os.path.expanduser(path)) as source:
        return json.load(source)


service = PerformanceService()
