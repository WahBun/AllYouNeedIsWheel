const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const {start} = require('./market-feed/harness.cjs');

const sessions = ['2026-11-25','2026-11-27','2026-11-30','2026-12-01','2026-12-02','2026-12-03'];
const missing = sessions.slice(1,4);
const date = bar => new Date(bar.time*1000).toISOString().slice(0,10);
const afterClose = Date.parse('2026-12-04T03:00Z')/1000;
const source = new Map([1,5,15,60].map(interval => [interval,sessions.flatMap((day,d) => {
  const start = Date.parse(day+'T14:30Z')/1000;
  return Array.from({length:Math.ceil((d===1?210:390)/interval)}, (_,i) =>
    ({time:start+i*interval*60,open:100+d,high:102+d,low:99+d,close:101+d}));
})]));
const hourly = source.get(60);

(async () => {
  const host = await start(), browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.addInitScript(() => {
      window.EventSource = undefined;
      localStorage.setItem('wheel.chart-layout', JSON.stringify({count:4,active:3,syncVersion:1,
        links:{symbol:true},panes:[1,15,60,5].map(interval=>({cid:7,interval,session:'rth'}))}));
    });
    let recentReads=0;
    await page.route(/\/stock-chart(?:-latest)?\/7\?/, async route => {
      const interval = Number(new URL(route.request().url()).searchParams.get('interval'));
      const bars = interval===60 ? hourly.filter(b=>!missing.includes(date(b))) : source.get(interval);
      await route.fulfill({json:{con_id:7,symbol:'QQQ',currency:'USD',security_type:'STK',session:'rth',
        interval,generation:'replay',account_epoch:'mock-epoch',server_time:afterClose,bars}});
    });
    await page.route('**/stock-chart-history/7?**', async route => {
      const query=new URL(route.request().url()).searchParams;
      if (query.get('interval')==='60' && query.has('recent')) {
        recentReads++;
        await route.fulfill({json:{bars:hourly.filter(b=>date(b)>=missing[0] && b.time<Number(query.get('before')))}});
      } else await route.fulfill({json:{bars:[]}});
    });
    await page.goto(host.url+'/superchart?con_id=7&session=rth');
    const hourlyElement = (await page.waitForFunction(()=>[...document.querySelectorAll('#chart-grid iframe')]
      .find(f=>f.title==='Chart 3' && f.contentDocument.querySelector('#chart-title')?.textContent.includes('1h')))).asElement();
    const frame = await hourlyElement.contentFrame();
    await frame.waitForFunction(n=>previous.length===n,hourly.length,{timeout:10000});
    const assertHours = async()=>assert.deepEqual(await frame.evaluate(()=>previous.map(b=>b.time)),hourly.map(b=>b.time));
    await assertHours();
    for (const maximized of [true,false]) {
      await frame.locator('[data-pane-maximize]').evaluate(button=>button.click());
      await page.waitForSelector(maximized?'#chart-grid.pane-maximized':'#chart-grid:not(.pane-maximized)');
      await assertHours();
    }
    for (const interval of [5,15]) {
      const times = await page.evaluate(interval=>[...document.querySelectorAll('#chart-grid iframe')]
        .map(f=>f.contentWindow).find(w=>w.eval('countdownPacket.interval')===interval).eval('previous.map(b=>b.time)'),interval);
      assert.deepEqual(times,source.get(interval).map(b=>b.time));
    }
    assert.ok(recentReads>=1);
    assert.equal(host.metrics.posts,0);
    console.log('PASS four-pane stock RTH hour gaps, early close, maximize and restore, unchanged 5m and 15m');
  } finally {await browser.close();await host.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
