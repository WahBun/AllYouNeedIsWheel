// Exercise the packaged chart at phone width. All broker messages stay in memory.
const { chromium } = require('playwright');
const fs = require('node:fs'), path = require('node:path'), assert = require('node:assert/strict');
(async () => {
  const b = await chromium.launch();
  try {
    const page = await b.newPage({viewport: {width: 393, height: 750}});
    const root = path.resolve('ios/Wheel/ChartAssets'), read = name => fs.readFileSync(path.join(root,name),'utf8');
    await page.route('http://chart.test/**', r=>r.fulfill({contentType:'text/html',body:read('stock-chart.html').replace('/*LIBRARY*/', () => read('lightweight-charts.standalone.production.js'))}));
    await page.goto('http://chart.test/chart');
    await page.evaluate(() => {
      window.sent=[]; window.webkit={messageHandlers:{paperAction:{postMessage:x=>sent.push(x)}}};
      receive({con_id:7,generation:'demo',interval:5,account_epoch:'e',session:'all',bars:[{time:1000,open:100,high:110,low:90,close:100}]});
      const row = {order_id:1,quantity:2,price:100,filled:0,status:'Submitted',role:'entry',tif:'DAY'};
      window.cfg={con_id:7,entry:100,quantity:2,display:{nativeCompact:true,terminalSingleChart:true,rightClickTrading:true},
        priceRules:[{low:0,increment:.25}],paper:{webEntryDrag:true,enabled:true,known:true,active:true,entry_editable:true,
          entry:100,quantity:2,side:1,order_ref:'owned',web_account_epoch:'e',orders:[row],edit_snapshot:[row],
          original_entry:{order_id:1,client_id:71,perm_id:91,expected:{quantity:2,price:100,tif:'DAY'}}}};
      configure(cfg);
    });
    async function drag(change) {
      await page.evaluate(()=>{suppressOrderClickUntil=0;setSide(1);configure(cfg);window.sent=[];});
      await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
      const r=await page.locator('#order-type').boundingBox(), x=r.x+r.width/2, y=r.y+r.height/2;
      await page.mouse.move(x,y);await page.mouse.down();await page.mouse.move(x,y-12);
      assert.equal(await page.evaluate(()=>dragging),'entry');
      if(change) await page.evaluate(change);
      await page.mouse.move(x,y-25);await page.mouse.up();
      return page.evaluate(()=>sent.slice());
    }
    const first=await drag(()=>configure(cfg));
    assert.deepEqual(first.map(x=>x.action), ['edit_entry']);assert.ok(first[0].price>100);assert.equal(first[0].original_entry.perm_id,91);
    assert.deepEqual(await drag(()=>configure({...cfg,paper:{...cfg.paper,original_entry:undefined}})),[]);
    assert.deepEqual(await drag(()=>configure({...cfg,paper:{...cfg.paper,orders:[{...cfg.paper.orders[0],filled:1}]}})),[]);
    assert.deepEqual(await drag(()=>configure({...cfg,paper:{...cfg.paper,web_account_epoch:'other'}})),[]);
    await page.evaluate(()=>{configure(cfg);suppressOrderClickUntil=0;});
    async function quantity(n){
      await page.locator('#preview-order-quantity').click();
      const popup=page.locator('#order-quantity-popup');
      await popup.getByRole('button',{name:String(n),exact:true}).click();
      await popup.getByRole('button',{name:'Done',exact:true}).click();
    }
    await quantity(3);assert.deepEqual(await page.evaluate(()=>sent.map(x=>[x.quantity,x.original_entry?.perm_id])),[[3,91]]);
    await page.evaluate(()=>{sent=[];configure({...cfg,display:{...cfg.display,rightClickTrading:false}});});
    await quantity(4);assert.equal(await page.evaluate(()=>sent.length),0);
    await page.locator('#discard-quantity').click();assert.equal(await page.evaluate(()=>sent.length),0);
    await quantity(4);
    await page.evaluate(()=>configure({...cfg,display:{...cfg.display,rightClickTrading:false},paper:{...cfg.paper,
      edit_snapshot:cfg.paper.edit_snapshot.map(r=>Object.fromEntries(Object.entries(r).reverse()))}}));
    await page.locator('#confirm-quantity').click();assert.deepEqual(await page.evaluate(()=>sent.map(x=>x.quantity)),[4]);
    await page.evaluate(()=>{sent=[];configure({...cfg,display:{...cfg.display,tradingLocked:true}});paperAction({action:'edit_entry',price:101});});
    assert.equal(await page.evaluate(()=>sent.length),0);
    await page.addScriptTag({path:path.join(root,'chart-drawings.js')});await page.addScriptTag({path:path.join(root,'chart-add-orders.js')});
    await page.evaluate(()=>{
      window.external={...cfg,paper:{enabled:true,known:true,broker_pending_orders:[
        {order_id:2,perm_id:92,client_id:99,price:99,limit_price:98.75,quantity:2,action:'SELL',order_type:'STP LMT',status:'Submitted'}]}};
      configure(external);
    });
    const labels=page.locator('.broker-order-label');assert.equal(await labels.count(),2);
    assert.match((await labels.allTextContents()).join(' '),/LMT · SELL 2 @ 98.75/);assert.equal(await labels.locator('button').count(),0);
    await page.evaluate(()=>configure({...external,display:{}}));assert.equal(await labels.count(),1);
    console.log('PASS phone-only read-only external stop and limit, phone entry drag, changed fill/account, original order quantity, One-click, Confirm, Discard and lock');
  } finally {await b.close();}
})().catch(e=>{console.error(e);process.exit(1)});
