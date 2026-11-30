const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const {start} = require('./market-feed/harness.cjs');

const bars = [20, 23, 24, 25, 27, 30].flatMap(day =>
  Array.from({length: day === 27 ? 4 : 7}, (_, hour) => ({
    time: Date.UTC(2026, 10, day, 14 + hour, 30) / 1000,
    open: 100, high: 104, low: 96, close: 101,
  })));
const snapshot = bars.slice(-14);
const first = bars[5].time;
const gap = Date.UTC(2026, 10, 26, 18) / 1000;
const points = [{time: gap, price: 103}, {time: first, price: 97}];
const drawings = [points, [...points].reverse()].map((p, i) => ({
  id: 'box-' + i, type: 'rect', visibleInterval: 60, width: 1, p,
}));
drawings.push({id: 'older', type: 'rect', visibleInterval: 60,
  p: [{time: bars[1].time, price: 102}, {time: first, price: 98}]});

async function replay(browser, host, seed) {
  const page = await browser.newPage({viewport: {width: 1440, height: 940}});
  page.setDefaultTimeout(10000);
  const failures = [], requests = [];
  const needsOlderPage = !seed.some(b => b.time <= first);
  let release;
  const hold = new Promise(resolve => {release = resolve});
  try {
    page.on('pageerror', e => failures.push(e.message));
    await page.addInitScript(() => localStorage.setItem('wheel.chart-layout', JSON.stringify({
      count: 4, active: 3, syncVersion: 1, links: {symbol: true},
      panes: [1, 15, 60, 5].map(interval => ({cid: 7, interval, session: 'rth'})),
    })));
    await page.route('**/api/chart-drawings/*', route => {
      assert.equal(route.request().method(), 'GET');
      return route.fulfill({json: {con_id: 7, revision: 1, drawings}});
    });
    await page.route(/\/stock-chart(?:-latest)?\/7\?/, async route => {
      const u = new URL(route.request().url());
      if (u.searchParams.get('interval') !== '60') return route.continue();
      await route.fulfill({json: {con_id: 7, generation: 'fixture', account_epoch: 'mock-epoch',
        security_type: 'STK', symbol: 'QQQ', interval: 60, session: 'rth', bars: snapshot}});
    });
    await page.route('**/stock-chart-history/7?**', async route => {
      const u = new URL(route.request().url());
      if (u.searchParams.get('interval') !== '60') return route.continue();
      const recent = u.searchParams.has('recent');
      requests.push({recent, before: Number(u.searchParams.get('before'))});
      if (!recent) await hold;
      await route.fulfill({json: {bars: recent ? seed : bars}});
    });
    await page.goto(host.url + '/superchart?con_id=7&session=rth');
    const hourly = await page.waitForFunction(() => [...document.querySelectorAll('#chart-grid iframe')]
      .find(f => f.contentDocument.querySelector('#chart-title')?.textContent.split(' · ')[1] === '1h'));
    const frame = await hourly.asElement().contentFrame();
    const box = frame.locator('[data-drawing="box-0"]');
    await box.waitFor({state: 'attached'});
    const geometry = () => frame.evaluate(() => {
      const box = id => document.querySelector('[data-drawing="' + id + '"] > [fill]:not([fill="none"])')?.getBBox();
      return {left: box('box-0')?.x, reversed: box('box-1')?.x, width: box('box-0')?.width,
        oldest: timeToScreenCoordinate(previous[0].time), firstTime: previous[0].time,
        older: !!box('older')};
    });
    if (needsOlderPage) {
      const cold = await geometry();
      assert.ok(cold.oldest > 50, 'Fixture must expose empty space left of the candles');
      assert.ok(Math.abs(cold.left - cold.oldest) < 1, 'Rectangle extended into missing history: ' + JSON.stringify(cold));
      assert.equal(cold.reversed, cold.left);
      assert.equal(cold.older, false);
      await box.dispatchEvent('click');
      await frame.waitForFunction(() => document.querySelectorAll('[data-drawing="box-0"] [data-handle]').length === 3);
      // Node observes the request when it starts even while its response is held.
      await assertEventually(() => requests.some(r => !r.recent));
      release();
    }
    await frame.waitForFunction(t => previous[0].time === t, bars[0].time);
    await frame.waitForFunction(() => document.querySelector('[data-drawing="older"] rect'));
    const warm = await geometry();
    const expected = await frame.evaluate(({first, gap}) => {
      const hi = previous.findIndex(b => b.time > gap);
      const a = previous[hi - 1].time, b = previous[hi].time;
      const x = timeToScreenCoordinate;
      return {left: x(first), right: x(a) + (x(b) - x(a)) * (gap - a) / (b - a)};
    }, {first, gap});
    assert.ok(Math.abs(warm.left - expected.left) < 1);
    assert.ok(Math.abs(warm.left + warm.width - expected.right) < 1);
    assert.equal(warm.reversed, warm.left);
    if (needsOlderPage) {
      assert.equal(await box.locator('[data-handle]').count(), 8);
      assert.equal(requests.filter(r => !r.recent).length, 1);
    } else assert.equal(requests.filter(r => !r.recent).length, 0);
    assert.deepEqual(failures, []);
  } finally {
    release();
    await page.close();
  }
}

async function assertEventually(predicate) {
  for (let i = 0; i < 150 && !predicate(); i++) await new Promise(r => setTimeout(r, 50));
  assert.ok(predicate(), 'Expected automatic hourly history read');
}

(async () => {
  const host = await start({history: 6000}), browser = await chromium.launch();
  try {
    for (const seed of [[], bars.slice(-16, -14), bars]) await replay(browser, host, seed);
    assert.equal(host.metrics.posts, 0);
    console.log('PASS four-pane hourly rectangle: empty, short and complete seed, both anchor orders, gap interpolation, handles and no writes');
  } finally {await browser.close(); await host.close();}
})().catch(e => {console.error(e); process.exitCode = 1});
