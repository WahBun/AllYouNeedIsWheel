const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const ctx={};vm.runInNewContext(fs.readFileSync('frontend/static/js/chart-stream.js','utf8'),ctx);
let now=1000,received=0;const sources=[];class Source{constructor(){sources.push(this);}close(){this.closed=true;}}
const stream=new ctx.WheelChartStream({EventSource:Source,now:()=>now,random:()=>1,receive:()=>received++,status:()=>{}}),context={cid:7,interval:5,session:'all',epoch:'a'};
const packet={con_id:7,interval:5,session:'all',generation:'g',sequence:1,mode:'snapshot',bars:[]};
assert.ok(ctx.WheelChartStream.canOpen({...packet, security_type:'FUT', historical:false}), 'open confirmed futures ticker before its first candle');
assert.ok(ctx.WheelChartStream.canOpen({...packet, security_type:'STK', currency:'USD', historical:false}), 'subscribe to an attached US stock before its first candle');
assert.ok(!ctx.WheelChartStream.canOpen({...packet, security_type:'STK', currency:'USD', historical:true}), 'empty historical stock packet is not a pending ticker');
assert.ok(!ctx.WheelChartStream.canOpen({status:'loading', bars:[]}), 'wait for a confirmed chart subscription');
assert.ok(ctx.WheelChartStream.canOpen({...packet, security_type:'OPT'}), 'preserve confirmed option bootstrap');
assert.ok(!ctx.WheelChartStream.canOpen({...packet, security_type:'OPT',generation:null}), 'unconfirmed option cannot open');
const send=(source,p=packet)=>source.onmessage({data:JSON.stringify(p)});
stream.ensure(context);send(sources[0]);assert.ok(stream.healthy());now+=8001;stream.ensure(context);assert.ok(sources[0].closed);assert.equal(sources.length,1);
now+=1000;stream.ensure(context);assert.equal(sources.length,2);send(sources[0]);assert.equal(received,1,'late callback discarded');send(sources[1]);assert.equal(received,2);
stream.ensure({...context,epoch:'b'});assert.ok(sources[1].closed);assert.equal(sources.length,3);send(sources[2],{...packet,mode:'delta'});assert.ok(sources[2].closed,'reconnect requires snapshot');
stream.stop();now+=30000;assert.equal(stream.healthy(),false);assert.equal(stream.source,null);
stream.ensure(context);send(sources.at(-1),{...packet,con_id:8});assert.ok(sources.at(-1).closed,'wrong contract rejected');
console.log('Stream watchdog, retry delay, stale callbacks, account isolation and snapshot recovery passed');

stream.stop();stream.ensure(context);const cold=sources.at(-1);now+=10000;stream.ensure(context);assert.equal(cold.closed,undefined,'cold history read survives beyond the old 8s watchdog');send(cold);assert.ok(stream.healthy());now+=8001;stream.ensure(context);assert.ok(cold.closed,'established streams still recover promptly');

stream.stop();stream.ensure(context);const supported=sources.at(-1),opened=sources.length;
stream.ensure({...context,interval:480,session:'rth'});assert.ok(supported.closed);
for(const interval of [480,1440,10080,43200])stream.ensure({...context,interval,session:'rth'});
assert.equal(sources.length,opened,'unsupported auxiliaries cannot enter the shared transport');
stream.ensure({...context,interval:480,session:'all'});assert.equal(sources.length,opened+1,'8h ETH remains streamable');
