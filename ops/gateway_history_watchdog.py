"""Confirm a potentially unhealthy US historical-data connection with a completed QQQ trading window."""
import asyncio
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
import re
from zoneinfo import ZoneInfo

ET = ZoneInfo('America/New_York')
TIMEOUT = 8
CONFIRM_SECONDS = 60
SAMPLE_SECONDS = 20


@lru_cache(maxsize=3)
def previous_close(day: date):
    import pandas_market_calendars as mcal

    schedule = mcal.get_calendar('NYSE').schedule(day - timedelta(days=14), day)
    if len(schedule) < 2 or schedule.index[-1].date() != day:
        return None
    return schedule.iloc[-2]['market_close'].to_pydatetime()


class Farms:
    def __init__(self):
        self.status = {}
        self.inconclusive = False

    def notice(self, req, code, message, *_):
        # A rejected request or interrupted API session cannot establish an HMDS-only outage.
        if req >= 0 or code in (502, 504, 1100, 1101, 1102, 1300, 10197):
            self.inconclusive = True
        if req == -1 and code in (2105, 2106, 2107):
            match = re.search(r'[:. ]([a-z0-9_-]*hmds[a-z0-9_-]*)\s*$', message, re.I)
            if match:
                self.status[match[1].lower()] = code

    def yellow(self):
        us_codes = [code for name, code in self.status.items() if name.startswith('us')]
        # No other region's state overrides an explicit US disconnect. Only a
        # timed-out real US history request can turn this signal into evidence.
        if 2105 in us_codes:
            return True
        # Preserve the idle-farm probe without treating an unrelated disconnect
        # or a healthy US farm alongside an idle region as an outage.
        return 2107 in self.status.values() and 2106 not in us_codes


async def sample(ib, farms, end, latched=False):
    from ib_async import Stock

    if not farms.yellow() and not latched:
        return 'no_warning'
    # Only a timed-out query is evidence. An explicit rejection or empty reply is inconclusive.
    # The caller disconnects this dedicated clock probe immediately, releasing its request.
    ib.RaiseRequestErrors = True
    try:
        bars = await asyncio.wait_for(ib.reqHistoricalDataAsync(
            Stock('QQQ', 'SMART', 'USD', primaryExchange='NASDAQ'), end, '1800 S', '1 min',
            'TRADES', True, formatDate=2, keepUpToDate=False, timeout=0), TIMEOUT)
    except asyncio.TimeoutError:
        return 'stalled' if ib.client.isReady() and farms.yellow() and not farms.inconclusive else 'unknown'
    except Exception:
        return 'unknown'
    if any(isinstance(bar.date, datetime) and end - timedelta(minutes=30) <= bar.date < end
           and bar.close > 0 for bar in bars):
        return 'bars'
    return 'unknown'


def decide(incident, reading, scope, now):
    if reading == 'bars':
        incident.clear()
        return 'healthy'
    if incident.get('attempted'):
        return 'awaiting_history'
    if reading != 'stalled' or not scope:
        incident.clear()
        return reading
    gap = now - incident.get('last', now)
    if incident.get('scope') != scope or not 0 <= gap <= 2 * SAMPLE_SECONDS + TIMEOUT:
        incident.clear()
        incident.update(scope=scope, since=now)
    incident['last'] = now
    return 'restart' if now - incident['since'] >= CONFIRM_SECONDS else 'observing'


def trading_window(now):
    return previous_close(datetime.fromtimestamp(now, timezone.utc).astimezone(ET).date())
