// Shared touch and desktop add-order controls. No broker writes occur outside the host bridge.
(()=>{
 // Match the compact chart segments while retaining the full touch target.
 const labelStyle=document.createElement('style');labelStyle.textContent=`
 .pending-order-segment{position:absolute;height:44px;padding:0;border:0;background:transparent;color:#2962ff;z-index:6;display:flex;align-items:center;touch-action:none;font:400 12px -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
 .pending-order-segment[hidden]{display:none}
 .pending-order-segment>span{display:flex;align-items:center;justify-content:center;height:21px;padding:0 7px;border:1px solid currentColor;border-radius:3px 0 0 3px;background:#fff;white-space:nowrap;font-variant-numeric:tabular-nums}
 .pending-order-segment.trim-segment{color:#825095}
 .pending-order-segment.segment-action{width:24px;z-index:7}
 .pending-order-segment.segment-action>span{width:100%;padding:0;border-radius:0;border-left:0;font-size:14px}
 .pending-order-segment.segment-cancel>span{border-radius:0 3px 3px 0}
 body.native-compact .pending-order-segment>span{height:24px;font-size:11px}
 `;document.head.append(labelStyle);
 function compactSegment(button,trim=false,action=false,cancel=false){
  button.className='pending-order-segment'+(trim?' trim-segment':'')+(action?' segment-action':'')+(cancel?' segment-cancel':'');
  const text=button.textContent;button.replaceChildren(document.createElement('span'));button.firstChild.textContent=text;
 }
 function labelText(button,text){button.firstChild.textContent=text;}
 let darkAppearance=false;
 const pendingLines=new Map();
 const exitLines=new Map(),exitHandles=new Map();
 let exitGesture=null,addGesture=null;
 function pendingAddPlans(paper=paperConfig){
  const raw=(paper.orders||[]).filter(o=>o.role.split('_')[0]==='entry'&&(o.entry_kind==='add'||paper.position)&&(!o.filled||o.order_id===paper.partial_entry_cancel?.order_id)&&['Submitted','PreSubmitted','PendingSubmit','PendingCancel'].includes(o.status)&&o.price>0),groups=new Map();
  for(const row of raw){const key=row.add_plan?`plan:${row.add_plan}:${row.price}`:`order:${row.order_id}`;let plan=groups.get(key);
   if(!plan){plan={...row,entry_kind:row.filled ? 'entry' : row.entry_kind,key,quantity:0,members:[],add_quantity_editable:true};groups.set(key,plan);}
   plan.quantity+=row.quantity-(row.filled||0);plan.members.push(row);plan.add_quantity_editable&&=row.add_quantity_editable===true;
   if(!['Submitted','PreSubmitted'].includes(row.status))plan.status=row.status;
  }
  return [...groups.values()];
 }
 const findAddPlan=key=>pendingAddPlans().find(row=>row.key===key);
 const addSnapshot=plan=>plan.members.map(({order_id,price,quantity,status,filled})=>({order_id,price,quantity,status,filled}));
 const addExpected=plan=>plan.members.map(({order_id,price,quantity})=>({order_id,price,quantity}));
 const addContext=plan=>plan.members.length>1?{expected_orders:addExpected(plan),expected_position:paperConfig.position}:{order_id:plan.order_id,expected_price:plan.price,expected_quantity:plan.quantity};
 function editAddQuantity(key){
  const current=findAddPlan(key);if(!current?.add_quantity_editable||!paperConfig.enabled||paperConfig.busy)return;
  const cid=paperCID,ref=paperConfig.order_ref,epoch=paperConfig.web_account_epoch,position=paperConfig.position,snapshot=JSON.stringify(addSnapshot(current));
  const other=pendingAddPlans().filter(row=>row.key!==key).reduce((sum,row)=>sum+row.quantity,0);
  const maximum=Math.max(current.quantity,Math.floor((paperConfig.quantity_limit||10)-Math.abs(position)-other));
  addDialog.replaceChildren();addDialog.dataset.light=String(!darkAppearance);
  const title=document.createElement('strong');title.textContent='Edit Add quantity @ '+priceText(current.price);
  const note=document.createElement('p');note.textContent='Change this pending Add only. Existing position and protection remain unchanged.';
  const input=document.createElement('input');input.type='number';input.min='1';input.max=String(maximum);input.step='1';input.value=String(current.quantity);input.setAttribute('aria-label','Add order quantity');
  const stepper=document.createElement('div');stepper.className='pending-quantity-stepper';
  const minus=document.createElement('button'),plus=document.createElement('button');minus.textContent='−';plus.textContent='+';minus.setAttribute('aria-label','Decrease Add quantity');plus.setAttribute('aria-label','Increase Add quantity');
  const update=()=>{minus.disabled=Number(input.value)<=1;plus.disabled=Number(input.value)>=maximum;};
  minus.onclick=()=>{input.value=String(Math.max(1,Number(input.value)-1));update();};plus.onclick=()=>{input.value=String(Math.min(maximum,Number(input.value)+1));update();};input.oninput=update;update();stepper.append(minus,input,plus);
  const back=document.createElement('button');back.textContent='Back';back.onclick=()=>addDialog.close();
  const save=document.createElement('button');save.textContent='Confirm quantity';save.onclick=()=>{
   const quantity=Number(input.value),fresh=findAddPlan(key);
   if(!input.value||!Number.isSafeInteger(quantity)||!input.reportValidity())return;
   if(cid!==paperCID||ref!==paperConfig.order_ref||epoch!==paperConfig.web_account_epoch||position!==paperConfig.position||!fresh?.add_quantity_editable||JSON.stringify(addSnapshot(fresh))!==snapshot||!paperConfig.enabled||paperConfig.busy){addDialog.close();return validation('Add changed; reopen the quantity editor.');}
   addDialog.close();if(quantity!==current.quantity)paperAction({action:'resize_add',quantity,expected_ref:ref,expected_position:position,expected_orders:addExpected(current)});
  };
  const footer=document.createElement('footer');footer.append(back,save);addDialog.append(title,note,stepper,footer);addDialog.showModal();input.focus();input.select();
 }
 function cancelAddDrag(){if(addGesture){const row=pendingLines.get(addGesture.id);if(row){row.price=findAddPlan(addGesture.key)?.price??addGesture.start;row.button.title='Drag to amend this unfilled add order @ '+priceText(row.price);row.line.applyOptions({price:row.price});}addGesture=null;repositionCancels();}}
 document.addEventListener('pointermove',e=>{
  if(!addGesture||e.pointerId!==addGesture.pointer||!(e.buttons&1))return;
  const price=snapPrice(series.coordinateToPrice(e.clientY-(addGesture.offset||0)));if(!(price>0))return;
  const row=pendingLines.get(addGesture.id);if(!row)return;
  addGesture.price=price;row.price=price;row.button.title='Drag to amend this unfilled add order @ '+priceText(price);row.line.applyOptions({price});positionCancelButton(row);e.preventDefault();
 },true);
 document.addEventListener('pointerup',e=>{
  if(!addGesture||addGesture.pointer!==e.pointerId)return;
  const g=addGesture,current=findAddPlan(g.key);
  const valid=g.cid===paperCID&&g.ref===paperConfig.order_ref&&g.epoch===paperConfig.web_account_epoch&&paperConfig.enabled&&!paperConfig.busy&&current&&paperConfig.position===g.position&&JSON.stringify(addSnapshot(current))===g.snapshot&&['Submitted','PreSubmitted'].includes(current.status);
  cancelAddDrag();
  if(valid&&g.price>0&&g.price!==g.start)paperAction({action:'amend_add',...g.context,price:g.price,expected_ref:g.ref});
 },true);
 document.addEventListener('pointercancel',e=>{if(addGesture?.pointer===e.pointerId)cancelAddDrag();},true);
 window.addEventListener('blur',cancelAddDrag);
 function clearExitGesture(){exitGesture=null;trimPricePreview=null;updateLines();}
 function createExitHandle(id,row){
  const button=document.createElement('button');
  compactSegment(button,true);button.style.cursor='ns-resize';
  button.setAttribute('aria-label','Drag trim limit price');button.title='Drag to amend this trim order';document.body.append(button);
  button.onpointerdown=e=>{if(e.button!==0||paperConfig.busy||!paperConfig.enabled)return;const current=paperConfig.pending_exits?.find(r=>r.order_id===row.order_id);if(!current||!['Submitted','PreSubmitted'].includes(current.status))return;
   exitGesture={id,row:{...current},offset:e.clientY-series.priceToCoordinate(current.price),pointer:e.pointerId,cid:paperCID,ref:paperConfig.order_ref,epoch:paperConfig.web_account_epoch};orderDragCursor('grabbing');button.setPointerCapture(e.pointerId);e.preventDefault();e.stopPropagation();};
  button.onlostpointercapture=()=>{}; // A capture loss is not an actual release.
  return button;
 }
 function moveExit(e){
  if(!exitGesture||exitGesture.pointer!==e.pointerId||!(e.buttons&1))return;
  const price=snapPrice(series.coordinateToPrice(e.clientY-(exitGesture.offset||0)));if(!(price>0))return;
  trimPricePreview={order_id:exitGesture.row.order_id,price};exitLines.get(exitGesture.id)?.applyOptions({price});updateLines();e.preventDefault();
 }
 function finishExit(e){
  if(!exitGesture||exitGesture.pointer!==e.pointerId)return;
  const g=exitGesture,price=trimPricePreview?.price,current=paperConfig.pending_exits?.find(r=>r.order_id===g.row.order_id);
  const valid=g.cid===paperCID&&g.ref===paperConfig.order_ref&&g.epoch===paperConfig.web_account_epoch&&!paperConfig.busy&&paperConfig.enabled&&current?.price===g.row.price&&current?.quantity===g.row.quantity&&['Submitted','PreSubmitted'].includes(current?.status);
  clearExitGesture();
  if(valid&&price>0&&price!==g.row.price)paperAction({action:'amend',role:g.row.close_order?'close':'tp',order_id:g.row.order_id,price,expected_ref:g.ref,expected_price:g.row.price,expected_quantity:g.row.quantity,...(g.row.close_order?{expected_position:paperConfig.position}:{})});
  else exitLines.get(g.id)?.applyOptions({price:current?.price||g.row.price});
 }
 function cancelExitGesture(){if(exitGesture){exitLines.get(exitGesture.id)?.applyOptions({price:exitGesture.row.price});clearExitGesture();}}
 document.addEventListener('pointermove',moveExit,true);
 document.addEventListener('pointerup',finishExit,true);
 document.addEventListener('pointercancel',e=>{if(exitGesture?.pointer===e.pointerId)cancelExitGesture();},true);
 window.addEventListener('blur',cancelExitGesture);
 function createExitCancel(row){
  const button=document.createElement('button');button.textContent='×';button.setAttribute('aria-label','Cancel trim plan');document.body.append(button);
  compactSegment(button,true,true,button.textContent==='×');
  button.onpointerdown=e=>e.stopPropagation();
  button.onclick=()=>{const current=paperConfig.pending_exits?.find(r=>r.order_id===row.order_id);if((!current?.restore_price&&!current?.standalone&&!current?.close_order)||!paperConfig.enabled||paperConfig.busy)return;
   const cid=paperCID,ref=paperConfig.order_ref,epoch=paperConfig.web_account_epoch,zh=parent.document.documentElement.lang.startsWith('zh');
   addDialog.replaceChildren();addDialog.dataset.light=String(!darkAppearance);
   const title=document.createElement('strong');title.textContent=current.close_order?'Cancel close order':current.action==='close'?(zh?'撤销平仓计划':'Cancel close plan'):(zh?'撤销减仓计划':'Cancel trim plan');
   const detail=document.createElement('p');detail.textContent=current.close_order?'Cancel this limit Close order. The remaining position stays open.':current.standalone?(zh?'撤销此减仓挂单，保留剩余持仓的止损。':'Cancel this Trim order and preserve remaining stop protection.'):(zh?'这部分数量回归 TP @ ':'Return this quantity to TP @ ')+priceText(current.restore_price)+(zh?'，保留 SL。':' and keep SL.');
   const back=document.createElement('button');back.textContent=current.close_order?'Back':zh?'返回':'Back';back.onclick=()=>addDialog.close();
   const apply=document.createElement('button');apply.textContent=current.close_order?'Confirm cancel close':current.action==='close'?(zh?'确认撤销平仓':'Confirm cancel close'):(zh?'确认撤销减仓':'Confirm cancel trim');
   apply.onclick=()=>{addDialog.close();const fresh=paperConfig.pending_exits?.find(r=>r.order_id===current.order_id);
    if(cid!==paperCID||ref!==paperConfig.order_ref||epoch!==paperConfig.web_account_epoch||!paperConfig.enabled||paperConfig.busy||JSON.stringify(fresh)!==JSON.stringify(current))return validation('Order changed; reopen cancellation.');
    paperAction(current.close_order?{action:'cancel_exit',order_id:current.order_id,expected_ref:ref,confirm_remove_protection:true}:current.standalone?{action:'cancel_trim',order_id:current.order_id,expected_ref:ref}:{action:'amend',role:'tp',order_id:current.order_id,price:current.restore_price,restore_trim:true,expected_ref:ref,expected_price:current.price,expected_quantity:current.quantity});
   };
   const footer=document.createElement('footer');footer.append(back,apply);addDialog.append(title,detail,footer);addDialog.showModal();
  };
  return button;
 }
 function positionExitHandles(schedule=true){
  const height=chart.paneSize().height,right=priceAxisWidth(window.priceAxisSide||'right'),items=[];
  for(const [id,h] of exitHandles){const price=exitGesture?.id===id&&trimPricePreview?trimPricePreview.price:exitDisplayPrice(h.row);items.push({h,y:series.priceToCoordinate(price),exit:true});}
  for(const h of pendingLines.values())items.push({h,y:series.priceToCoordinate(h.price),exit:false});
  const visible=items.filter(x=>x.y!==null&&x.y>=20&&x.y<=height-20).sort((a,b)=>a.y-b.y);
  for(const item of items){const hidden=!visible.includes(item);for(const b of [item.h.button,item.h.cancel,item.h.edit])if(b)b.hidden=hidden;}
  for(let i=0;i<visible.length;i++){
   const item=visible[i],h=item.h;
   // Match entry/TP/SL: scale changes must never move labels into another lane.
   const y=item.y,gap=right+(innerWidth<500?48:64);
   h.button.style.top=(y-22)+'px';placeByPriceAxis(h.button,gap+(h.edit?48:24));
   h.cancel.style.top=(y-22)+'px';placeByPriceAxis(h.cancel,gap);
   if(h.edit){h.edit.style.top=(y-22)+'px';placeByPriceAxis(h.edit,gap+24);}
  }
  if(schedule)requestAnimationFrame(()=>positionExitHandles());
 }positionExitHandles();
 window.editStopQuantity=(oid)=>{
  const row=paperConfig.orders?.find(r=>r.order_id===oid);
  if(!row||!paperConfig.enabled||paperConfig.busy||!paperConfig.editable_stop_ids?.includes(oid))return;
  const cid=paperCID,ref=paperConfig.order_ref,epoch=paperConfig.web_account_epoch,position=paperConfig.position;
  const zh=parent.document.documentElement.lang.startsWith('zh');addDialog.replaceChildren();addDialog.dataset.light=String(!darkAppearance);
  const title=document.createElement('strong');title.textContent=(zh?'修改 SL 数量 @ ':'Edit SL quantity @ ')+priceText(row.price);
  const note=document.createElement('p');note.textContent=zh?'仅修改这张止损单的总数量，价格保持不变。':'Edit this stop order’s total quantity. Its price stays unchanged.';
  const input=document.createElement('input');input.type='number';input.min=String(Math.floor(row.filled||0)+1);input.max=String(Math.abs(position)+(row.filled||0));input.step='1';input.value=String(row.quantity);input.setAttribute('aria-label','Stop quantity');
  const back=document.createElement('button');back.textContent=zh?'返回':'Back';back.onclick=()=>addDialog.close();
  const save=document.createElement('button');save.textContent=zh?'确认数量':'Confirm quantity';save.onclick=()=>{
   const quantity=Number(input.value);if(!input.value||!Number.isSafeInteger(quantity)||!input.reportValidity())return;
   const now=paperConfig.orders?.find(r=>r.order_id===oid);
   if(cid!==paperCID||ref!==paperConfig.order_ref||epoch!==paperConfig.web_account_epoch||position!==paperConfig.position||!now||now.quantity!==row.quantity||now.price!==row.price||paperConfig.busy||!paperConfig.enabled)return validation('Order changed; reopen quantity editor.');
   addDialog.close();if(quantity!==row.quantity)paperAction({action:'resize_stop',order_id:oid,quantity,expected_quantity:row.quantity,expected_price:row.price,expected_ref:ref});
  };
  const footer=document.createElement('footer');footer.append(back,save);addDialog.append(title,note,input,footer);addDialog.showModal();input.focus();input.select();
 };
 function createPlanEditor(row){
  const button=document.createElement('button');button.textContent='⋯';button.setAttribute('aria-label','Edit trim quantity');
  compactSegment(button,true,true,button.textContent==='×');
  button.onpointerdown=e=>e.stopPropagation();button.onclick=()=>{
   const current=paperConfig.pending_exits?.find(r=>r.order_id===row.order_id);
   if(!current||current.action!=='trim'||paperConfig.busy||!paperConfig.enabled)return;
   const rows=paperConfig.pending_exits.filter(r=>(r.plan_id||r.order_id)===(current.plan_id||current.order_id)&&r.price===current.price);
   const expected=rows.map(({order_id,price,quantity})=>({order_id,price,quantity}));
   const total=rows.reduce((n,r)=>n+r.quantity,0),cid=paperCID,ref=paperConfig.order_ref,epoch=paperConfig.web_account_epoch,position=paperConfig.position;
   const zh=parent.document.documentElement.lang.startsWith('zh');addDialog.replaceChildren();addDialog.dataset.light=String(!darkAppearance);
   const title=document.createElement('strong');title.textContent=(zh?'修改 Trim 数量 @ ':'Edit Trim quantity @ ')+priceText(current.price);
   const note=document.createElement('p');note.textContent=current.standalone?(zh?'修改剩余减仓数量，止损随之调整。0 = 撤销减仓。':'Edit remaining Trim quantity with matching stop protection. 0 cancels Trim.') : zh?'增加：分配可用持仓。减少：退回普通 TP，保留 SL。0 = 撤销本计划。':'Increase: allocate unreserved units. Decrease: return units to ordinary TP, keeping SL. 0 cancels this plan.';
   const available=total+(paperConfig.trim_available||0);
   const maxQuantity=current.standalone?(paperConfig.full_limit_trim_allowed?Math.min(Math.abs(position),available):Math.max(0,Math.abs(position)-1)):available;
   const input=document.createElement('input');input.type='number';input.min='0';input.max=String(maxQuantity);input.step='1';input.value=String(total);input.setAttribute('aria-label','Trim plan quantity');
   const cancel=document.createElement('button');cancel.textContent=zh?'返回':'Back';cancel.onclick=()=>addDialog.close();
   const save=document.createElement('button');save.textContent=zh?'确认数量':'Confirm quantity';save.onclick=()=>{
    const quantity=Number(input.value);if(!input.value||!Number.isSafeInteger(quantity)||quantity<0||quantity>Number(input.max))return input.reportValidity();
    if(cid!==paperCID||ref!==paperConfig.order_ref||epoch!==paperConfig.web_account_epoch||position!==paperConfig.position||paperConfig.busy||!paperConfig.enabled)return validation('Position changed; reopen quantity editor.');
    addDialog.close();if(quantity!==total)paperAction({action:'resize_trim',quantity,expected_orders:expected,expected_ref:ref,expected_position:position});
   };
   const footer=document.createElement('footer');footer.append(cancel,save);addDialog.append(title,note,input,footer);addDialog.showModal();
  };document.body.append(button);return button;
 }
 function exitDisplayPrice(row){
  const draft=chartConfirmation?.body;
  return draft?.action==='amend'&&draft.role==='close'&&draft.order_id===row.order_id?draft.price:row.price;
 }
 function syncExitLines(config){
  if(exitGesture&&(exitGesture.cid!==config.con_id||exitGesture.ref!==config.paper?.order_ref||exitGesture.epoch!==config.paper?.web_account_epoch))clearExitGesture();
  const live=new Set();
  for(const row of config.paper?.pending_exits||[]){
   if(!(row.price>0&&row.quantity>0))continue;
   const id=`${config.paper.web_account_epoch}:${config.con_id}:${config.paper.order_ref}:${row.order_id}`;live.add(id);
   const options={price:exitDisplayPrice(row),color:'#b27bcd',lineWidth:1,lineStyle:2,lineVisible:config.display?.orderExtensionLines!==false,axisLabelVisible:false,title:''};
   if(exitLines.has(id)){if(exitGesture?.id!==id)exitLines.get(id).applyOptions(options);}else exitLines.set(id,series.createPriceLine(options));
   if(!exitHandles.has(id))exitHandles.set(id,{button:createExitHandle(id,row),cancel:createExitCancel(row),edit:createPlanEditor(row),row});const handle=exitHandles.get(id);handle.row=row;const label=row.action==='close'?'Close':'Trim';labelText(handle.button,label);labelText(handle.edit,String(row.quantity));handle.edit.disabled=row.editable===false||row.action!=='trim'||config.paper.busy||!config.paper.enabled||row.status!=='Submitted'&&row.status!=='PreSubmitted';handle.button.setAttribute('aria-label',`Drag ${label.toLowerCase()} limit price`);handle.button.title=`Drag to amend this ${label.toLowerCase()} order @ ${priceText(row.price)}`;handle.cancel.setAttribute('aria-label',`Cancel ${label.toLowerCase()} plan`);handle.cancel.disabled=config.paper.busy||!config.paper.enabled||(!row.restore_price&&!row.standalone&&!row.close_order)||row.status==='PendingCancel';handle.button.disabled=row.editable===false||config.paper.busy||!config.paper.enabled||row.status==='PendingCancel';
  }
  for(const [id,line] of exitLines)if(!live.has(id)){series.removePriceLine(line);exitLines.delete(id);exitHandles.get(id)?.button.remove();exitHandles.get(id)?.cancel.remove();exitHandles.get(id)?.edit.remove();exitHandles.delete(id);if(exitGesture?.id===id)clearExitGesture();}
 }
 window.refreshCloseLimitDraft=()=>{syncExitLines({con_id:paperCID,paper:paperConfig,display:displayOptions});positionExitHandles(false);};

 function positionCancelButton(){positionExitHandles(false);}
 const repositionCancels=()=>positionExitHandles(false);
 chart.timeScale().subscribeVisibleLogicalRangeChange(repositionCancels);
 document.addEventListener('pointermove',repositionCancels,{passive:true});
 window.addEventListener('chart-viewport-resized',repositionCancels);

 const brokerLines=new Map();
 // Read-only view for fixed price-axis badges; order ownership stays in this module.
 window.additionalOrderPriceLines=()=>[...Array.from(exitLines,([id,line])=>['exit:'+id,line]),...Array.from(pendingLines,([id,row])=>['add:'+id,row.line]),...Array.from(brokerLines,([id,row])=>['broker:'+id,row.line])];
 window.additionalOrderConnectorRows=()=>[...Array.from(exitLines,([id,line])=>({line,handles:[exitHandles.get(id)?.button,exitHandles.get(id)?.edit,exitHandles.get(id)?.cancel]})),...Array.from(pendingLines.values(),row=>({line:row.line,handles:[row.button,row.edit,row.cancel]})),...Array.from(brokerLines.values(),row=>({line:row.line,handles:[row.badge]}))];
 window.additionalOrderDragTargets=()=>paperConfig.enabled&&!paperConfig.busy?[
  ...Array.from(pendingLines.values()).filter(row=>!row.button.disabled).map(row=>({line:row.line,start:e=>row.button.onpointerdown(e)})),
  ...Array.from(exitLines,([id,line])=>({line,button:exitHandles.get(id)?.button})).filter(row=>row.button&&!row.button.disabled).map(row=>({line:row.line,start:e=>row.button.onpointerdown(e)}))
 ]:[];

 function brokerIdentity(o){return `${paperConfig.web_account_epoch}:${paperCID}:${o.client_id}:${o.perm_id}:${o.order_id}`;}
 function brokerEdit(order,cancel=false){
  if(!paperConfig.enabled||paperConfig.busy||!(cancel?order.cancelable:order.editable))return;
  const identity=brokerIdentity(order),snapshot=JSON.stringify(order),zh=parent.document.documentElement.lang.startsWith('zh');
  addDialog.replaceChildren();addDialog.dataset.light=String(!darkAppearance);
  const title=document.createElement('strong');title.textContent=cancel?(zh?'撤销挂单':'Cancel order'):(zh?'修改挂单':'Edit order');
  const description=document.createElement('p');description.textContent=`${order.action} ${order.quantity} @ ${priceText(order.price)}`;
  const price=document.createElement('input');price.type='number';price.min='0';price.step='any';price.value=order.price;price.setAttribute('aria-label','Order limit price');
  const quantity=document.createElement('input');quantity.type='number';quantity.min='1';quantity.step='1';quantity.value=order.terms.quantity;quantity.disabled=!order.quantity_editable;quantity.setAttribute('aria-label','Order total quantity');
  const tif=document.createElement('select');tif.setAttribute('aria-label','Order time in force');
  for(const value of order.terms.tif==='OVERNIGHT'?['OVERNIGHT']:['DAY','GTC']){const option=document.createElement('option');option.value=option.textContent=value;tif.append(option);}tif.value=order.terms.tif;
  const note=document.createElement('p');note.textContent=order.quantity_editable?(zh?'数量为含已成交部分的总手数。':'Quantity includes already filled contracts.'):(zh?'此订单数量固定；可修改价格和有效期。':'This order has a fixed quantity; price and time in force can change.');
  const back=document.createElement('button');back.textContent=zh?'返回':'Back';back.onclick=()=>addDialog.close();
  const apply=document.createElement('button');apply.textContent=cancel?(zh?'确认撤单':'Confirm cancel order'):(zh?'确认修改':'Confirm order changes');
  apply.onclick=()=>{
   const current=paperConfig.broker_pending_orders?.find(o=>brokerIdentity(o)===identity);
   if(!current||JSON.stringify(current)!==snapshot||paperConfig.busy||!paperConfig.enabled){addDialog.close();return validation('Order changed; reopen the editor.');}
   if(!cancel&&(!(Number(price.value)>0)||!Number.isInteger(Number(quantity.value))||Number(quantity.value)<1))return validation('Enter a valid price and whole quantity.');
   addDialog.close();paperAction({action:'manage_broker_order',operation:cancel?'cancel':'amend',local_order_id:order.local_order_id,order_id:order.order_id,perm_id:order.perm_id,client_id:order.client_id,expected:order.terms,price:Number(price.value),quantity:Number(quantity.value),tif:tif.value});
  };
  const footer=document.createElement('footer');footer.append(back,apply);addDialog.append(title,description);if(!cancel)addDialog.append(price,quantity,tif,note);addDialog.append(footer);addDialog.showModal();
 }
 function syncBrokerLines(config){
  const grouped=new Map();
  const orders=(config.paper?.broker_pending_orders||[]).flatMap(order=>{
   if(!config.display?.terminalSingleChart||order.order_type!=='STP LMT'||!(order.limit_price>0))return [order];
   // External orders are visible under their IB identity. The extra line is display-only.
   return [{...order,pricePart:'STP'},{...order,pricePart:'LMT',price:order.limit_price,editable:false,cancelable:false}];
  });
  for(const order of orders){
   // Aggregate presentation only; editable orders retain their exact identity.
   const id=order.editable||order.cancelable?brokerIdentity(order):JSON.stringify([order.action,order.order_type,order.price,order.chart_role||'',...(order.pricePart?[order.pricePart]:[])]);
   const prior=grouped.get(id);
   if(prior){prior.quantity+=order.quantity;prior.members.push(order);}
   else grouped.set(id,{...order,displayId:id,members:[order]});
  }
  const rows=[...grouped.values()],ids=new Set(rows.map(o=>o.displayId));
  for(const [id,row] of brokerLines)if(!ids.has(id)){series.removePriceLine(row.line);row.badge.remove();brokerLines.delete(id);}
  for(const order of rows){
   const id=order.displayId,color=order.chart_role==='tp'?'#00897b':order.chart_role==='sl'?'#c87851':order.action==='BUY'?'#315fc4':'#c6384d';
   const options={price:order.price,color,lineWidth:1,lineStyle:2,lineVisible:config.display?.orderExtensionLines!==false,axisLabelVisible:false,title:''};
   let row=brokerLines.get(id);
   if(!row){const badge=document.createElement('div');badge.className='broker-order-label';badge.style.cssText='position:absolute;z-index:6;padding:0;border:1px solid;border-radius:4px;font:600 11px -apple-system;display:flex;align-items:center';document.body.append(badge);row={line:series.createPriceLine(options),badge};brokerLines.set(id,row);}
   row.line.applyOptions(options);row.price=order.price;row.badge.style.color=color;row.badge.style.background=darkAppearance?'#20242a':'#f4f5f3';row.badge.replaceChildren();
   const role={tp:'TP',sl:'SL',trim:'Trim',close:'Close',entry:order.action}[order.chart_role]||(order.order_type?.startsWith('STP')?'Stop':'Limit');
   const label=document.createElement('span');label.textContent=`${role}${order.pricePart?" "+order.pricePart:""} · ${order.action} ${order.quantity} @ ${priceText(order.price)}`;label.style.padding='3px 7px';row.badge.append(label);
   row.badge.title=order.members.map(o=>`#${o.order_id} · ${o.quantity} · ${o.status}`).join('\n');
   for(const [cancel,allowed] of [[false,order.editable],[true,order.cancelable]])if(allowed){const button=document.createElement('button');button.textContent=cancel?'×':'…';button.setAttribute('aria-label',cancel?'Cancel pending order':'Edit pending order');button.style.cssText='color:inherit;background:transparent;border:0;border-left:1px solid;padding:5px 9px;cursor:pointer';button.disabled=!paperConfig.enabled||paperConfig.busy;button.onpointerdown=e=>e.stopPropagation();button.onclick=()=>brokerEdit(order.members[0],cancel);row.badge.append(button);}
  }
 }
 function positionBrokerLines(){for(const row of brokerLines.values()){const y=series.priceToCoordinate(row.price);row.badge.hidden=y===null||y<15||y>chart.paneSize().height-15;placeByPriceAxis(row.badge,priceAxisWidth(window.priceAxisSide||'right')+7);if(y!==null)row.badge.style.top=(y-14)+'px';}requestAnimationFrame(positionBrokerLines);}
 positionBrokerLines();
 const sharedConfigure=window.configure;
 window.configure=config=>{
  darkAppearance=!!config.dark;sharedConfigure(config);syncBrokerLines(config);if(addGesture&&(addGesture.cid!==paperCID||addGesture.ref!==paperConfig.order_ref||addGesture.epoch!==paperConfig.web_account_epoch))cancelAddDrag();syncExitLines(config);window.dispatchEvent(new Event('order-configured'));
  const pending=pendingAddPlans(config.paper||{});
  const live=new Set(pending.map(o=>`${config.paper.web_account_epoch}:${config.con_id}:${config.paper.order_ref}:${o.key}`));
  for(const [id,row] of pendingLines)if(!live.has(id)){series.removePriceLine(row.line);row.button.remove();row.cancel?.remove();row.edit?.remove();pendingLines.delete(id);if(addGesture?.id===id)addGesture=null;}
  for(const order of pending){
   const id=`${config.paper.web_account_epoch}:${config.con_id}:${config.paper.order_ref}:${order.key}`,options={price:order.price,color:config.paper.side===1?'#2962ff':'#c6384d',lineWidth:1,lineStyle:2,lineVisible:config.display?.orderExtensionLines!==false,axisLabelVisible:false,title:''};
   if(pendingLines.has(id)){if(addGesture?.id!==id)pendingLines.get(id).line.applyOptions(options);}
   else {
    const button=document.createElement('button'),cancel=document.createElement('button'),edit=document.createElement('button');cancel.textContent='×';
    document.body.append(button,edit,cancel);compactSegment(button);compactSegment(cancel,false,true,true);compactSegment(edit,false,true);
    const cid=config.con_id,ref=config.paper.order_ref,epoch=config.paper.web_account_epoch,key=order.key;
    cancel.onclick=e=>{e.stopPropagation();const current=findAddPlan(key);if(cid!==paperCID||ref!==paperConfig.order_ref||epoch!==paperConfig.web_account_epoch||!paperConfig.enabled||paperConfig.busy||!current)return;button.disabled=true;cancel.disabled=true;edit.disabled=true;if(current.filled){
     paperAction({action:'edit_entry',cancel:true,partial_entry_cancel:paperConfig.partial_entry_cancel,expected_ref:ref,expected_snapshot:paperConfig.edit_snapshot});
    }else paperAction({action:'cancel_add',...addContext(current),expected_ref:ref});};
    cancel.onpointerdown=e=>e.stopPropagation();edit.onpointerdown=e=>e.stopPropagation();edit.onclick=()=>editAddQuantity(key);
    button.style.touchAction='none';button.style.cursor='ns-resize';
    button.onpointerdown=e=>{const current=findAddPlan(key);
     if(e.button!==0||!paperConfig.enabled||paperConfig.busy||!current||current.filled||!['Submitted','PreSubmitted'].includes(current.status))return;
     addGesture={id,cid,ref,epoch,key,offset:e.clientY-series.priceToCoordinate(current.price),pointer:e.pointerId,start:current.price,price:current.price,position:paperConfig.position,snapshot:JSON.stringify(addSnapshot(current)),context:addContext(current)};
     orderDragCursor('grabbing');button.setPointerCapture(e.pointerId);e.preventDefault();e.stopPropagation();
    };
    pendingLines.set(id,{line:series.createPriceLine(options),button,cancel,edit});
   }
   const row=pendingLines.get(id);row.button.style.color=row.cancel.style.color=row.edit.style.color=options.color;if(addGesture?.id!==id)row.price=order.price;
   labelText(row.button,`${order.entry_kind==='entry'?'Entry':order.entry_kind==='unknown'?'Pending':'Add'}${order.status==='PendingCancel'?' · Canceling…':''}`);labelText(row.edit,String(order.quantity));
   row.button.setAttribute('aria-label',`${order.entry_kind==='entry'?'Drag entry order':order.entry_kind==='unknown'?'Drag pending entry':'Drag add order'} ${order.order_id}`);row.button.title='Drag to amend this unfilled add order @ '+priceText(row.price);
   const unavailable=!config.paper.enabled||config.paper.busy||!['Submitted','PreSubmitted'].includes(order.status);
   row.button.disabled=unavailable||Boolean(order.filled);
   row.edit.setAttribute('aria-label','Edit Add quantity');row.edit.title=order.add_quantity_editable?'Edit pending Add quantity':'Quantity editing requires a reconciled pending Add';row.edit.disabled=row.button.disabled||!order.add_quantity_editable;
   row.cancel.setAttribute('aria-label',`Cancel ${order.entry_kind==='entry'?'entry':order.entry_kind==='unknown'?'pending entry':'add'} order ${order.order_id}`);row.cancel.disabled=unavailable;positionCancelButton(row);
  }
 };
 window.showExitBreakdown=role=>{
  const projection=paperConfig[role+'_projection'];if(!projection)return;
  const zh=parent.document.documentElement.lang.startsWith('zh');addDialog.replaceChildren();addDialog.dataset.light=String(!darkAppearance);
  const title=document.createElement('strong');title.textContent=role.toUpperCase()+' Σ';addDialog.append(title);
  const money=n=>(n>=0?'+':'−')+'$'+Math.abs(n).toFixed(2);
  const line=(name,value)=>{const p=document.createElement('p');p.textContent=name+' · '+value;addDialog.append(p);};
  if(!projection.known)line(zh?'金额待核对':'Amount awaiting reconciliation','—');
  else{
   line(zh?'已实现退出盈亏':'Realized exit P&L',money(projection.realized||0));let pending=0,ordinary=0;
   for(const r of projection.targets||[]){const value=(r.price-r.entry)*r.side*r.quantity*r.multiplier;if(role==='tp'&&r.trim)pending+=value;else ordinary+=value;}
   if(role==='tp')line(zh?'待成交 Trim / Close 预估':'Pending Trim / Close estimate',money(pending));
   line(role==='tp'?(zh?'剩余普通 TP 预估':'Remaining ordinary TP estimate'):(zh?'剩余 SL 预估':'Remaining SL estimate'),money(ordinary));
   line(zh?'预计最终合计':'Projected final total',money((projection.realized||0)+pending+ordinary));
  }
  line(zh?'计算口径':'Basis',zh?'本订单组；按目标价成交估算，未扣费用，未成交金额不是已实现利润。':'This order group; target fills assumed, before fees. Pending amounts are not realized profit.');
  const close=document.createElement('button');close.textContent=zh?'关闭':'Close';close.onclick=()=>addDialog.close();addDialog.append(close);addDialog.showModal();
 };
 const originalPriceClick=priceAdd.onclick;
 const addDialog=document.createElement('dialog');
 addDialog.id='priced-add-dialog';document.body.append(addDialog);
 const addStyle=document.createElement('style');addStyle.textContent=`
 #priced-add-dialog{box-sizing:border-box;width:360px;max-width:calc(100vw - 32px);padding:24px;border:1px solid #3b4148;border-radius:16px;background:#1d2127;color:#e9edf2;box-shadow:0 20px 70px #0008;font:14px -apple-system,BlinkMacSystemFont,sans-serif}
 #priced-add-dialog .pending-quantity-stepper{display:flex;align-items:center;gap:8px;margin:8px 0 14px}
 #priced-add-dialog .pending-quantity-stepper input{min-width:0;flex:1;margin:0;text-align:center}
 #priced-add-dialog .pending-quantity-stepper button{flex:0 0 44px;height:46px;background:transparent;border-color:#697683;color:inherit;font-size:20px}
 #priced-add-dialog::backdrop{background:#080b1055;backdrop-filter:blur(3px)}
 #priced-add-dialog strong{display:block;font-size:19px;font-weight:650;margin-bottom:8px}
 #priced-add-dialog p{color:#9da7b4;font-size:12px;line-height:1.65;margin:0 0 20px}
 #priced-add-dialog label{display:block;color:#aab3be;font-size:12px}
 #priced-add-dialog input{box-sizing:border-box;display:block;width:100%;height:46px;margin:8px 0 14px;padding:8px 12px;border:1px solid #495360;border-radius:8px;background:#15191e;color:#fff;font-size:20px;outline:none}
 #priced-add-dialog input:focus{border-color:#638ddd;box-shadow:0 0 0 3px #638ddd22}
 #priced-add-dialog .add-summary{display:flex;justify-content:space-between;padding:12px 0 18px;color:#aab3be;font-size:12px;gap:10px}
 #priced-add-dialog footer{display:flex;gap:10px;margin-top:6px}
 #priced-add-dialog button{flex:1;height:42px;border:1px solid #414852;border-radius:8px;background:transparent;color:inherit;font:600 13px -apple-system,BlinkMacSystemFont,system-ui,sans-serif;cursor:pointer}
 #priced-add-dialog button:last-child{background:#346ddd;border-color:#346ddd;color:#fff}
 #priced-add-dialog[data-light=true]{background:#fff;color:#202731;border-color:#d8dee6}
 #priced-add-dialog[data-light=true] input{background:#f6f8fb;color:#202731;border-color:#ccd3de}
 `;document.head.append(addStyle);
 const pendingQuantity=()=> (paperConfig.orders||[]).filter(o=>o.role.split('_')[0]==='entry'&&!['Filled','Cancelled','ApiCancelled','Inactive'].includes(o.status)).reduce((n,o)=>n+Math.max(0,o.quantity-o.filled),0);
 function addAllowed(choice){return paperConfig.enabled&&(paperConfig.add_allowed??paperConfig.scalable)&&paperConfig.position&&choice.side===Math.sign(paperConfig.position)&&!paperConfig.busy&&!paperConfig.orders?.some(o=>['PendingSubmit','PendingCancel','Unknown'].includes(o.status));}
 // A blank chart has no price coordinate. Capture a user-entered limit and the
 // held position it belongs to without seeding candles or borrowing a cached quote.
 function manualLimitField(){
  const cid=paperCID,epoch=paperConfig.web_account_epoch,group=paperConfig.group_id;
  const ref=paperConfig.order_ref,position=paperConfig.position;
  const label=document.createElement('label');label.textContent='Limit price';
  const input=document.createElement('input');input.type='number';input.step='any';input.required=true;
  input.inputMode='decimal';label.append(input);
  input.oninput=()=>input.setCustomValidity('');
  return {label,read(){
   if(nativeTradingLocked()||!paperConfig.enabled||cid!==paperCID||epoch!==paperConfig.web_account_epoch||
      group!==paperConfig.group_id||ref!==paperConfig.order_ref||position!==paperConfig.position||
      countdownPacket?.con_id!==cid||countdownPacket.account_epoch!==epoch||countdownPacket.security_type!=='OPT'){
    addDialog.close();validation('Position changed. Reopen the limit order.');return null;
   }
   const price=input.valueAsNumber;
   if(!(price>0)||snapPrice(price)!==price){
    input.setCustomValidity('Enter a positive limit price that matches the contract price increment.');
    input.reportValidity();return null;
   }
   return price;
  }};
 }
 function choosePriceOrder(choice,price,quantity=qty,direct=false,manual=false){
  if(manual&&(!paperConfig.position||choice.type!=='LMT'))return;
  if(!paperConfig.position){menuOrderPrice=price;menuOrderCID=paperCID;menuOrderEpoch=paperConfig.web_account_epoch;sendPriceOrder(choice,quantity,direct);return;}
  if(choice.side!==Math.sign(paperConfig.position)){if(choice.type==='LMT')chooseExit(Math.abs(paperConfig.position)>1,price,manual);return;}
  if(!addAllowed(choice))return;
  const cid=paperCID,ref=paperConfig.order_ref,epoch=paperConfig.web_account_epoch,tp=paperConfig.add_tp||paperConfig.tp,sl=paperConfig.sl;
  addDialog.replaceChildren();const zh=parent.document.documentElement.lang.startsWith('zh');addDialog.dataset.light=String(!darkAppearance);
  const title=document.createElement('strong');title.textContent=`${zh?'加仓':'Add position'} · ${choice.label}`;
  const limit=manual?manualLimitField():null;
  const detail=document.createElement('p');detail.textContent=[countdownPacket?.local_symbol||countdownPacket?.symbol||'',manual?'':priceText(price),paperConfig.tif||'DAY'].filter(Boolean).join(' · ');
  const label=document.createElement('label');label.textContent=zh?'加仓数量':'Add quantity';
  const input=document.createElement('input');input.type='number';input.min='1';input.step='1';input.value=String(paperConfig.adjustment_quantity||1);input.setAttribute('aria-label','Add quantity');label.append(input);

  const cancel=document.createElement('button');cancel.textContent=zh?'返回':'Cancel';cancel.onclick=()=>addDialog.close();
  const submit=document.createElement('button');submit.textContent=zh?'确认加仓':'Place add order';
  submit.onclick=()=>{
   const quantity=Number(input.value);
   if(!Number.isSafeInteger(quantity)||quantity<1){input.reportValidity();return;}
   const entry=manual?limit.read():price;if(entry===null)return;
   addDialog.close();
   if(cid!==paperCID||ref!==paperConfig.order_ref||epoch!==paperConfig.web_account_epoch||tp!==(paperConfig.add_tp||paperConfig.tp)||sl!==paperConfig.sl||!addAllowed(choice))return validation('Position changed · reopen the add order');
   paperAction({action:'add',quantity,entry,entry_type:choice.type,side:choice.side,expected_ref:ref,expected_tp:tp,expected_sl:sl});
  };
  const summary=document.createElement('div');summary.className='add-summary';
  for(const text of [`TP  ${tp?priceText(tp):"—"}`,`SL  ${sl?priceText(sl):"—"}`,`${zh?'已挂':'Pending'}  ${pendingQuantity()}`]){const cell=document.createElement('span');cell.textContent=text;summary.append(cell);}
  const footer=document.createElement('footer');footer.append(cancel,submit);
  addDialog.append(title,detail);if(limit)addDialog.append(limit.label);addDialog.append(label,summary,footer);addDialog.showModal();
 }
 const availableTrim=()=>paperConfig.trim_available??Math.max(0,Math.abs(paperConfig.position||0)-(paperConfig.pending_exits||[]).reduce((n,r)=>n+r.quantity,0));
 function exitReason(trim,priced=false){
  if(!paperConfig.enabled)return paperConfig.trading_block_reason||'Waiting for verified order status';
  if(paperConfig.busy)return 'Order request in progress';
  if(!paperConfig.position)return 'No remaining position';
  if(!trim&&paperConfig.close_allowed===false)return 'Wait for reconciled position before Close';
  if(trim&&(!priced||!paperConfig.scalable)&&Math.abs(paperConfig.position)<=1)return 'Only 1 remains; use Close position';
  if(trim&&availableTrim()<1)return 'No whole units available to trim; check covered calls, working exits and position reconciliation';
  if(trim&&!(paperConfig.trim_allowed??paperConfig.scalable))return 'Wait for position and order reconciliation before Trim';
  if(priced&&!(paperConfig.scalable||paperConfig.unprotected_trim||paperConfig.unprotected_scaling||paperConfig.stop_trim_allowed||paperConfig.protected_stock_scaling))return 'Wait for reconciled position and exits';
  return '';
 }
 function chooseExit(trim,price=null,manual=false){
  const priced=manual||price!==null;
  if(exitReason(trim,priced))return;
  const cid=paperCID,ref=paperConfig.order_ref,epoch=paperConfig.web_account_epoch,position=paperConfig.position;
  const size=Math.abs(position),zh=parent.document.documentElement.lang.startsWith('zh');
  addDialog.replaceChildren();addDialog.dataset.light=String(!darkAppearance);
  const title=document.createElement('strong');title.textContent=priced?(zh?'限价减仓 / 平仓':'Limit trim / close'):trim?(zh?'减仓':'Trim position'):(zh?'全部平仓':'Close position');
  const detail=document.createElement('p');detail.textContent=`${countdownPacket?.local_symbol||countdownPacket?.symbol||''} · ${position>0?'Long':'Short'} ${size} · `+(paperConfig.scalable?(zh?'按当前买卖价调整退出限价单，不保证立即成交。':'Exit limit at current bid/ask; immediate fill is not guaranteed.'):(trim?(zh?'核对持仓后市价减仓，不保证成交价格。':'Market trim after position reconciliation; execution price is not guaranteed.'):(zh?'核验撤单与剩余仓位后市价平仓。':'Market close after cancellation and position reconciliation.')));
  const limit=manual?manualLimitField():null;
  if(manual)detail.textContent=menuContractName()+' · '+(position>0?'Sell Limit':'Buy Limit')+' · Position '+size;
  else if(priced)detail.textContent=`${countdownPacket?.local_symbol||countdownPacket?.symbol||''} · ${position>0?'Sell':'Buy'} Limit @ ${priceText(price)} · ${zh?'现有持仓':'Position'} ${size}`;
  const fullOptionTrim=trim&&priced&&!paperConfig.scalable&&paperConfig.full_limit_trim_allowed===true;
  const canExitAll=priced&&(paperConfig.scalable||fullOptionTrim);
  const maxQuantity=()=>trim?Math.floor(Math.min(availableTrim(),canExitAll?size:Math.ceil(size)-1)):size;
  const input=document.createElement('input');input.type='number';input.min='1';input.max=String(maxQuantity());input.step='1';input.value=String(trim?Math.min(Number(input.max),paperConfig.adjustment_quantity||1):size);input.disabled=!trim;input.setAttribute('aria-label','Exit quantity');
  const remaining=document.createElement('p');const updateRemaining=()=>{remaining.textContent=(zh?'成交后剩余：':'Remaining after fill: ')+Math.max(0,size-Number(input.value));};input.oninput=updateRemaining;updateRemaining();
  const cancel=document.createElement('button');cancel.textContent=zh?'返回':'Cancel';cancel.onclick=()=>addDialog.close();
  const submit=document.createElement('button');submit.textContent=priced?(zh?'挂限价退出单':'Place limit exit'):trim?(zh?'确认减仓':'Confirm trim'):(zh?'确认平仓':'Confirm close');
  submit.onclick=()=>{const quantity=Number(input.value);if(!Number.isSafeInteger(quantity)||quantity<1||quantity>maxQuantity())return input.reportValidity();
   if(cid!==paperCID||ref!==paperConfig.order_ref||epoch!==paperConfig.web_account_epoch||position!==paperConfig.position||exitReason(trim,priced)){addDialog.close();return validation('Position changed; reopen exit menu');}
   const exitPrice=manual?limit.read():price;if(priced&&exitPrice===null)return;
   const fullLimitTrim=fullOptionTrim&&quantity===size;
   addDialog.close();paperAction({action:trim?'trim':'close',quantity,expected_ref:ref,expected_position:position,...(priced?{exit_type:'LMT',exit_price:exitPrice}:{}),...(fullLimitTrim?{full_limit_trim:true}:{})});
  };
  const footer=document.createElement('footer');footer.append(cancel,submit);addDialog.append(title,detail);if(limit)addDialog.append(limit.label);addDialog.append(input,remaining,footer);addDialog.showModal();
 }
 function menuContractName(){
  const packet=countdownPacket,raw=packet?.local_symbol||packet?.symbol||'';
  if(packet?.security_type!=='OPT')return raw;
  const option=String(raw).match(/^(.+?)\s*(\d{2})(\d{2})(\d{2})([CP])(\d{8})$/);
  if(!option)return raw;
  const [,symbol,year,month,day,right,strike]=option;
  return `${symbol.trim()} · ${month}/${day}/${year} · ${Number(strike)/1000}${right}`;
 }
 function orderItems(price,append,direct=false,manual=false){
  const updates=[],contract=paperCID,epoch=paperConfig.web_account_epoch,group=paperConfig.group_id;
  const sameGroup=()=>contract===paperCID&&epoch===paperConfig.web_account_epoch&&group===paperConfig.group_id;
  const position=paperConfig.position,ref=paperConfig.order_ref;
  const manualContext=()=>!!position&&position===paperConfig.position&&ref===paperConfig.order_ref&&
   !!epoch&&countdownPacket?.con_id===contract&&countdownPacket.account_epoch===epoch&&countdownPacket.security_type==='OPT';
  if(manual&&!manualContext())return ()=>{};
  const choices=manual?[{side:1,type:'LMT',label:'Buy Limit'},{side:-1,type:'LMT',label:'Sell Limit'}]:priceOrderChoices(price,previous.at(-1)?.close);
  for(const choice of choices){
   const adding=!!paperConfig.position;
   const reducing=adding&&choice.side!==Math.sign(paperConfig.position);
   const reduceReason=()=>exitReason(Math.abs(paperConfig.position)>1,true)||(choice.type!=='LMT'?'Priced stop exits are not supported; choose a limit price':'');
   const disabled=adding?(reducing?!!reduceReason():!addAllowed(choice)):(!canRecoverPriceOrder()&&(!paperConfig.enabled||paperConfig.active))||paperConfig.busy||ovtStopBlocked(choice.type);
   const quantity=adding?(paperConfig.adjustment_quantity||1):qty;
   const choiceLabel=choice.label;
   const b=append(`${reducing?(Math.abs(paperConfig.position)===1?'Close · ':'Trim · '):adding?'Add · ':''}${choiceLabel} ${quantity} ${menuContractName()}${manual?'…':' @ '+priceText(price)}`,()=>{if(sameGroup()&&(!manual||manualContext()))choosePriceOrder(choice,price,qty,direct,manual);},disabled,adding?null:{quantities:[1,2,3,4].filter(n=>n<=priceMenuLimit()),choose:n=>{if(sameGroup()&&!paperConfig.position)choosePriceOrder(choice,price,n,direct);}},choice.side);
   if(b)updates.push(()=>{const changed=!sameGroup()||(manual&&!manualContext())||adding!==!!paperConfig.position||quantity!==(adding?(paperConfig.adjustment_quantity||1):qty);const reason=changed?'Chart or quantity changed; reopen menu':ovtStopBlocked(choice.type)?'OVT supports limit orders only':!adding&&canRecoverPriceOrder()?'':!paperConfig.enabled?(paperConfig.trading_block_reason||'Waiting for verified order status'):paperConfig.busy?'Order request in progress':paperConfig.active&&!adding?'An entry order is already working':reducing?reduceReason():adding&&!addAllowed(choice)?'Position is not ready for this add order':'';b.disabled=!!reason;b.style.opacity=reason?'.4':'1';b.title=reason;let note=b.querySelector('small');if(reason&&!note){note=document.createElement('small');note.style.cssText='display:block;max-width:270px;white-space:normal;margin-top:5px;font-size:11px';b.append(note);}if(note){note.textContent=reason;note.hidden=!reason;}});

  }
  const refresh=()=>updates.forEach(update=>update());refresh();return refresh;
 }
 priceAdd.onclick=e=>{
  if(nativeTradingLocked()||!paperConfig.position)return originalPriceClick(e);
  e.stopPropagation();
  if(!priceMenu.hidden){closePriceMenu();return;}
  const price=cursorOrderPrice;priceMenu.replaceChildren();appendPriceAlert(price);
  orderItems(price,(label,run,disabled)=>{const b=document.createElement('button');b.textContent=label;b.disabled=disabled;b.style.cssText='display:block;min-height:44px;padding:12px;background:transparent;color:inherit;border:0';b.onclick=()=>{closePriceMenu();run();};priceMenu.append(b);});
  priceMenu.hidden=false;priceMenu.style.top=Math.max(35,Math.min(parseFloat(priceAdd.style.top)+24,innerHeight-priceMenu.offsetHeight-32))+'px';
 };
 window.cancelNativeOrderGestures=()=>{cancelAddDrag();if(exitGesture)clearExitGesture();if(addDialog.open)addDialog.close();};
 window.wheelOrderItems=orderItems;
})();
