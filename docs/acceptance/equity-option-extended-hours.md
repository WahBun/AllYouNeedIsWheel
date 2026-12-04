# Paper acceptance for extended-hours equity options

This draft covers standard US single-stock and ETF options. Start with one NVDA contract in Paper. PR #243 covers stock and ETF shares and has its own rollout.

## Exchange-eligible contracts

The [candidate table](equity-option-session-candidates.csv) records all 24 single-stock and five ETF underlyings eligible for C1 premarket trading in the November 28, 2026 reference file. The 24 stocks also qualify for Curb. The five ETFs (GLD, IWM, QQQ, SPY and XLF) have no separate C1 Curb session. Each row tracks IBKR Paper routing, fills and order management independently. The NVDA premarket routing and order-management results are recorded below. The other 28 candidates await their own Paper checks.

To refresh the table, download **Underlying (CSV) → Cboe Options**. Select standard Equity and ETF rows with either **GTH Eligible** or **Curb Eligible** set to Yes, preserving both flags separately. Exclude the exchange test symbols NTEST, PTEST and ZBZX. Index options follow their own schedule. Use the current reference file when preparing a test. TQQQ, TSLL, QQQM, QLD and UPRO have both flags set to No in this snapshot. [Cboe reference data](https://www.cboe.com/markets/us/options/market-statistics/reference-data) · [Eligibility field definitions](https://www.cboe.com/document/tech-spec/content/technical-specifications/equity-options-extended-trading-hours-faq/designated-option-symbol-listoption-classes-for-gth)

## Order timing on this branch

| Entry point | Offline result |
| --- | --- |
| Superchart standalone NVDA limit entry | DAY and RTH Only are the defaults. A verified Paper NVDA standalone limit also offers Extended Hours independently of DAY/GTC. |
| iPhone Trade → Orders, new covered call or cash-secured put | Each contract defaults to DAY. Trade keeps a selected GTC through quote refresh and staging. Orders can save a different TIF before submission. Orders displays the staged trading hours and Execute uses the saved TIF. Only eligible, explicitly selected Paper entries set `outsideRth=True`. |

The staged-order check exercises the service and its real order builder behind the native screen. Changing the TIF of an **already working** chart order uses another path. Preserve those edits when adding a session choice. Older drafts keep regular hours. Extended drafts require the client to confirm the stored session before execution.

## Broker session check

On a regular trading day C1 offers a 07:30–09:25 New York premarket session for the listed classes. The first planned opportunity is Monday, November 30, 2026, 20:30–22:25 Shanghai time. For Curb-eligible classes, the full-day Curb window is 16:00–16:15 New York time. For the five ETFs this window falls within regular option hours. Check the trading calendar and the selected series for each run. C1 accepts limit orders in these extended sessions. [Cboe launch notice](https://www.cboe.com/notices/content/?id=62164) · [Cboe session FAQ](https://www.cboe.com/document/tech-spec/document/technical-specifications/equity-options-extended-trading-hours-faq/) · [Holiday calendar](https://www.cboe.com/about/hours/us-options/)

1. Qualify one exact option on the Paper connection and record its expiry, strike, right, conId, requested route, trading and liquid hours with their time zone. Confirm a current two-sided option quote in the intended session. Listing, a stock quote or the contract schedule alone cannot establish eligibility for this account and route.
2. For a broker write, get approval covering the Paper contract, side, quantity, initial and amended limit, and cancellation. Use a contract without an existing Paper position or working order. From the Paper API, submit one standalone SMART limit with the approved terms, GTC and `outsideRth=True`. Record the request time and the matching broker `openOrder` echo, status, warnings and any execution time. Keep account and order identifiers private. IBKR documents warning 2109 when a destination or order type ignores the flag. [IBKR error codes](https://www.interactivebrokers.com/docs/tws-api/doc/error/codes)
3. If the original order is still working and its identity and remaining quantity match, amend its limit once. Re-read the acknowledged limit, TIF and outside-hours flag on that same order. Cancel any unfilled remainder before the session ends and read the terminal state. On a timeout or disconnect, reconcile open orders and executions before further action. If filled, record that outcome and leave the resulting Paper position for the operator.
4. Record the verdict separately for routing, execution and order management. An echoed flag and `Submitted` show acknowledgement. An execution timestamp inside the target session demonstrates a **Paper** fill. If Paper only queues the order, record execution as unverified. A rejection or ignored flag leaves the route unverified for this feature. Confirm availability with IBKR before offering an inconclusive route. [IBKR Outside RTH setting](https://www.interactivebrokers.com/support/faq/content/27271538)

Update only the candidate and session covered by the observed broker evidence. Include the test date, route and redacted contract terms alongside any recorded result.

## Wheel acceptance after broker verification

Exercise both the web chart ticket and native iPhone Trade → Orders. For each verified route, check a new standalone limit with and without the opt-in, and both DAY and GTC. Read the working order from the other client. A price, quantity or TIF-only edit must preserve the broker-confirmed session and concurrent changes to untouched fields. Cancel only the remaining quantity on the same order. Include an ineligible option such as TSLL as a regular-hours control, and an existing order created before the change. Repeat broker writes only within the approved Paper scope.

## November 30, 2026 · NVDA premarket result

Paper SMART NVDA January 15, 2027 150 Call (conId 728892958, standard USD ×100). Times below are New York time.

- At 07:30 the direct Paper API acknowledged a one-contract GTC buy at 10.20 with outside-hours enabled, an amendment to 10.21 and cancellation. There was no fill.
- At 09:00:35 the isolated Wheel web Superchart submitted a new one-contract buy limit at the displayed bid of 11.55 with GTC and Extended Hours selected. An independent Paper read confirmed Submitted, SMART and the outside-hours flag.
- At 09:02:17 the iPhone simulator rendered the real order in Orders and exercised the order-management method used by Save changes to amend the limit to 11.56. IB returned the same permanent ID, quantity, GTC and outside-hours flag.
- At 09:02:33 the web chart canceled the remaining contract. Completed orders reported Cancelled. Independent open-order, execution and position queries confirmed zero working quantity, zero fills and a flat position for this series.

The simulator used a test-only transport to reach the isolated Pro backend. This verifies the native order-management path. A physical iPhone tap-through, a premarket fill, Curb execution and Live routing remain unverified.
