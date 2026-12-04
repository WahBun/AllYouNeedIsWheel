// Run against an isolated replica of the normal /superchart routes during RTH.
// Reference files contain independently captured Last bars. Never open a Mini URL.
const {chromium} = require('playwright');
const fs = require('node:fs');
const assert = require('node:assert/strict');

async function run() {
  const [origin, ...files] = process.argv.slice(2);
  assert.ok(origin && files.length === 3, 'Supply a local preview origin and three reference JSON files');
  const base = new URL(origin);
  assert.ok(['localhost','127.0.0.1','[::1]'].includes(base.hostname) && !base.username && !base.password);
  const refs = files.map(file => JSON.parse(fs.readFileSync(file, 'utf8')));
  assert.deepEqual(refs.map(ref=>ref.symbol.replace(/[HMUZ]\d{1,2}$/, '')).sort(), ['MES','MNQ','QQQ']);
  const subjects = refs.map(ref => {
    assert.ok(Number.isInteger(ref.id) && ref.id > 0 && ref.source === 'Last');
    const closed = ref.rows.filter(r=>r[0]+60 <= ref.asof);
    assert.ok(closed.length >= 2);
    const first = closed[0][0];
    assert.equal(new Date(first*1000).toLocaleTimeString('en-GB',{timeZone:'America/New_York'}), '09:30:00');
    assert.ok(closed.every((r,i)=>r[0]===first+i*60), 'Independent reference contains a gap');
    return {ref,closed,first,bySpan:new Map(),minutes:new Set()};
  });
  const browser = await chromium.launch({...(process.env.WHEEL_CHROME_CHANNEL && {channel:process.env.WHEEL_CHROME_CHANNEL})});
  try {
    const ctx = await browser.newContext({viewport:{width:1450,height:900}}), forbidden=[];
    await ctx.route('**/*', route=>{
      const req=route.request();
      if (new URL(req.url()).origin!==base.origin || req.method()!=='GET') {
        forbidden.push(req.method()); return route.abort();
      }
      return route.continue();
    });
    await ctx.addInitScript(()=>localStorage.setItem('wheel.chart-layout',JSON.stringify({
      count:4,active:0,syncVersion:1,links:{symbol:true,session:true}
    })));
    for (const s of subjects) {
      s.page=await ctx.newPage();
      await s.page.goto(base.origin+'/superchart?session=rth&con_id='+s.ref.id,{waitUntil:'domcontentloaded'});
    }
    const deadline=Date.now()+180000;
    while(subjects.some(s=>!s.passed) && Date.now()<deadline) {
      await new Promise(resolve=>setTimeout(resolve,800));
      for(const s of subjects.filter(s=>!s.passed)) {
        const panes=await s.page.evaluate(()=>[...document.querySelectorAll('#chart-grid iframe')].map(f=>{
          try { return f.contentWindow.eval("({id:countdownPacket.con_id,n:countdownPacket.interval,ts:countdownPacket.last_tick,canvas:!!document.querySelector('canvas'),rows:previous.map(b=>[b.time,b.open,b.high,b.low,b.close])})"); }
          catch { return null; }
        }));
        if (panes.length!==4 || panes.some(p=>!p?.canvas || p.id!==s.ref.id || !p.rows.length)) continue;
        assert.deepEqual(panes.map(p=>p.n).sort((a,b)=>a-b),[1,5,15,60]);
        const one=panes.find(p=>p.n===1), seq=one.rows.filter(r=>r[0]>=s.first);
        const tickMinute=Math.floor(one.ts/60)*60;
        if (!one.ts || Math.abs(Date.now()/1000-one.ts)>10 || seq.at(-1)?.[0]!==tickMinute ||
            seq.length!==1+(tickMinute-s.first)/60 || !seq.every((r,i)=>r[0]===s.first+i*60)) continue;
        for (const p of panes) {
          const observed=new Map(p.rows.map(row=>[row[0],row])), buckets=new Map();
          for (const [time,o,h,l,c] of s.closed) {
            const t=s.first+Math.floor((time-s.first)/(p.n*60))*p.n*60;
            const b=buckets.get(t);
            if(b){ b[2]=Math.max(h,b[2]); b[3]=Math.min(l,b[3]); b[4]=c; }
            else buckets.set(t,[t,o,h,l,c]);
          }
          for (const [t,b] of buckets) {
            if(t+p.n*60<=Math.min(tickMinute,s.closed.at(-1)[0]+60)) assert.deepEqual(observed.get(t),b,s.ref.symbol+' '+p.n+'m '+t);
          }
          if(!s.bySpan.has(p.n)) s.bySpan.set(p.n,new Set());
          s.bySpan.get(p.n).add(p.rows.at(-1)[4]);
        }
        s.minutes.add(tickMinute);
        if(s.minutes.has(tickMinute-60) && [...s.bySpan.values()].every(values=>values.size>=2)) {
          s.passed=true;
          console.log('PASS',s.ref.symbol,'minutes',seq.length,'closed minutes checked',s.closed.length,'latest',tickMinute);
        }
      }
    }
    assert.deepEqual(forbidden,[]);
    assert.ok(subjects.every(s=>s.passed),'Timed out waiting for full history and a real minute rollover for '+subjects.filter(s=>!s.passed).map(s=>s.ref.symbol));
  } finally { await browser.close(); }
}
run().catch(e=>{console.error(e.message);process.exitCode=1;});
