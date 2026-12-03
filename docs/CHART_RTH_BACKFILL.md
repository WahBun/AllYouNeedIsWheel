# Intraday chart history recovery

The original web Superchart can fill missing, completed regular-session minutes for QQQ and individually qualified MES and MNQ futures. It uses the normal 1, 5, 15 and 60 minute chart routes. The exchange-timestamped Gateway trade stream still builds the developing bar. The independent history reader cannot produce ticks, quote timestamps, exchange volume, order state, notifications or synthetic missing prices.

## Runtime requirements

The feature is off by default. Wheel needs its own access to an already authenticated, separately entitled IBKR Web API at a trusted HTTPS loopback origin. The data connection must coexist with the trading Gateway. Access through an interactive assistant connector alone does not provide that session to Wheel. Do not start a competing login on the trading username. The reader neither authenticates nor extends the life of a session.

Set `WHEEL_IBKR_HISTORY_ORIGIN` to that origin. Its optional `WHEEL_IBKR_HISTORY_CA` must point to the CA certificate trusted for that origin. TLS and hostname verification remain enabled. There are no browser credentials, account changes or order routes. Only the two [IBKR read endpoints](https://www.interactivebrokers.com/docs/web-api/api-reference/trading/trading-market-data/get-md-history) for the selected account and Last history are used. The selected account must match the Live Gateway before and after the history read. A failed or expired session leaves available native bars intact.

The four panes share a history read per contract. Healthy native history does not cause an external request. Incomplete history, an empty response, a timeout or native pacing can trigger recovery. Stock minutes use regular hours. CME minutes use exchange trades clipped to Wheel's RTH calendar, including early closes. For an incompletely observed opening minute of a subscription, the independently sourced closed bar can replace that partial bar. Native settled bars take precedence. Missing source minutes remain absent. The separate read neither writes to broker history caches nor changes positions, alerts, the trading lock or order-editing eligibility.

## Preview acceptance

Use a separate, local, read-only preview of the original page. Exercise both a short native history response and a timed-out one. Supply three independent reference files with `id`, `symbol`, `source` set to `Last`, epoch-seconds `asof`, and same-session `rows` of `[time, open, high, low, close]` starting at 09:30 New York. The reference files are verification inputs only. There is no runtime path that imports them.

Run `node tests/chart/live-rth-continuity.cjs <loopback-origin> <qqq.json> <mes.json> <mnq.json>` during the session. In a fresh browser it checks all twelve panes, every reference bar whose interval has closed, minute continuity and the next automatic rollover. The check aborts cross-origin requests and any HTTP write. For deployment acceptance the preview must also retrieve these bars from a real, independently authenticated Web API without assistance while the original Gateway trade stream stays live.
