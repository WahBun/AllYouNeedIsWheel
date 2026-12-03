"""Single held-stock chart pilot. Read-only IB Last ticks, never order writes.

All access runs on the existing serialized IB thread. HTTP delivers aggregated
bars at the caller cadence; source ticks are preserved in OHLC, not snapshots.
"""
import asyncio
import math
from bisect import bisect_left
import time
from datetime import date, datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from functools import lru_cache
import pandas_market_calendars as calendars
from api.services.chart_history_pressure import HistoryDeferred, read_history_now
from api.services.chart_rth_backfill import RthBackfill, configured_reader, eligible as rth_backfill_eligible
from api.services.chart_history_cache import MinuteHistoryCache
from api.services.chart_last_gap import LastTradeGap
from api.services.chart_timed_trades import ChartTrades
from ib_async.wrapper import Wrapper
from api.services.chart_sessions import cme_regular, session_windows, rth_source_size
from api.services.chart_initial_history import InitialChartHistory, ChartHistoryPending, chart_subscription_current


def option_data_notice(data_type, bars, now, live=False, interval_seconds=60):
    if data_type == 4: return 'Delayed frozen option data'
    if data_type == 3: return 'Delayed option data'
    if data_type == 2: return 'Frozen option data'
    if not bars: return 'No option trades in the selected session; try ETH or a longer interval'
    if len(bars) < 20: return 'Limited option history; indicators may need more bars'
    if live: return 'IB option bars · live updates'
    if now - bars[-1]['time'] >= interval_seconds: return 'No recent option trades · showing historical bars'
    return 'Historical option bars · waiting for updates'


def positive(value):
    try:
        number = float(value)
        return number if math.isfinite(number) and 0 < number < 1e100 else None
    except (TypeError, ValueError):
        return None


def historical_volume(bar):
    """Preserve IB's reported snapshot units; never assume shares vs lots."""
    value = getattr(bar, 'volume', None)
    try:
        value = float(value) if not isinstance(value, bool) else None
    except (TypeError, ValueError, OverflowError):
        value = None
    valid = value is not None and math.isfinite(value) and 0 <= value < 1e100
    return dict(volume=value if valid else None,
                volume_status='historical_snapshot' if valid else 'unknown',
                volume_unit='IB_reported')


def minute_bars(history):
    rows = {}
    for bar in history:
        if not isinstance(bar.date, datetime) or bar.date.tzinfo is None:
            continue
        prices = [positive(getattr(bar, field)) for field in ('open', 'high', 'low', 'close')]
        if None in prices:
            continue
        o, h, l, c = prices
        if l <= min(o, c) <= max(o, c) <= h:
            stamp = int(bar.date.timestamp())
            rows[stamp] = dict(time=stamp, open=o, high=h, low=l, close=c, **historical_volume(bar))
    return [rows[stamp] for stamp in sorted(rows)]


def unknown_volume(bar):
    # No trade identity or history/live watermark: adding sizes can double count.
    if bar.get('volume_status') == 'historical_snapshot':
        bar['historical_volume'] = bar.get('volume')
    bar.update(volume=None, volume_status='unknown', volume_unit='IB_reported')
    return bar


def merge_minute_history(state, older, request_start):
    merged = {b['time']: b for b in state['bars']}
    merged.update({b['time']: b for b in older})
    if state.get('timed_trades'):
        state['timed_trades'].settle_history(older, request_start)
    for stamp, live in state['live_bars'].items():
        baseline = merged.get(stamp, live)
        merged[stamp] = unknown_volume(dict(baseline, high=max(baseline['high'], live['high']),
                                            low=min(baseline['low'], live['low']), close=live['close']))
    state['bars'] = sorted(merged.values(), key=lambda bar: bar['time'])[-12000:]


def merge_volume(target, incoming):
    """Aggregate disjoint bars only; any unknown constituent stays unknown."""
    if 'volume_status' not in target and 'volume_status' not in incoming:
        return
    a, b = target.get('volume'), incoming.get('volume')
    if (target.get('volume_status') == incoming.get('volume_status') == 'historical_snapshot'
            and target.get('volume_unit') == incoming.get('volume_unit') and a is not None and b is not None):
        target['volume'] = a + b
    else:
        target.pop('historical_volume', None)
        unknown_volume(target)
        target.pop('historical_volume', None)  # Partial aggregates are not a total.


def apply_tick(bars, timestamp, price):
    price = positive(price)
    if price is None or not math.isfinite(timestamp):
        return False
    minute = int(timestamp) // 60 * 60
    if bars and minute < bars[-1]['time']:
        return False
    if not bars or minute > bars[-1]['time']:
        bars.append(dict(time=minute, open=price, high=price, low=price, close=price))
        del bars[:-12000]
    else:
        bar = bars[-1]
        bar.update(high=max(bar['high'], price), low=min(bar['low'], price), close=price)
    return True


@lru_cache(maxsize=16)
def regular_sessions(day, cme=False):
    date = datetime.fromisoformat(day).date()
    return session_windows((date - timedelta(days=14)).isoformat(), (date + timedelta(days=1)).isoformat(), cme)


def aggregate(bars, minutes, sessions=None):
    result = []
    for bar in bars:
        anchor = 0
        if sessions is not None:
            interval = next(((start, end) for start, end in sessions if start <= bar['time'] < end), None)
            if interval is None:
                continue
            anchor = interval[0]
        stamp = (bar['time'] - anchor) // (60 * minutes) * (60 * minutes) + anchor
        if not result or result[-1]['time'] != stamp:
            result.append(dict(bar, time=stamp))
        else:
            merge_volume(result[-1], bar)
            result[-1].update(high=max(result[-1]['high'], bar['high']),
                              low=min(result[-1]['low'], bar['low']), close=bar['close'])
    return result


@lru_cache(maxsize=128)
def period_close(day, minutes, session, cme=False):
    start = date.fromisoformat(day)
    if minutes == 10080:
        end = start + timedelta(days=6-start.weekday())
    elif minutes == 43200:
        end = (start.replace(day=28)+timedelta(days=4)).replace(day=1)-timedelta(days=1)
    else:
        end = start
    schedule = calendars.get_calendar('NYSE').schedule(start_date=start, end_date=end)
    if schedule.empty:
        return None
    close = schedule.iloc[-1].market_close.to_pydatetime()
    if session == 'rth' and cme and minutes < 1440:
        close += timedelta(minutes=15)
    if session == 'all':
        close = close.astimezone(ZoneInfo('America/New_York')).replace(hour=20,minute=0,second=0)
    return close.timestamp()


