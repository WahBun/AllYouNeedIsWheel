// Offline MES reopen. All four panes share a short snapshot and stale disk history.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const {start} = require('./market-feed/harness.cjs');

const intervals = [1, 15, 60, 5];
const open = day => Date.parse(day + 'T14:30:00Z') / 1000;
const serverTime = open('2026-12-03') + 8 * 60 + 30;
function session(day, minutes, duration) {
  return Array.from({length: Math.ceil(duration / minutes)}, (_, i) => ({
    time: open(day) + i * minutes * 60, open: 100, high: 102, low: 99, close: 101,
  }));
}
function history(minutes) {
  const saved = session('2026-11-25', minutes, 13);
  const recent = ['2026-11-30', '2026-12-01', '2026-12-02'].flatMap(day => session(day, minutes, 405));
  recent.push(...session('2026-12-03', minutes, 9));
  const live = {...recent.at(-1), close: 102};
  return {saved, recent, short: [...saved, live], complete: [...saved, ...recent.slice(0, -1), live]};
}

(async () => {
  const host = await start(), browser = await chromium.launch();
  let release;
  const held = new Promise(resolve => {release = resolve});
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
    page.setDefaultTimeout(15000);
    const reads = [], errors = [];
    let minuteSeedReady = false;
    page.on('pageerror', e => errors.push(e.message));
    await page.addInitScript(intervals => localStorage.setItem('wheel.chart-layout', JSON.stringify({
      count: 4, active: 3, syncVersion: 1,
      panes: intervals.map(interval => ({cid: 7, interval, session: 'rth'})),
    })), intervals);
    await page.route('**/*', async route => {
      const req = route.request(), u = new URL(req.url());
      if (u.origin !== host.url) return route.abort();
      assert.equal(req.method(), 'GET');
      if (u.pathname.includes('stock-chart-stream')) return route.abort();
      const interval = Number(u.searchParams.get('interval'));
      if (u.pathname.includes('stock-chart-history')) {
        const recent = u.searchParams.has('recent'), before = Number(u.searchParams.get('before'));
        reads.push({interval, recent, before});
        await held;
        const bars = recent ? history(interval).recent.filter(b => b.time < before) : [];
        return route.fulfill({json: {account_epoch: 'mock-epoch', bars}}).catch(() => {});
      }
      if (/\/stock-chart(?:-latest)?\/7$/.test(u.pathname)) {
        const data = history(interval);
        return route.fulfill({json: {con_id: 7, account_epoch: 'mock-epoch', generation: 'cold', interval,
          session: 'rth', security_type: 'FUT', symbol: 'MES', exchange: 'CME', server_time: serverTime,
          bars: interval === 1 && minuteSeedReady ? data.complete : data.short}});
      }
      return route.continue();
    });
    await page.goto(host.url + '/superchart?con_id=7&session=rth');
    const panes = new Map();
    for (const interval of intervals) {
      const el = await page.waitForFunction(interval => [...document.querySelectorAll('#chart-grid iframe')]
        .find(f => f.contentDocument?.querySelector('#chart-title')?.textContent.includes(' · ' + (interval === 60 ? '1h' : interval) + ' · ')), interval);
      panes.set(interval, await el.asElement().contentFrame());
    }
    const main = panes.get(5);
    const candles = frame => frame.evaluate(() => previous.map(({time, open, high, low, close}) => ({time, open, high, low, close})));
    const latestX = () => main.evaluate(() => chart.timeScale().timeToCoordinate(previous.at(-1).time));
    const initialX = await latestX();
    for (let i = 0; i < 200 && reads.length < 3; i++) await page.waitForTimeout(25);
    assert.deepEqual(reads.map(r => r.interval).sort((a, b) => a - b), [5, 15, 60]);
    assert.ok(reads.every(r => r.recent && r.before >= open('2026-12-03')),
      'All three existing recent reads must cover the missing sessions');
    for (const [interval, frame] of panes) assert.deepEqual(await candles(frame), history(interval).short);
    minuteSeedReady = true; // The passive 1m pane receives the regular backend minute recovery.
    release();
    for (const [interval, frame] of panes) {
      const expected = history(interval).complete;
      await frame.waitForFunction(n => previous.length === n, expected.length, {timeout: 15000});
      assert.deepEqual(await candles(frame), expected, 'Complete bars and live tail at interval ' + interval);
    }
    assert.ok(Math.abs(await latestX() - initialX) < 1, 'Backfill must preserve the latest candle position');
    assert.equal(reads.length, 3, 'Filling the gap must not add requests');
    await main.evaluate(() => {
      document.querySelector('#chart').dispatchEvent(new WheelEvent('wheel', {bubbles: true}));
      chart.timeScale().setVisibleLogicalRange({from: 0, to: 50});
    });
    for (let i = 0; i < 100 && reads.length === 3; i++) await page.waitForTimeout(25);
    assert.deepEqual(reads.slice(3), [{interval: 5, recent: false, before: open('2026-11-25')}]);
    assert.deepEqual(errors, []);
    assert.equal(host.metrics.posts, 0);
    console.log('PASS stale MES RTH reopen: four intervals, three recent reads, unchanged live tail, stable viewport and manual paging');
  } finally {release(); await browser.close(); await host.close();}
})().catch(e => {console.error(e); process.exitCode = 1});