def bar_close_time(bar, minutes, session, now, contract=None):
    if not bar:
        return None
    start = bar['time']
    nyday = datetime.fromtimestamp(start, ZoneInfo('America/New_York')).date()
    daily = minutes >= 1440 or (minutes == 480 and session == 'rth')
    if daily:
        end = period_close(nyday.isoformat(), minutes, session, cme_regular(contract))
    else:
        end = start + minutes*60
        if session == 'rth':
            window = next(((a,b) for a,b in regular_sessions(nyday.isoformat(), cme_regular(contract)) if a<=start<b),None)
            if not window:
                return None
            end = min(end, window[1])
    return end if end is not None and start <= now < end else None


class StockChart:
    MAX_CONTRACTS = 8  # Two independent four-chart pages; never unbounded.
    IDLE_SECONDS = 300  # Keep a bounded subscription warm across short app switches.
    def __init__(self, history_cache=None, minute_cache=None, stock_minute_cache=None):
        from api.services.chart_eight_history import EightHourHistory
        self.eight_history = EightHourHistory(self, history_cache)
        self.minute_cache = minute_cache if minute_cache is not None else MinuteHistoryCache()
        self.stock_minute_cache = stock_minute_cache if stock_minute_cache is not None else MinuteHistoryCache(stocks=True)
        self.active = None
        self.states = {}
        self.next_request = {}
        self.request_errors = {}
        self.listeners = set()
        self.option_trade_listeners = set()
        self.last_trade_observers = {}
        self.initial_history = InitialChartHistory()
        self.rth_reader = configured_reader()
        self.has_subscribers = lambda con_id: False

    def observe_alert_trade_times(self, wrapper):
        """Retain wire trade times for alerts and exchange-timed chart bars."""
        if not isinstance(wrapper, Wrapper) or getattr(wrapper, '_wheel_alert_last_installed', False):
            return
        receive = wrapper.tickByTickAllLast

        def on_last(req_id, kind, stamp, price, *fields):
            receive(req_id, kind, stamp, price, *fields)
            ticker = wrapper.reqId2Ticker.get(req_id)
            if ticker is None or wrapper.ticker2ReqId.get('Last', {}).get(ticker) != req_id:
                return
            cid = ticker.contract.conId
            state = self.states.get(cid)
            if not state or state['ticker'] is not ticker or state['conn'].ib.wrapper is not wrapper:
                return
            trades = state.get('timed_trades')
            if trades and ticker.tickByTicks:
                # The SDK stamps its TickByTickAllLast with local receipt time.
                # Keep the wire timestamp separately so other ticker listeners are unchanged.
                trades.wire_times[id(ticker.tickByTicks[-1])] = stamp
            observer = self.last_trade_observers.get(cid)
            if not observer:
                return
            if ticker.marketDataType != 1:
                state.pop('alert_last_trade', None)
                return
            now = time.time()
            old, prior = state.get('alert_last_trade', (None, None))
            if (positive(price) is None or not 0 <= now - stamp < 60
                    or (prior is not None and stamp < prior)):
                return
            state['alert_last_trade'] = price, stamp
            observer(state, old, prior, price, stamp, now)

        wrapper.tickByTickAllLast = on_last
        wrapper._wheel_alert_last_installed = True

    def observe_option_trade(self, state, bar):
        # Seed snapshots and backfilled bars never enter the alert crossing path.
        prior = state.pop('alert_bar', None)
        stamp, now = bar['time'], time.time()
        if not self.option_trade_listeners or state['ticker'].marketDataType != 1 or not 0 <= now - stamp < 60:
            return
        state['alert_bar'] = bar, now
        if not prior or not bar['volume']:
            return
        previous, seen = prior
        if previous['close'] == bar['close'] or not 0 <= now - seen <= 60:
            return
        new_minute = stamp == previous['time'] + 60
        more_trades = (stamp == previous['time'] and previous['volume'] is not None
                       and bar['volume'] > previous['volume'])
        if new_minute or more_trades:
            for listener in tuple(self.option_trade_listeners):
                listener(state, previous['close'], bar['close'], max(seen, stamp), now)

    def stop(self, reset_cooldown=False):
        try:
            self.eight_history.clear()
            self.initial_history.clear()
            for state in list(self.states.values()):
                self.stop_state(state)
            if self.active is not None:
                self.stop_state(self.active)
        finally:
            if reset_cooldown:
                # Account handover must not inherit the previous account's pacing or errors.
                # Normal idle/reconnect cleanup retains pacing within the same account.
                self.next_request.clear()
                self.request_errors.clear()

    def stop_state(self, state):
        if state.get('rth_backfill'): state['rth_backfill'].close()
        self.states.pop(state['con_id'], None)
        if self.active is state: self.active = None
        if state:
            for task in state.get('volatility_pending', {}).values():
                # Evicting one chart must not cancel another chart's shared index read.
                if not any(task in other.get('volatility_pending', {}).values() for other in self.states.values()):
                    task.cancel()
            task = state.pop('rules_task', None)
            if task is not None: task.cancel()
            if state.get('option_history_error') is not None:
                state['conn'].ib.errorEvent -= state['option_history_error']
            recovery = state.pop('option_history_recovery', None)
            if recovery is not None:
                recovery.cancel()
            if state.get('minute_history') is not None:
                state['minute_history'].updateEvent -= state['history_handler']
                state['conn'].ib.cancelHistoricalData(state['minute_history'])
            for historical in state.get('ema_history', {}).values():
                state['conn'].ib.cancelHistoricalData(historical)
            for historical in state.get('higher', {}).values():
                state['conn'].ib.cancelHistoricalData(historical)
            if state.get('timed_trades'):
                state['timed_trades'].close()
            if state.get('index_bars'):
                return  # The minute-history subscription above is the index's only feed.
            state['ticker'].updateEvent -= state['handler']
            if state.get('tick_error_handler') is not None:
                state['conn'].ib.errorEvent -= state['tick_error_handler']
            try:
                if state.get('option_bars'): return  # Shared quote subscription belongs to the connection cache.
                state['conn'].ib.cancelTickByTickData(state['contract'], 'Last')
                state['conn'].ib.cancelTickByTickData(state['contract'], 'BidAsk')
            except Exception:
                pass

    def expire(self, state):
        if self.states.get(state['con_id']) is not state:
            return
        if time.monotonic() - state['used'] >= self.IDLE_SECONDS:
            self.stop_state(state)
        else:
            asyncio.get_event_loop().call_later(30, self.expire, state)

    def refresh_option_quotes(self, state):
        """Renew a silent option stream on the IB owner, never cached prices."""
        conn=state['conn']
        if (not state.get('option_bars') or self.states.get(state['con_id']) is not state
                or not conn.is_connected() or state['client'] is not conn.ib.client
                or conn.ib.ticker(state['contract']) is not state['ticker']
                or getattr(conn,'_market_data_type',None) not in (None,1)):
            return
        now=time.monotonic()
        requested=state.setdefault('quote_requested_at',now)
        if now-state.get('quote_checked_at',-1e9)<1:
            return
        state['quote_checked_at']=now
        wall=time.time()
        quotes=state['quotes']
        if (getattr(state['ticker'],'marketDataType',None)==1 and all(
                side in quotes and positive(quotes[side][1]) is not None
                and 0<=wall-quotes[side][0]<30 for side in ('bid','ask'))):
            state['quote_refresh_attempts']=0
            return
        attempts=state.get('quote_refresh_attempts',0)
        if now-requested<min(300,30*2**min(attempts,4)):
            return
        state.update(quote_requested_at=now,quote_refresh_attempts=attempts+1)
        # Cancellation can reuse the same Ticker. Only later IB callbacks may
        # establish either side again; historical bars/last never count.
        state['quotes'].clear()
        state.pop('iv_quote',None)
        try:
            ticker=conn.get_market_ticker(state['contract'],refresh=True)
        except Exception:
            return  # Retain the chart; bounded retries also cover request errors.
        if ticker is not state['ticker']:
            state['ticker'].updateEvent -= state['handler']
            state['ticker']=ticker
            ticker.updateEvent += state['handler']

    def request_eight_hour_history(self, state):
        self.eight_history.request(state)

    def eight_hour_snapshot(self, state):
        self.request_eight_hour_history(state)
        if not state.get('rth_eight_cache_loaded') and self.eight_history.cache.key(state) is not None:
            # Disk I/O stays off the owner. The existing 202 admission releases
            # the API lane and retries after 500ms; warm history is shown whole.
            raise ChartHistoryPending('Loading saved chart history')
        return self.eight_hour_packet(state)

    def eight_hour_packet(self, state):
        # Reuse the incremental live aggregation. Aggregate the immutable older
        # source only when history changes, never once per incoming tick.
        seed = state['bars']
        window_key = tuple(datetime.fromtimestamp(bar['time'], ZoneInfo('America/New_York')).date().isoformat() for bar in (seed[0], seed[-1])) if seed else None
        saved = state.get('rth_eight_seed_windows')
        if window_key and (not saved or saved[0] != window_key):
            saved = state['rth_eight_seed_windows'] = (window_key, session_windows(*window_key, cme_regular(state['contract'])))
        packet = self.packet(state, 480, 'rth', include_history=False, rth_windows=saved[1] if saved else ())
        older = state.get('rth_eight_history', [])
        cached = state.get('rth_eight_aggregate')
        if not cached or cached[0] is not older:
            if older:
                first = datetime.fromtimestamp(older[0]['time'], ZoneInfo('America/New_York')).date()
                last = datetime.fromtimestamp(older[-1]['time'], ZoneInfo('America/New_York')).date()
                windows = session_windows(first.isoformat(), last.isoformat(), cme_regular(state['contract']))
                historical = aggregate(older, 480, windows)
            else:
                historical = []
            state['rth_eight_aggregate'] = (older, historical)
        else:
            historical = cached[1]
        combined = {bar['time']: bar for bar in historical}
        for bar in packet['bars']:
            old = combined.get(bar['time'])
            combined[bar['time']] = unknown_volume(dict(old, high=max(old['high'], bar['high']), low=min(old['low'], bar['low']), close=bar['close'])) if old else bar
        packet['bars'] = sorted(combined.values(), key=lambda bar: bar['time'])
        packet['history_loading'] = state.get('rth_eight_task') is not None
        packet['history_expanded'] = bool(state.get('rth_eight_expanded'))
        packet['history_refresh_due'] = time.monotonic() >= state.get('rth_eight_retry', 0)
        packet['history_expansion_attempted'] = bool(state.get('rth_eight_expand_retry'))
        packet['history_retry_after'] = 2 if packet['history_loading'] else max(2, state.get('rth_eight_retry', 0) - time.monotonic())
        packet['history_cached'] = bool(state.get('rth_eight_cached'))
        packet['data_notice'] = ('8h RTH · cached history; checking updates' if packet['history_cached'] and packet['history_loading'] else
                                '8h RTH · history refresh unavailable; retaining received bars' if state.get('rth_eight_refresh_failed') else
                                '8h RTH · loading earlier intraday trade history' if packet['history_loading'] else
                                '8h RTH · up to 6 months of intraday trade history' if packet['history_expanded'] else
                                '8h RTH · recent intraday trade history; earlier bars will retry')
        return packet

    def snapshot(self, conn, con_id, minutes, session="rth", fast=False, defer_history=False, expand_history=False, background=False):
        if minutes not in (1, 3, 5, 10, 15, 60, 480, 1440, 10080, 43200) or session not in ("rth", "all"):
            raise ValueError('Unsupported chart interval')
        if not conn or not conn.is_connected():
            self.stop()
            raise ValueError('Chart connection unavailable')
        from api.services.chart_contracts import contracts
        state = self.states.get(con_id)
        if expand_history and state is None:
            raise ValueError('Load the current chart before earlier history')
        contract = state['contract'] if state and state['conn'] is conn and state['client'] is conn.ib.client else contracts.resolve(conn, con_id)
        if state and (state['conn'] is not conn or state['client'] is not conn.ib.client
                      or not chart_subscription_current(conn.ib, state)):
            self.stop_state(state)
            state = None
        if state is not None:
            self.refresh_option_quotes(state)
        if state is None and len(self.states) >= self.MAX_CONTRACTS:
            idle = [item for item in self.states.values() if not self.has_subscribers(item['con_id'])]
            if not idle:
                raise ValueError('Chart contract capacity reached; close an unused chart first')
            self.stop_state(min(idle, key=lambda item: item['used']))
        self.active = state
        if expand_history and (not (minutes >= 1440 or (minutes == 480 and session == 'rth')) or state is None):
            raise ValueError('Load the current chart before earlier history')
        if defer_history and not expand_history and state is not None and minutes == 480 and session == 'rth':
            state['used'] = time.monotonic()
            conn.ib.sleep(.005)
            return self.eight_hour_snapshot(state)
        if fast and state is not None and minutes in (1,3,5,10,15,60,480) and not (minutes==480 and session=='rth'):
            # Resume quotes without historical backfill; metadata loads independently.
            state['used']=time.monotonic()
            conn.ib.sleep(.005)
            return self.packet(state,minutes,session)
        initial = state is None
        if state is None:
            now = time.monotonic()
            if now < self.next_request.get(con_id, 0) and not (background and self.initial_history.contains(conn, contract)):
                raise ValueError(self.request_errors.get(con_id, 'Chart subscription cooling down; retry shortly'))
            self.next_request = {key: value for key, value in self.next_request.items() if value > now}
            self.request_errors = {key:value for key,value in self.request_errors.items() if key in self.next_request}
            self.request_errors.pop(con_id, None)
            option_bars = contract.secType == 'OPT'
            index_bars = contract.secType == 'IND'
            streaming_history = option_bars or index_bars
            permission_errors = []
            other_history_errors = []
            def history_error(req_id, code, message, error_contract=None):
                if getattr(error_contract, 'conId', None) != con_id: return
                lowered = str(message).lower()
                if 'query cancelled' not in lowered:
                    other_history_errors.append(code)
                if any(term in lowered for term in ('no market data permission', 'not subscribed', 'subscription required')):
                    permission_errors.append(str(message))
            pending_seed = None
            independent_rth = (self.rth_reader and session == 'rth' and minutes in (1,5,15,60)
                               and rth_backfill_eligible(contract) and str(conn.account_id).startswith('U')
                               and isinstance(conn.ib.wrapper, Wrapper))
            history_deferred = False
            option_intraday = background and option_bars and minutes <= 60
            if background:
                try:
                    historical, permission_errors, other_history_errors, history_elapsed, history_requested = self.initial_history.read(conn, contract)
                except ChartHistoryPending as pending:
                    if not (option_intraday or independent_rth or
                            (minutes <= 60 and cme_regular(contract) and isinstance(conn.ib.wrapper, Wrapper))):
                        raise
                    # Even when both initial history slots are occupied, this
                    # contract can receive trades and restore its closed minutes.
                    pending_seed = pending
                    history_deferred = pending.wait is None
                    historical, history_elapsed, history_requested = [], 0, time.time()
                except HistoryDeferred:
                    if not (option_intraday or independent_rth):
                        self.next_request[con_id] = time.monotonic() + 15
                        raise
                    history_deferred = True
                    historical, history_elapsed, history_requested = [], 0, time.time()
                except ValueError as error:
                    self.next_request[con_id] = time.monotonic() + (15 if option_bars else 60)
                    self.request_errors[con_id] = str(error)
                    raise
            else:
                self.next_request[con_id] = now + 15
                event = getattr(conn.ib, 'errorEvent', None)
                if event is not None: event += history_error
                history_started = time.monotonic()
                history_requested = time.time()
                try:
                    historical = read_history_now(conn, contract, '', '2 D', '1 min', 'TRADES',
                        useRTH=False, formatDate=2, keepUpToDate=streaming_history, timeout=6 if option_bars else 15, background=False)
                finally:
                    if event is not None: event -= history_error
                history_elapsed = time.monotonic() - history_started
            bars = minute_bars(historical)
            from api.services.history_health import record as record_history_health
            history_timed_out = not other_history_errors and history_elapsed >= (6 if option_bars else 15)*0.95
            if bars:
                record_history_health(conn, con_id, 'success')
            elif history_timed_out:
                record_history_health(conn, con_id, 'timeout')
            timed_trades = isinstance(conn.ib.wrapper, Wrapper) and (
                (contract.secType == 'STK' and contract.currency == 'USD') or cme_regular(contract))
            live_only = (not bars and not permission_errors and timed_trades and
                         (pending_seed is not None or history_timed_out or (independent_rth and not other_history_errors)))
            option_without_history = option_intraday and not bars
            if not bars and not live_only and not option_without_history:
                # Failed history must not monopolize the serialized account/order lane.
                # Transient history timeouts should not impose a full minute
                # of blank chart. Keep the existing 15-second pacing floor,
                # and the longer backoff for denied or genuinely empty history.
                retry_soon = (option_bars or history_timed_out) and not permission_errors
                self.next_request[con_id] = time.monotonic() + (15 if retry_soon else 60)
                if streaming_history: conn.ib.cancelHistoricalData(historical)
                self.request_errors[con_id] = f'{"Index" if index_bars else "Option"} market data permission unavailable; verify this contract entitlement in Gateway' if permission_errors else 'No historical trades returned for this contract; check history range and market data permissions'
                raise ValueError(self.request_errors[con_id])
            self.next_request[con_id] = time.monotonic() + 15
            if option_bars:
                if option_without_history:
                    if getattr(historical, 'reqId', None) is not None:
                        conn.ib.cancelHistoricalData(historical)
                    historical = None
                try: ticker=conn.get_market_ticker(contract)
                except Exception:
                    if historical is not None:
                        conn.ib.cancelHistoricalData(historical)
                    raise
            elif index_bars:
                # A cash index publishes calculated values. IB's timestamped OHLC
                # stream also works without changing the account's quote mode.
                ticker = None
            else:
                ticker = conn.ib.reqTickByTickData(contract, 'Last', 0, False)
                try:
                    conn.ib.reqTickByTickData(contract, 'BidAsk', 0, False)
                except Exception:
                    conn.ib.cancelTickByTickData(contract, 'Last')
                    raise
            state = dict(conn=conn, client=conn.ib.client, contract=contract, ticker=ticker,
                con_id=con_id, bars=bars[-12000:], used=now, last_tick=None, received=None,
                generation=time.time_ns(), ticks=0, live_bars={}, quotes={},option_bars=option_bars,index_bars=index_bars,
                quote_requested_at=time.monotonic(),model_greeks=getattr(ticker,'modelGreeks',None))
            gap = None if streaming_history else LastTradeGap(con_id)
            def on_tick(updated):
                if self.states.get(state['con_id']) is not state or updated is not state['ticker']:
                    return
                if option_bars:
                    greeks=getattr(updated,'modelGreeks',None)
                    if greeks is not state.get('model_greeks'):
                        state['model_greeks']=greeks
                        value=positive(getattr(greeks,'impliedVol',None))
                        state['iv_quote']=(time.time(),value*100 if value and getattr(updated,'marketDataType',None)==1 else None)
                        delta=getattr(greeks,'delta',None)
                        state['delta_quote']=(state['iv_quote'][0],delta if isinstance(delta,(int,float)) and math.isfinite(delta) and -1<=delta<=1 and getattr(updated,'marketDataType',None)==1 else None)
                # Actual side-specific price or size events establish quote freshness.
                # ib_async carries the matching price on a size-only update.
                ticks_before = state['ticks']
                for quote in getattr(updated, 'ticks', []):
                    if gap is not None and quote.tickType in (4, 68):
                        price = positive(quote.price)
                        if quote.tickType == 4 and getattr(updated, 'marketDataType', None) == 1 and price is not None:
                            gap.level1_last += 1
                            if state['bars'] and price != state['bars'][-1]['close']:
                                gap.level1_different += 1
                            stamp = quote.time.timestamp()
                            if positive(getattr(quote, 'size', None)) and (
                                    state['last_tick'] is None or stamp - state['last_tick'] >= 1):
                                state['level1_last'] = (stamp, price)
                            else:
                                state.pop('level1_last', None)
                        else:
                            state.pop('level1_last', None)
                    side = {0: 'bid', 1: 'bid', 2: 'ask', 3: 'ask',
                            66: 'bid', 67: 'ask', 69: 'bid', 70: 'ask'}.get(quote.tickType)
                    if side:
                        state['quotes'][side] = (quote.time.timestamp(),
                            positive(quote.price) if (quote.tickType in (1, 2) or
                                (quote.tickType in (0, 3) and positive(getattr(quote, 'size', None)))) else None)
                trades = state.get('timed_trades')
                now_wall = time.time()
                for tick in ([] if option_bars else updated.tickByTicks):
                    if hasattr(tick, 'bidPrice'):
                        gap.bid_ask += 1
                        for side, value in [('bid', tick.bidPrice), ('ask', tick.askPrice)]:
                            state['quotes'][side] = (tick.time.timestamp(), positive(value))
                        continue
                    if not hasattr(tick, 'price'):
                        continue
                    if trades:
                        stamp = trades.wire_times.pop(id(tick), None)
                        if type(stamp) is int and updated.marketDataType == 1:
                            trades.record(stamp, tick.price, True, now_wall)
                        continue
                    timestamp = tick.time.timestamp()
                    if timestamp > now_wall + 5:
                        gap.future += 1
                        continue
                    if state['last_tick'] is not None and timestamp < state['last_tick']:
                        gap.out_of_order += 1
                        continue
                    if apply_tick(state['bars'], timestamp, tick.price):
                        unknown_volume(state['bars'][-1])
                        state.pop('level1_last', None)
                        state['last_tick'] = timestamp
                        state['received'] = time.time()
                        state['ticks'] += 1
                        # Keep tick-only extrema separately from the historical baseline.
                        minute = int(timestamp) // 60 * 60
                        live = state['live_bars'].setdefault(minute, dict(
                            time=minute, open=tick.price, high=tick.price, low=tick.price, close=tick.price))
                        if len(state['live_bars']) > 12000:
                            del state['live_bars'][min(state['live_bars'])]
                        live.update(high=max(live['high'], tick.price),
                                    low=min(live['low'], tick.price), close=tick.price)
                    elif positive(tick.price) is None or not math.isfinite(timestamp):
                        gap.invalid += 1
                    else:
                        gap.before_tail += 1
                if trades:
                    trades.wire_times.clear()
                    trades.update_subscription(now_wall)
                if gap is not None:
                    gap.observe(state['ticks'] - ticks_before)
                for listener in tuple(self.listeners):
                    listener(state)
            state['handler'] = on_tick
            self.active = state
            self.states[con_id] = state
            if ticker is not None:
                ticker.updateEvent += on_tick
            if timed_trades:
                self.observe_alert_trade_times(conn.ib.wrapper)
                def publish_trades():
                    if self.states.get(con_id) is state:
                        for listener in tuple(self.listeners):
                            listener(state)
                cache = self.stock_minute_cache if contract.secType == 'STK' else self.minute_cache
                trades = state['timed_trades'] = ChartTrades(state, publish_trades, cache)
                if self.rth_reader and str(conn.account_id).startswith('U') and rth_backfill_eligible(contract) and not permission_errors:
                    state['rth_backfill'] = RthBackfill(self.rth_reader, state,
                        lambda: self.states.get(con_id) is state and chart_subscription_current(conn.ib,state), publish_trades)
                    state['rth_history_checked'] = (bool(bars) or history_timed_out or history_deferred or
                                                    (pending_seed is None and not other_history_errors))
                    # A socket opened mid-minute cannot reconstruct that minute's opening prints.
                    state['rth_partial_minute'] = int(time.time()) // 60 * 60
                trades.remember_history(bars, history_requested)
                if live_only:
                    if pending_seed is None:
                        trades.start()
                    trades.recover_history(pending_seed.wait if pending_seed else None)
            if not streaming_history:
                # Match IB subscription IDs, not just the contract: retired
                # subscriptions can report errors after the same chart reopens.
                mapping = getattr(getattr(conn.ib, 'wrapper', None), 'ticker2ReqId', {})
                request_ids = {mapping.get(kind, {}).get(ticker): kind for kind in ('Last', 'BidAsk')} if isinstance(mapping, dict) else {}
                request_ids.pop(None, None)
                def on_tick_error(req_id, code, message, error_contract=None):
                    if (code not in (10189, 10190) or req_id not in request_ids
                            or getattr(error_contract, 'conId', con_id) != con_id
                            or self.states.get(con_id) is not state
                            or state['client'] is not conn.ib.client):
                        return
                    kind = request_ids[req_id]
                    trades = state.get('timed_trades')
                    if code == 10190:
                        # IB rejected this subscription before Last could report a backlog.
                        if kind == 'Last' and trades:
                            trades.start()
                        return
                    state.setdefault('permission_errors', {})[kind] = (
                        trades.last_primary if trades else state['last_tick'], dict(state['quotes']))
                state['tick_error_handler'] = on_tick_error
                conn.ib.errorEvent += on_tick_error
            if pending_seed is not None and not option_bars:
                # Keep optional 8h work behind the visible chart's first seed.
                def preload_after_history(task):
                    if not task.cancelled() and self.states.get(con_id) is state and not state.get('history_permission_denied'):
                        self.eight_history.schedule_preload(state)
                state['recovery_task'].add_done_callback(preload_after_history)
            elif minutes != 480 and not option_without_history:
                self.eight_history.schedule_preload(state)
            if streaming_history:
                def on_history(updated, has_new_bar):
                    if self.states.get(state['con_id']) is not state or not updated: return
                    bar=updated[-1]
                    if not isinstance(bar.date,datetime) or bar.date.tzinfo is None: return
                    stamp=int(bar.date.timestamp())
                    values=[positive(getattr(bar,k)) for k in ('open','high','low','close')]
                    if any(v is None for v in values): return
                    o,h,l,c=values
                    if not l<=min(o,c)<=max(o,c)<=h or stamp>time.time()+5: return
                    point=dict(time=stamp,open=o,high=h,low=l,close=c,**historical_volume(bar))
                    merged={b['time']:b for b in state['bars']};merged[stamp]=point
                    state['bars']=sorted(merged.values(),key=lambda b:b['time'])[-12000:]
                    state['live_bars'][stamp]=point
                    if len(state['live_bars'])>12000: del state['live_bars'][min(state['live_bars'])]
                    state['received']=time.time();state['ticks']+=1
                    # Do not turn a cached last price into a fabricated current candle.
                    if option_bars and 0<=time.time()-stamp<60 and ticker.marketDataType==1: state['last_tick']=time.time()
                    for listener in tuple(self.listeners): listener(state)
                    if option_bars:
                        self.observe_option_trade(state, point)
                if index_bars:
                    state.update(minute_history=historical, history_handler=on_history)
                    historical.updateEvent += on_history
                else:
                    from api.services.chart_option_history import attach_option_history
                    if option_without_history and permission_errors:
                        state['history_permission_denied'] = True
                    attach_option_history(self, state, historical, on_history, pending=pending_seed, requested_at=history_requested)
            asyncio.get_event_loop().call_later(30, self.expire, state)
        if not (defer_history and (minutes >= 1440 or (minutes == 480 and session == 'rth'))) and not initial and not state.get('backfilled') and not state.get('recovery_task') and not state.get('option_history_recovery') and not state.get('history_permission_denied') and time.monotonic() >= state.get('backfill_retry', 0):
            state['backfill_retry'] = time.monotonic() + 30
            history_requested = time.time()
            try:
                history = read_history_now(conn, contract, '', '5 D', '1 min', 'TRADES',
                    useRTH=False, formatDate=2, keepUpToDate=False, timeout=2 if contract.secType == 'OPT' else 5)
            except HistoryDeferred:
                history = []
            older = minute_bars(history)
            if older:
                merge_minute_history(state, older, history_requested)
                if state.get('timed_trades'):
                    state['timed_trades'].remember_history(older, history_requested)
                state['backfilled'] = True
        state['used'] = time.monotonic()
        conn.ib.sleep(0.01)  # Drain IB events on the owner thread, not an HTTP thread.
        higher_bars = None
        history_minutes = minutes
        if minutes == 480 and session == 'rth':
            # Intraday bars have session-open timestamps and trade closes. Daily
            # futures bars can contain settlement prices and are not an 8h source.
            if defer_history:
                return self.eight_hour_snapshot(state)
            if state.get('rth_eight_task') is not None:
                return self.eight_hour_packet(state)
            expanding = expand_history and not state.get('rth_eight_expanded')
            retry_key = 'rth_eight_expand_retry' if expanding else 'rth_eight_retry'
            if time.monotonic() >= state.get(retry_key, 0):
                state[retry_key] = time.monotonic() + (30 if expanding else 60)
                # Keep each owner-thread read small. Continue from the oldest
                # successful page instead of retrying one large six-month read.
                before = state.get('rth_eight_before') if expanding else None
                end = datetime.fromtimestamp(before, timezone.utc) if before else ''
                try:
                    history = read_history_now(conn, contract, end, '1 M', rth_source_size(minutes) if cme_regular(contract) else '30 mins', 'TRADES',
                        useRTH=not cme_regular(contract), formatDate=2, keepUpToDate=False, timeout=2 if contract.secType == 'OPT' else 5)
                except HistoryDeferred:
                    return self.eight_hour_packet(state)
                older = []
                for bar in history:
                    if not isinstance(bar.date, datetime) or bar.date.tzinfo is None: continue
                    values = [positive(getattr(bar, field)) for field in ('open','high','low','close')]
                    if any(value is None for value in values): continue
                    o,h,l,c = values
                    if l <= min(o,c) <= max(o,c) <= h:
                        older.append(dict(time=int(bar.date.timestamp()),open=o,high=h,low=l,close=c,**historical_volume(bar)))
                if older:
                    merged = {b['time']: b for b in state.get('rth_eight_history', [])}
                    merged.update({b['time']: b for b in older})
                    state['rth_eight_history'] = sorted(merged.values(),key=lambda b:b['time'])
                    if expanding:
                        oldest = min(b['time'] for b in older)
                        target = state.setdefault('rth_eight_target', time.time() - 183 * 86400)
                        state['rth_eight_expanded'] = oldest <= target or (before is not None and oldest >= before)
                        state['rth_eight_before'] = oldest
                        state[retry_key] = time.monotonic() + (30 if state['rth_eight_expanded'] else 2)
                        state['rth_eight_retry'] = time.monotonic() + 60
            return self.eight_hour_packet(state)
        if history_minutes >= 1440:
            cache = state.setdefault('higher', {})
            cache_key = (history_minutes, session)
            expanded = state.setdefault('higher_expanded', set())
            full = expand_history or not defer_history
            if cache_key not in cache or (expand_history and cache_key not in expanded):
                retry = state.setdefault('higher_retry', {})
                retry_key = (cache_key, full)
                if time.monotonic() >= retry.get(retry_key, 0):
                    retry[retry_key] = time.monotonic() + 30
                    duration, size = {1440: ('1 Y', '1 day'), 10080: ('5 Y', '1 week'), 43200: ('10 Y', '1 month')}[history_minutes]
                    if not full:
                        duration = {1440: '1 M', 10080: '6 M', 43200: '2 Y'}[history_minutes]
                    elif contract.secType == 'OPT' and history_minutes == 1440:
                        duration = '6 M' if expand_history else '1 M'
                    try:
                        history = read_history_now(conn, contract, '', duration, size, 'TRADES',
                            useRTH=session == 'rth', formatDate=2, keepUpToDate=True, timeout=2 if contract.secType == 'OPT' else 5,
                            background=cache_key in cache or expand_history)
                    except HistoryDeferred:
                        history = None
                    if history:
                        previous = cache.get(cache_key)
                        cache[cache_key] = history
                        if full and not (contract.secType == 'OPT' and history_minutes == 1440 and not expand_history): expanded.add(cache_key)
                        if previous is not None and previous is not history: conn.ib.cancelHistoricalData(previous)
                    elif history is not None:
                        conn.ib.cancelHistoricalData(history)
                if cache_key not in cache:
                    raise ValueError('Historical chart request cooling down; recent bars unavailable')
            higher_bars = []
            for bar in cache[cache_key]:
                day = bar.date
                if isinstance(day, str):
                    day = datetime.strptime(day, '%Y%m%d').date()
                if isinstance(day, datetime):
                    stamp = int(day.timestamp())
                elif isinstance(day, date):
                    stamp = int(datetime.combine(day, datetime.min.time(), ZoneInfo('America/New_York')).timestamp())
                else:
                    continue
                values = [positive(getattr(bar, field)) for field in ('open', 'high', 'low', 'close')]
                if any(value is None for value in values):
                    continue
                o, h, l, c = values
                if l <= min(o, c) <= max(o, c) <= h:
                    higher_bars.append(dict(time=stamp, open=o, high=h, low=l, close=c, **historical_volume(bar)))
            higher_bars = sorted({bar['time']: bar for bar in higher_bars}.values(), key=lambda bar: bar['time'])
        packet = self.packet(state, minutes, session, higher_bars)
        if minutes >= 1440:
            packet['history_expanded'] = (minutes, session) in state.get('higher_expanded', set())
        return packet

    def ensure_price_rules(self, state):
        """Load broker increments on the owner loop, independent of history reads."""
        if (state.get('index_bars') or state.get('price_rules') or state.get('rules_task') is not None
                or time.monotonic() < state.get('rules_retry', 0)):
            return
        state['rules_retry'] = time.monotonic() + 5
        async def load():
            try:
                contract, ib = state['contract'], state['conn'].ib
                details = await asyncio.wait_for(ib.reqContractDetailsAsync(contract), 3)
                detail = next(d for d in details if d.contract.conId == state['con_id'])
                exchanges = detail.validExchanges.split(',')
                rule_ids = detail.marketRuleIds.split(',')
                rule_id = int(rule_ids[exchanges.index(contract.exchange or 'SMART')])
                rules = await asyncio.wait_for(ib.reqMarketRuleAsync(rule_id), 3)
                values = [dict(low=float(r.lowEdge), increment=float(r.increment))
                          for r in rules if math.isfinite(r.lowEdge) and r.lowEdge >= 0 and positive(r.increment)]
                if self.states.get(state['con_id']) is state and values:
                    state['price_rules'] = sorted(values, key=lambda r: r['low'])
                    for listener in tuple(self.listeners):
                        listener(state)
            except Exception:
                pass  # Keep trading disabled until authoritative increments arrive.
            finally:
                state.pop('rules_task', None)
        state['rules_task'] = asyncio.get_event_loop().create_task(load())

    def packet(self, state, minutes, session, higher_bars=None, include_history=True, rth_windows=None):
        if include_history and higher_bars is None and minutes == 480 and session == 'rth' and 'rth_eight_history' in state:
            return self.eight_hour_packet(state)
        self.ensure_price_rules(state)
        contract = state['contract']
        con_id = state['con_id']
        last = state['last_tick']
        age = time.time() - last if last is not None else None
        sessions = (rth_windows if rth_windows is not None else regular_sessions(datetime.now(timezone.utc).date().isoformat(), cme_regular(contract))) if session == 'rth' else None
        in_session = last is not None and (sessions is None or any(start <= last < end for start, end in sessions))
        ticker = state['ticker']
        now = time.time()
        quotes = state['quotes']
        trades = state.get('timed_trades')
        primary_activity = trades.primary_received if trades else last
        activity = max([stamp for stamp, _ in quotes.values()] + [primary_activity or 0])
        def fresh_quote(side):
            stamp, price = quotes.get(side, (None, None))
            return price if (stamp is not None and 0 <= now - stamp < 30 and 0 <= now - activity < 10
                            and getattr(ticker, 'marketDataType', None) == 1) else None
        bid, ask = fresh_quote('bid'), fresh_quote('ask')
        valid_times = [quotes[side][0] for side, value in [('bid', bid), ('ask', ask)] if value is not None]
        quote_time = min(valid_times) if valid_times else None
        if bid is not None and ask is not None and bid > ask:
            bid = ask = None
        # Display metadata only. Never turn an entitlement error or cached
        # ticker fields into executable quotes, nor change candle freshness.
        permission_errors = state.get('permission_errors', {})
        for kind, (previous_last, previous_quotes) in list(permission_errors.items()):
            primary_last = trades.last_primary if trades else last
            recovered = (primary_last is not None and primary_last != previous_last and 0 <= now - primary_last < 10) if kind == 'Last' else (
                bid is not None and ask is not None
                and all(quotes.get(side) != previous_quotes.get(side) for side in ('bid', 'ask')))
            if recovered:
                permission_errors.pop(kind)
        message = 'Live market data permission unavailable; verify this contract entitlement in Gateway' if permission_errors else None
        if message is None and state.get('history_permission_denied'):
            message = 'Historical market data permission unavailable for this contract'
        if message is None and state.get('option_history_recovery') and not state['bars']:
            message = 'Waiting for IB option trades'
        output_bars = higher_bars
        if output_bars is None:
            bars = state['bars']
            if session == 'rth' and minutes in (1,5,15,60) and state.get('rth_history_checked') and state.get('rth_backfill'):
                bars = state['rth_backfill'].displayed(bars, now)
            cache = state.setdefault('aggregates', {})
            cache_key = (minutes, session, sessions)
            previous = cache.get(cache_key)
            if (previous and previous[0] is bars and bars and previous[1] == bars[0]['time']
                    and previous[2]):
                # Live events only mutate/append the tail. History replacement and
                # trimming invalidate this path; recompute the last aggregate bucket.
                old = previous[2]
                start = bisect_left(bars, old[-1]['time'], key=lambda bar: bar['time'])
                output_bars = old[:-1] + aggregate(bars[start:], minutes, sessions)
            else:
                output_bars = aggregate(bars, minutes, sessions)
            cache[cache_key] = (bars, bars[0]['time'] if bars else None, output_bars)
            if len(cache) > 16:
                cache.pop(next(iter(cache)))
        server_time = time.time()
        # This event may update the display during a Last gap. Keep OHLC,
        # tick freshness, bid/ask and all trading inputs on their original paths.
        level1 = state.get('level1_last')
        display_last = None
        if level1 and getattr(ticker, 'marketDataType', None) == 1:
            stamp, price = level1
            if 0 <= server_time - stamp < 3 and (sessions is None or any(
                    start <= stamp <= server_time < end for start, end in sessions)):
                display_last = dict(price=price, time=stamp, expires_at=stamp + 3)
                if state.get('timed_trades'):
                    display_last['ray_only'] = True
        # A known current bar has a scheduled close before the first Last tick.
        # Countdown eligibility is independent of quote freshness/trading eligibility.
        closes_at = bar_close_time(output_bars[-1] if output_bars else None, minutes, session, server_time, contract)
        iv_time,iv=state.get('iv_quote',(0,None))
        iv_valid=contract.secType=='OPT' and iv is not None and server_time-iv_time<30 and in_session and getattr(ticker,'marketDataType',None)==1
        delta_time,delta=state.get('delta_quote',(0,None))
        delta_valid=contract.secType=='OPT' and delta is not None and server_time-delta_time<30 and in_session and getattr(ticker,'marketDataType',None)==1
        cc_capacity = None
        if contract.secType == 'OPT' and contract.right == 'C':
            cc_capacity = 0
            try:
                from api.services.paper_chart import unreserved_stock_shares
                conn = state['conn']
                if (contract.currency == 'USD' and contract.multiplier == '100'
                        and contract.tradingClass == contract.symbol
                        and conn.account_id in conn.ib.managedAccounts()):
                    cc_capacity = math.floor(unreserved_stock_shares(conn, conn.account_id, contract, cached=True) / 100)
            except (ValueError, TypeError, AttributeError):
                pass
        # Display-only cached values may predate chart attachment. Never promote
        # them to executable quotes or manufacture freshness from ticker activity.
        display_quote = None
        if contract.secType == 'OPT':
            cached_bid, cached_ask = positive(getattr(ticker, 'bid', None)), positive(getattr(ticker, 'ask', None))
            if cached_bid is not None and cached_ask is not None and cached_bid <= cached_ask:
                display_quote = dict(bid=cached_bid, ask=cached_ask)
        data_notice = None
        previous_close = positive(getattr(ticker, 'close', None)) if getattr(ticker, 'marketDataType', None) in (1, 2) else None
        source = state.get('trade_source', 'IB Last tick-by-tick')
        if state.get('index_bars'):
            source = 'IB index historical updates'
            data_notice = 'IB index bars'
            if state['bars']:
                as_of = datetime.fromtimestamp(state['bars'][-1]['time'], ZoneInfo('America/New_York'))
                reference = state.get('title_daily_close')
                if reference and reference['day'] == as_of.date():
                    previous_close = reference['close']
                data_notice += as_of.strftime(' · last minute %b %d %H:%M %Z')
        elif state.get('option_bars'):
            source = 'IB option historical updates'
            data_notice = option_data_notice(getattr(ticker, 'marketDataType', None), output_bars, server_time,
                                             in_session and age is not None and age < 10, minutes * 60)
        return dict(delta=delta if delta_valid else None,delta_expires_at=delta_time+30 if delta_valid else None,option_display_quote=display_quote,covered_call_capacity=cc_capacity,option_right=getattr(contract, 'right', ''),iv_percent=iv if iv_valid else None,iv_expires_at=iv_time+30 if iv_valid else None,data_notice=data_notice,
            con_id=con_id, symbol=contract.symbol, message=message,
            # Display-only quote metadata; independent of chart interval/session.
            display_last=display_last, last_price=positive(state['bars'][-1]['close']) if state['bars'] else None,
            previous_close=previous_close,
            display_symbol=(f"{contract.symbol} {contract.lastTradeDateOrContractMonth} {contract.strike:g} {'CALL' if contract.right == 'C' else 'PUT'}" if contract.secType == 'OPT' else getattr(contract, 'localSymbol', '') or contract.symbol),
            security_type=contract.secType, local_symbol=getattr(contract, "localSymbol", "") or contract.symbol,
            exchange=getattr(contract, "primaryExchange", "") or getattr(contract, "exchange", ""),
            multiplier=positive(getattr(contract, "multiplier", 1)) or 1, interval=minutes,
            server_time=server_time, bar_closes_at=closes_at, price_rules=state.get('price_rules', []),
            bars=output_bars, session=session, rth_close_minutes=975 if cme_regular(contract) else 960, generation=str(state['generation']),
            bid=bid, ask=ask, quote_time=quote_time,
            quote_expires_at=min(quote_time + 30, activity + 10) if quote_time is not None else None,
            source=source, status='live' if in_session and age is not None and age < 10 and (not state.get('option_bars') or ticker.marketDataType==1) else 'waiting',
            last_tick=last, received_at=state['received'], tick_count=state['ticks'],
            historical=(higher_bars is not None or not trades or trades.seed != -math.inf), transport='HTTP batches, about 250ms plus request time', currency='USD')


stock_chart = StockChart()
