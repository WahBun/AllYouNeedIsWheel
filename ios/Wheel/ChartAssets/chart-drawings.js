// Independent analysis drawings; never connected to broker order actions.
(()=>{
const tools=[['trend','Trendline','╱',2],['info','Info line','↗',2],['hray','Horizontal ray','⊢',1],['channel','Parallel channel','∥',3],['fib','Fib retracement','☰',2],['fibext','Trend-based fib extension','≋',3],['long','Long position','L',1],['short','Short position','S',1],['range','Price range','↕',2],['highlight','Highlighter','▰',0],['arrow','Arrow','➚',2],['up','Arrow mark up','⇧',1],['down','Arrow mark down','⇩',1],['rect','Rectangle','□',2],['path','Path','⌁',0],['triangle','Triangle','△',3],['curve','Curve','∿',3],['text','Text','T',1],['note','Note','▣',1],['price','Price note','$',2]];
const referenceOrder=['fib','hray','trend','text','long','up','price','arrow','triangle','info','channel','rect','fibext','path','range','curve','highlight','note','down','short'];
let toolStyles={};
const fibLevels={retracement:[0,.382,.5,1],mm:[0,1,1.5,2,2.5,3]};
const originalFibLevels=[0,.382,.5,1,1.5,2,2.5,3];
let stayInDrawingMode=false;
let order=[...referenceOrder],magnet='weak',snapFeedback=null,ghost=null,gesture=null,cursor=null;
const iconPaths={trend:'M4 20L20 4',info:'M4 20L20 4M14 4h6v6M14 17h7v5h-7z',hray:'M4 12h18M4 10v4',channel:'M3 15L17 3M7 21L21 9',fib:'M3 4h18M3 9h18M3 15h18M3 21h18',fibext:'M3 10L10 4L16 8M3 13h18M3 17h18M3 21h18',long:'M6 3h16M3 16.5h19M6 21h16M11 7v6h5',short:'M6 3h16M3 7.5h19M6 21h16M16 11.5C14.5 9.8 10.5 10.2 10.5 12.3C10.5 14.7 16.5 13.5 16.5 16C16.5 18.3 12.3 18.7 10.5 17',range:'M12 3v18M8 7l4-4 4 4M8 17l4 4 4-4M3 3h18M3 21h18',highlight:'M4 18L15 3l6 5L10 22zM2 22h12',arrow:'M4 20L20 4M12 4h8v8',up:'M12 3l9 10h-6v8H9v-8H3z',down:'M12 21L3 11h6V3h6v8h6z',rect:'M4 4h16v16H4z',path:'M2 18l6-8 6 5 8-12M16 3h6v6',triangle:'M4 3l16 17H4z',curve:'M3 21Q3 3 21 3',text:'M3 4h18M12 4v17M8 21h8',note:'M3 3h18v14h-7l-5 5v-5H3zM7 7h10M12 7v7',price:'M3 3h18v14H3zM12 17v5M15 6H9v4h6v4H9M12 4v12'};
function toolButton(t,fn){const b=button('',t[1],fn);const icon=element('svg',{viewBox:'0 0 24 24',width:22,height:22,fill:'none',stroke:'currentColor','stroke-width':1.2,'stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':'true'},b);element('path',{d:iconPaths[t[0]]},icon);if(t[0]==='long'||t[0]==='short'){for(const cy of [3,21])element('circle',{cx:4,cy,r:1.7},icon);}return b;}
const orderedTools=()=>order.map(id=>tools.find(t=>t[0]===id)).filter(Boolean);
const ns='http://www.w3.org/2000/svg';let revision=0;let drawings=[],favorites=tools.map(t=>t[0]),selected=null,active=null,draft=null,loadedKey=null,drag=null,undo=[],redo=[],historyBefore=null,collapsed=true,locked=false,hidden=false,toolsVisible=false,toolbarMoved=false;
const style=document.createElement('style');style.textContent=`#tv-attr-logo{z-index:20!important;touch-action:manipulation}body.draw-tools-hidden #draw-menu,body.draw-tools-hidden #draw-magnet,body.draw-tools-hidden #draw-hint{display:none!important}#draw-svg{position:absolute;inset:0;z-index:2;pointer-events:none;overflow:hidden;touch-action:none;transform:translateZ(0);isolation:isolate}#draw-touch{position:absolute;inset:0 50px 30px 0;z-index:7;touch-action:none;display:none}#draw-toolbar{position:absolute;top:80px;bottom:66px;left:0;z-index:10;display:flex;flex-direction:column;max-height:calc(100% - 42px);max-width:calc(100% - 60px);background:#242625ed;color:#eee;border:1px solid #555;border-radius:0 6px 6px 0;box-shadow:none;padding:3px;align-items:center}#draw-toolbar button,#draw-menu button,#draw-editor button,#draw-properties button,#draw-magnet button{color:inherit;background:transparent;border:0;min-width:36px;height:38px;font:16px -apple-system;border-radius:4px}#draw-toolbar button.on{background:#52675f}#draw-toolbar>button{flex-shrink:0}#draw-favorites{display:flex;flex-direction:column;overflow-y:auto;overflow-x:hidden;flex:1;min-height:0;width:36px;overscroll-behavior:contain}#draw-favorites,#draw-properties{scrollbar-width:none}#draw-favorites::-webkit-scrollbar,#draw-properties::-webkit-scrollbar{display:none;width:0;height:0}#draw-favorites button{flex-shrink:0;width:36px}#draw-menu{position:absolute;top:86px;left:5px;max-height:55%;width:246px;box-sizing:border-box;max-width:calc(100% - 60px);overflow:auto;z-index:11;background:#252726;color:#eee;border:1px solid #555;border-radius:8px;padding:6px;display:none}#draw-properties{position:static;display:none;flex-direction:column;align-items:center;gap:0;flex:0 1 auto;min-height:0;overflow-y:auto;max-height:45%;width:36px;padding:4px 0;margin:3px 0;border:0;border-top:1px solid #777;border-bottom:1px solid #777;background:#35413d;color:#a9d5df}#draw-properties button{flex-shrink:0;font-size:13px;height:32px;-webkit-tap-highlight-color:transparent}#draw-properties input{width:28px;height:28px;padding:0;border:0;background:none}#draw-toolbar button svg{display:block;margin:auto}#draw-magnet{position:absolute;left:8px;bottom:72px;z-index:13;display:none;align-items:center;background:#252726ee;color:#eee;border:1px solid #555;border-radius:7px;padding:2px;box-shadow:0 2px 6px #0003}#draw-magnet button.on{background:#eef1ed;color:#202423}#draw-menu button{height:34px;min-width:30px;font-size:13px}#draw-menu .magnet-modes{display:flex;gap:2px;padding-bottom:4px}#draw-menu .magnet-modes button{flex:1;min-width:0;font-size:11px;padding:0 3px}#draw-menu .row{display:flex;align-items:center}#draw-menu .name{font-size:13px;flex:1;text-align:left}#draw-menu .star{color:#ead89a}#draw-editor{position:absolute;left:12px;right:60px;top:100px;z-index:12;padding:10px;background:#252726;color:#fff;border-radius:7px;display:none}#draw-editor input{width:100%;font-size:16px;padding:8px}#draw-hint{position:absolute;left:8px;bottom:35px;background:#252726dc;color:#fff;font-size:11px;padding:4px;z-index:8;pointer-events:none;display:none}`;document.head.append(style);
const revealStyle=document.createElement('style');revealStyle.textContent=`
#draw-cursor-price{position:absolute;right:0;top:0;width:var(--axis-width,50px);box-sizing:border-box;transform:translateY(-50%);padding:2px 1px;border-radius:2px;background:#2878dc;color:#fff;text-align:center;white-space:nowrap;font:500 11px/16px -apple-system,BlinkMacSystemFont,sans-serif;font-variant-numeric:tabular-nums;pointer-events:none;z-index:8}
body.axis-left #draw-cursor-price{left:0;right:auto}
body.draw-price-active #price-order-add,body.draw-price-active #crosshair-price-label{visibility:hidden}
#draw-toolbar{clip-path:inset(0);opacity:1;visibility:visible;transition:clip-path .16s ease-out,opacity .16s ease-out,visibility 0s}
#draw-hint[data-tool="path"]{left:54px;bottom:62px;max-width:calc(100% - 114px);line-height:1.25}
body>#draw-properties{position:absolute;top:clamp(4px,10%,60px);left:4px;z-index:11;flex-direction:row;align-items:center;max-width:calc(100% - 12px);width:max-content;max-height:40px;box-sizing:border-box;overflow-x:auto;overflow-y:hidden;gap:2px;padding:3px;margin:0;border:1px solid #555;border-radius:6px;background:#242625f5;color:#eee}
body>#draw-properties button{min-width:30px;width:30px}
.fib-preset{position:relative;display:grid;place-items:center;flex:none;width:36px;height:32px;font:600 10px -apple-system,sans-serif;cursor:pointer}
.fib-preset select{position:absolute;inset:0;width:100%;height:100%;opacity:0;cursor:pointer}
.fib-preset:focus-within{outline:1px solid currentColor;outline-offset:-2px}
#draw-properties button[data-path-end][aria-pressed="true"]{background:#52675f}
body.draw-tools-hidden #draw-toolbar{clip-path:inset(100% 0 0);opacity:0;visibility:hidden;pointer-events:none;transition:clip-path .16s ease-out,opacity .16s ease-out,visibility 0s .16s}
@media(hover:hover){#draw-favorites button:not(.on):hover{background:#373b3a}}
#draw-favorites button:focus-visible{outline:2px solid #aad7d1;outline-offset:-2px}
#draw-favorites button:active{box-shadow:inset 0 0 0 1px #aad7d1}
@media(prefers-reduced-motion:reduce){#draw-toolbar,body.draw-tools-hidden #draw-toolbar{transition:none}}
`;document.head.append(revealStyle);
let toolsPreview=false,toolsLeaveTimer=null,suppressLogoHover=false;
const toolsShown=()=>toolsVisible||toolsPreview;
const inToolArea=target=>target instanceof Element&&!!target.closest('#tv-attr-logo,#draw-toolbar,#draw-menu,#draw-magnet,#draw-editor,#draw-text-properties,#draw-text-input,#draw-line-width,#draw-sync-menu');
function clearToolsPreview(){clearTimeout(toolsLeaveTimer);toolsPreview=false;syncToolVisibility();}
function pinTools(){if(!toolsPreview||toolsVisible)return;toolsVisible=true;toolsPreview=false;clearTimeout(toolsLeaveTimer);syncToolVisibility();save(false);}

let svg=document.createElementNS(ns,'svg');svg.id='draw-svg';document.body.append(svg);
const touch=document.createElement('div');touch.id='draw-touch';document.body.append(touch);
const toolbar=document.createElement('div');toolbar.id='draw-toolbar';document.body.append(toolbar);
const menu=document.createElement('div');menu.id='draw-menu';document.body.append(menu);
const editor=document.createElement('div');editor.id='draw-editor';editor.innerHTML='<input maxlength="120" aria-label="Drawing text" placeholder="Text"><button id="draw-save">Save</button><button id="draw-cancel">Cancel</button>';document.body.append(editor);
const properties=document.createElement('div');properties.id='draw-properties';document.body.append(properties);
const hint=document.createElement('div');hint.id='draw-hint';document.body.append(hint);
let textEdit=null,textOpeningClick=null,textPanelPosition=null;
const textInput=document.createElement('textarea');textInput.id='draw-text-input';textInput.placeholder='Add text';textInput.setAttribute('aria-label','Drawing text');textInput.spellcheck=false;document.body.append(textInput);
const textProperties=document.createElement('div');textProperties.id='draw-text-properties';textProperties.setAttribute('role','toolbar');textProperties.setAttribute('aria-label','Text formatting');document.body.append(textProperties);
const textStyle=document.createElement('style');textStyle.textContent=`
#draw-text-input{position:absolute;display:none;z-index:12;resize:none;overflow:auto;box-sizing:border-box;border:1px solid #2962ff;border-radius:0;padding:2px;margin:0;outline:1px solid #2962ff;background:#ffffff0a;caret-color:#171919;white-space:pre-wrap;overflow-wrap:anywhere;word-break:break-all;touch-action:auto;user-select:text;-webkit-user-select:text}
#draw-text-input::placeholder{color:inherit;opacity:.65}
#draw-text-properties{position:absolute;display:none;align-items:center;gap:2px;max-width:calc(100% - 8px);padding:3px;z-index:14;border:1px solid #555;border-radius:6px;background:#242625f5;color:#eee;box-shadow:0 2px 6px #0003}
#draw-text-properties button,#draw-text-properties select{min-width:28px;height:32px;padding:0 5px;border:0;border-radius:3px;background:transparent;color:inherit;font:14px -apple-system}
#draw-text-properties button[aria-pressed=true]{background:#52675f}#draw-text-properties button:disabled{opacity:.4}#draw-text-properties input[type=color]{width:28px;height:28px;padding:2px;border:0;background:transparent}#draw-text-properties select{width:48px;background:#303332}
`;document.head.append(textStyle);
const textSize=d=>Number.isFinite(d.fontSize)&&d.fontSize>=8&&d.fontSize<=72?d.fontSize:14;
const textColor=d=>/^#[0-9a-f]{6}$/i.test(d.color||'')?d.color:'#f3efdc';
const textFont=d=>`${d.italic===false?'normal':'italic'} ${d.bold===false?400:600} ${textSize(d)}px -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif`;
// Cache measurements: positioning runs every animation frame, text layout need not.
let textLayoutCache=null,textResize=null;
const textResizeHandle=button('','Resize text box',()=>{});textResizeHandle.id='draw-text-resize';
textResizeHandle.style.cssText='position:absolute;display:none;width:16px;height:16px;padding:0;z-index:13;border:2px solid #2962ff;background:#e8eef8;cursor:nwse-resize;touch-action:none';document.body.append(textResizeHandle);
function textLayout(d,value=String(d.text||'Text')){
 const font=textFont(d),width=Number.isFinite(d.textWidth)?Math.max(50,Math.min(4000,d.textWidth)):null;
 const key=JSON.stringify([font,width,d.textHeight,value]);if(textLayoutCache?.key===key)return textLayoutCache;
 const ctx=(textLayout.canvas||(textLayout.canvas=document.createElement('canvas'))).getContext('2d');ctx.font=font;
 const rows=[];let measured=0;
 for(const line of value.split('\n')){
  if(!width){rows.push(line);measured=Math.max(measured,ctx.measureText(line).width);continue;}
  let row='';
  for(const char of Array.from(line)){const next=row+char;if(row&&ctx.measureText(next).width>width-6){rows.push(row);row=char;}else row=next;}
  rows.push(row);
 }
 return textLayoutCache={key,rows,width:width||Math.max(100,measured+12),height:Math.max(textSize(d)*1.25+6,rows.length*textSize(d)*1.25+6,Number.isFinite(d.textHeight)?Math.min(4000,d.textHeight):0)};
}
textResizeHandle.onpointerdown=e=>{
 const d=textDrawing();if(!d||locked||d.locked||e.button!==0)return;e.preventDefault();e.stopPropagation();
 const r=textEdit?textInput.getBoundingClientRect():{width:textLayout(d).width,height:textLayout(d).height};
 if(!textEdit)remember();textResize={d,x:e.clientX,y:e.clientY,width:r.width,height:r.height};textResizeHandle.setPointerCapture(e.pointerId);
};
textResizeHandle.onpointermove=e=>{if(!textResize)return;const r=textResize;r.d.textWidth=Math.max(50,Math.min(4000,r.width+e.clientX-r.x));r.d.textHeight=Math.max(textSize(r.d)*1.25+6,Math.min(4000,r.height+e.clientY-r.y));revision++;positionTextControls();};
textResizeHandle.onpointerup=textResizeHandle.onpointercancel=()=>{if(!textResize)return;const editing=!!textEdit;textResize=null;if(!editing)save();else textInput.focus({preventScroll:true});};
function textDrawing(){return textEdit?.value||drawings.find(d=>d.id===selected&&d.type==='text');}
function beginTextEdit(d,isNew=false,touchPointer=null){
 if(locked||d.locked)return;
 if(textEdit)finishTextEdit();
 textOpeningClick=touchPointer===null?null:{pointer:touchPointer,until:performance.now()+500};
 textEdit={id:d.id,key:loadedKey,isNew,value:clone(d)};if(isNew)textEdit.value.textWidth=Math.min(300,Math.max(50,plotRight()-plotLeft()-8));selected=d.id;active=null;gesture=null;ghost=null;cursor=null;touch.style.display='none';hint.style.display='none';
 textInput.value=d.text||'';textInput.style.display='block';revision++;renderToolbar();positionTextControls();textInput.focus({preventScroll:true});textInput.setSelectionRange(textInput.value.length,textInput.value.length);textInput.scrollTop=textInput.scrollHeight;
}
function finishTextEdit(cancel=false,repeatTool=true){
 const edit=textEdit;if(!edit)return;textEdit=null;textInput.style.display='none';
 if(edit.key===loadedKey&&!locked&&!edit.value.locked&&!cancel){
  const value={...edit.value,text:textInput.value.replace(/\r/g,'')};
  if(value.text.trim()){
   const index=drawings.findIndex(d=>d.id===edit.id);
   if(edit.isNew&&drawings.length<200){remember();drawings.push(value);selected=value.id;rememberStyle(value);}
   else if(!edit.isNew&&index>=0&&JSON.stringify(drawings[index])!==JSON.stringify(value)){remember();drawings[index]=value;rememberStyle(value);}
  }
 }
 if(edit.isNew){
  draft=null;const placed=drawings.some(d=>d.id===edit.id);
  if(!placed)selected=null;
  if(placed&&repeatTool&&stayInDrawingMode){revision++;choose('text');return;}
 }
 revision++;renderToolbar();
}
function changeTextStyle(key,value){
 const d=textDrawing();if(!d||locked||d.locked)return;
 if(!textEdit)remember();d[key]=value;
 if(!textEdit)rememberStyle(d);revision++;renderTextProperties();positionTextControls();if(textEdit)textInput.focus({preventScroll:true});
}
function renderTextProperties(){
 const d=textDrawing();textProperties.replaceChildren();textProperties.style.display=d&&!active?'flex':'none';if(!d||active)return;
 const disabled=locked||d.locked;
 const grip=button('⠿','Move text toolbar',()=>{});grip.style.cursor='move';draggable(grip,textProperties);textProperties.append(grip);
 const color=document.createElement('input');color.type='color';color.value=textColor(d);color.setAttribute('aria-label','Text color');color.disabled=disabled;color.onchange=()=>changeTextStyle('color',color.value);textProperties.append(color);
 const size=document.createElement('select');size.setAttribute('aria-label','Font size');for(const n of [...new Set([10,12,14,16,18,20,24,28,32,40,48,textSize(d)])].sort((a,b)=>a-b)){const o=document.createElement('option');o.value=String(n);o.textContent=String(n);size.append(o);}size.value=String(textSize(d));size.disabled=disabled;size.onchange=()=>changeTextStyle('fontSize',Number(size.value));textProperties.append(size);
 for(const [key,label] of [['bold','Bold'],['italic','Italic']]){const control=button(key==='bold'?'B':'I',label,()=>changeTextStyle(key,textDrawing()?.[key]===false));control.style.fontWeight=key==='bold'?'700':'400';control.style.fontStyle=key==='italic'?'italic':'normal';control.setAttribute('aria-pressed',String(d[key]!==false));control.disabled=disabled;textProperties.append(control);}
 const edit=button(textEdit?'✓':'T',textEdit?'Done editing text':'Edit drawing text',()=>textEdit?finishTextEdit():beginTextEdit(d));edit.disabled=disabled;textProperties.append(edit);
 if(!textEdit)textProperties.append(drawingSyncButton(d));
 if(textEdit)textProperties.append(button('×','Cancel text edit',()=>finishTextEdit(true)));
 else {textProperties.append(lockButton(!!d.locked,'Lock selected drawing',()=>{if(locked)return;remember();d.locked=!d.locked;save();renderTextProperties();}));const remove=button('⌫','Delete drawing',deleteSelected);remove.disabled=disabled;textProperties.append(remove);}
}
function positionTextControls(){
 const d=textDrawing();if(!d||!d.p[0]){textResizeHandle.style.display='none';return;}const a=xy(d.p[0]);if(!a){textResizeHandle.style.display='none';return;}
 const size=textSize(d),lineHeight=size*1.25;
 const v=window.visualViewport,viewLeft=v?.offsetLeft||0,viewTop=v?.offsetTop||0,viewRight=Math.min(innerWidth,viewLeft+(v?.width||innerWidth)),viewBottom=Math.min(innerHeight-30,viewTop+(v?.height||innerHeight));
 const left=Math.max(plotLeft()+4,viewLeft+4),right=Math.min(plotRight()-4,viewRight-4);
 const layout=textLayout(d,textEdit?textInput.value:String(d.text||'Text'));
 if(textEdit){textInput.style.font=textFont(d);textInput.style.lineHeight=lineHeight+'px';textInput.style.color=textColor(d);
 const w=Math.min(layout.width,Math.max(50,right-left)),h=Math.min(layout.height,Math.max(lineHeight+6,viewBottom-viewTop-56));
 textInput.style.width=w+'px';textInput.style.height=h+'px';textInput.style.left=Math.max(left,Math.min(a.x-3,right-w))+'px';textInput.style.top=Math.max(viewTop+42,Math.min(a.y-size-3,viewBottom-h-4))+'px';}
 const box=textEdit?textInput.getBoundingClientRect():{right:a.x-3+layout.width,bottom:a.y-size-3+layout.height};
 textResizeHandle.style.display=!locked&&!d.locked&&!active&&!hidden?'block':'none';
 textResizeHandle.style.left=Math.max(left,Math.min(box.right-8,right-16))+'px';textResizeHandle.style.top=Math.max(viewTop+4,Math.min(box.bottom-8,viewBottom-16))+'px';
 if(textProperties.style.display!=='none'){const r=textEdit?textInput.getBoundingClientRect():{left:a.x,top:a.y-size,bottom:a.y+lineHeight};const w=textProperties.offsetWidth,h=textProperties.offsetHeight;let top=textPanelPosition?.top??r.top-h-8;if(!textPanelPosition&&top<viewTop+4)top=r.bottom+8;textProperties.style.left=Math.max(viewLeft+4,Math.min(textPanelPosition?.left??r.left,viewRight-w-4))+'px';textProperties.style.top=Math.max(viewTop+4,Math.min(top,viewBottom-h-4))+'px';if(!textPanelPosition)textPanelPosition={left:textProperties.offsetLeft,top:textProperties.offsetTop};}
}
textInput.oninput=()=>{if(textEdit){textEdit.value.text=textInput.value;revision++;positionTextControls();}};
textInput.onkeydown=e=>{e.stopPropagation();if(e.isComposing)return;if(e.key==='Escape'||e.key==='Enter'&&(e.metaKey||e.ctrlKey)){e.preventDefault();finishTextEdit(false,e.key!=='Escape');}};
textInput.onblur=()=>setTimeout(()=>{if(textEdit&&!textProperties.contains(document.activeElement)&&document.activeElement!==textInput&&document.activeElement!==textResizeHandle&&!textResize)finishTextEdit();},0);
textProperties.addEventListener('pointerdown',e=>{if(e.target.closest('button'))e.preventDefault();});
document.addEventListener('pointerdown',e=>{if(textEdit&&!e.target.closest?.('#draw-text-input,#draw-text-properties,#draw-text-resize'))finishTextEdit();},true);
document.addEventListener('click',e=>{if(textOpeningClick&&e.pointerType==='touch'&&e.pointerId===textOpeningClick.pointer&&performance.now()<textOpeningClick.until){textOpeningClick=null;e.preventDefault();e.stopImmediatePropagation();}},true);
window.visualViewport?.addEventListener('resize',positionTextControls);
window.visualViewport?.addEventListener('scroll',positionTextControls);

function actionIconButton(kind,title,fn){
 const b=button('',title,fn);
 const icon=element('svg',{viewBox:'0 0 24 24',width:22,height:22,fill:'none',stroke:'currentColor','stroke-width':1.3,'stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':'true',style:'display:block;margin:auto'},b);
 const paths={undo:'M9 5 4 10l5 5M4 10h9a6 6 0 0 1 6 6v3',delete:'M9 5h12v14H9L3 12zM12 9l6 6M18 9l-6 6',eye:'M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z'};
 element('path',{d:paths[kind==='eyeOff'?'eye':kind]},icon);
 if(kind==='eye'||kind==='eyeOff')element('circle',{cx:12,cy:12,r:3},icon);
 if(kind==='eyeOff')element('path',{d:'m3 3 18 18'},icon);
 b.style.webkitTapHighlightColor='transparent';return b;
}
function lockButton(isLocked,title,fn){
 const b=button('',title,fn);b.setAttribute('aria-pressed',String(isLocked));
 b.style.cssText='color:'+ (isLocked?'#242625':'#eee')+';background:'+(isLocked?'#eef1ed':'transparent')+';-webkit-tap-highlight-color:transparent';
 const icon=element('svg',{viewBox:'0 0 24 24',width:22,height:22,fill:'none',stroke:'currentColor','stroke-width':1.3,'stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':'true',style:'display:block;margin:auto'},b);
 element('rect',{x:5,y:10,width:14,height:11,rx:2},icon);
 element('path',{d:isLocked?'M8 10V7a4 4 0 0 1 8 0v3':'M8 10V7a4 4 0 0 1 8 0M12 15v2'},icon);
 if(isLocked)element('path',{d:'M12 15v2'},icon);
 return b;
}
function button(text,title,fn){const b=document.createElement('button');b.textContent=text;b.title=title;b.setAttribute('aria-label',title);b.onclick=e=>{e.stopPropagation();if(b.dataset.dragged==='1'){b.dataset.dragged='0';return;}fn()};return b;}
let syncState={revision:0,pending:[],migrated:false},syncBaseline=[],syncBusy=false,syncGeneration=0;
const drawingOperationID=()=>Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,'0')).join('');
const clone=v=>JSON.parse(JSON.stringify(v));
const syncCID=()=>Number(String(loadedKey||'').match(/(?:-|:)(\d+)$/)?.[1]);
function queueDrawingChanges(){
 const before=new Map(syncBaseline.map(d=>[d.id,d])),after=new Map(drawings.map(d=>[d.id,d]));
 for(const id of new Set([...before.keys(),...after.keys()]))if(JSON.stringify(before.get(id))!==JSON.stringify(after.get(id)))syncState.pending.push({op:drawingOperationID(),id,base:syncState.revision,kind:after.has(id)?'put':'delete',value:after.get(id)});
 syncBaseline=clone(drawings);
}
// Pane sharing and interval visibility are independent properties of the saved drawing.
const sharingMode=d=>['primary','local','timeframe'].includes(d?.sharing)?'primary':'global';
let primaryDrawingPane=true;
const drawingVisible=d=>(sharingMode(d)==='global'||primaryDrawingPane)&&
 (!d.visibleInterval||d.visibleInterval===countdownPacket?.interval);
function drawingIntervalLabel(minutes){
 return ({1440:'1D',10080:'1W',43200:'1M'})[minutes]||(minutes%60===0?(minutes/60)+'h':minutes+'m');
}
const visibleDrawings=()=>drawings.filter(drawingVisible);
function normalizeDrawingScope(d){
 if(!['local','layout','timeframe'].includes(d.sharing))return {...d};
 const value={...d,sharing:sharingMode(d)};delete value.pane;delete value.timeframe;return value;
}
const validDrawing=d=>d&&typeof d.id==='string'&&tools.some(t=>t[0]===d.type)&&Array.isArray(d.p)&&d.p.length<=400&&d.p.every(p=>Number.isFinite(p.time)&&Number.isFinite(p.price)&&p.price>0);
function legacyScopedDrawings(){
 const key='wheel.scoped-drawings:'+(window.frameElement?.dataset.drawingLayout||'native')+':'+loadedKey;
 try{const value=JSON.parse(localStorage.getItem(key)||'{}');return value&&typeof value==='object'?Object.values(value).filter(validDrawing):[];}catch{return [];}
}
function restoreDrawingScopes(){
 // Import old device-local annotations without overwriting server edits or tombstones.
 // Keep the old local store as a recovery copy; import is idempotent by drawing ID.
 const imported=new Set(syncState.scopeImports||[]),deleted=new Set(syncState.pending.filter(op=>op.kind==='delete').map(op=>op.id));
 const legacy=legacyScopedDrawings().filter(d=>!imported.has(d.id)&&!deleted.has(d.id)),local=drawings.filter(d=>['local','layout'].includes(d.sharing));
 const imports=new Map([...legacy,...local,...(!syncState.migrated?drawings:[])].map(d=>[d.id,d]));
 drawings=[...new Map([...legacy,...drawings].map(d=>[d.id,normalizeDrawingScope(d)])).values()];
 syncState.pending=syncState.pending.map(op=>op.value?{...op,value:normalizeDrawingScope(op.value)}:op);
 const pending=new Set(syncState.pending.map(op=>op.id));
 for(const d of imports.values())if(!pending.has(d.id))syncState.pending.push({op:drawingOperationID(),id:d.id,base:0,kind:'import',value:normalizeDrawingScope(d)});
 syncState.scopeImports=[...new Set([...imported,...legacy.map(d=>d.id),...local.map(d=>d.id)])];
 syncState.migrated=true;syncBaseline=clone(drawings);save(false);
}
function clearHiddenSelection(){
 if(!selected||drawings.some(d=>d.id===selected&&drawingVisible(d)))return;
 if(textEdit)finishTextEdit(true);
 selected=null;drag=null;editor.style.display='none';closeDrawingSyncMenu();
}
window.setDrawingPaneRole=primary=>{
 if(primaryDrawingPane===primary)return;primaryDrawingPane=primary;
 clearHiddenSelection();revision++;renderToolbar();
};
const syncMenu=document.createElement('div');syncMenu.id='draw-sync-menu';syncMenu.setAttribute('role','menu');syncMenu.style.cssText='display:none;position:absolute;z-index:24;min-width:155px;max-height:calc(100% - 8px);overflow-y:auto;box-sizing:border-box;padding:4px;background:#252726;color:#eee;border:1px solid #555;border-radius:6px;box-shadow:0 2px 8px #0004';document.body.append(syncMenu);
function closeDrawingSyncMenu(){syncMenu.style.display='none';}
function drawingSyncButton(d){
 const paneChoices=[['primary','Main chart only'],['global','All charts']];
 const label=paneChoices.find(([mode])=>mode===sharingMode(d))[1];
 const b=button('⇄','Drawing sync: '+label+(d.visibleInterval?' · '+drawingIntervalLabel(d.visibleInterval)+' only':''),()=>{
  syncMenu.replaceChildren();
  const interval=countdownPacket?.interval;
  function choices(name,options,selectedValue,apply){
   const group=document.createElement('div');group.setAttribute('role','group');group.setAttribute('aria-label',name);
   if(syncMenu.childElementCount)group.style.borderTop='1px solid #555';
   for(const [value,title] of options){
    const checked=value===selectedValue;
    const item=button((checked?'✓  ':'    ')+title,title,()=>{
     closeDrawingSyncMenu();
     const current=drawings.find(row=>row.id===d.id);
     if(!current||locked||current.locked||selected!==d.id||interval!==countdownPacket?.interval||!drawingVisible(current))return;
     const replacement=apply(current,value);
     if(!replacement)return;
     remember();drawings=drawings.map(row=>row.id===current.id?replacement:row);
     selected=replacement.id;clearHiddenSelection();save();renderToolbar();
    });
    item.setAttribute('role','menuitemradio');item.setAttribute('aria-checked',String(checked));
    item.style.cssText='display:block;width:100%;height:32px;text-align:left;background:transparent;color:inherit;border:0;border-radius:3px;padding:0 10px;font:13px -apple-system';
    group.append(item);
   }
   syncMenu.append(group);
  }
  choices('Charts',paneChoices,sharingMode(d),(current,mode)=>{
   if(sharingMode(current)===mode)return;
   // Horizontal ray alerts refer to the drawing ID.
   const replacement={...current,id:current.type==='hray'?current.id:drawingOperationID(),sharing:mode};
   delete replacement.pane;delete replacement.timeframe;
   return replacement;
  });
  if(Number.isSafeInteger(interval)&&interval>0){
   choices('Intervals',[[null,'All intervals'],[interval,drawingIntervalLabel(interval)+' only']],d.visibleInterval??null,(current,value)=>{
    if((current.visibleInterval??null)===value)return;
    const replacement={...current};
    if(value===null)delete replacement.visibleInterval;
    else replacement.visibleInterval=value;
    return replacement;
   });
  }
  syncMenu.style.display='block';const r=b.getBoundingClientRect();syncMenu.style.left=Math.max(4,Math.min(r.right+5,innerWidth-syncMenu.offsetWidth-4))+'px';syncMenu.style.top=Math.max(4,Math.min(r.top,innerHeight-syncMenu.offsetHeight-34))+'px';
 });b.disabled=locked||d.locked;b.setAttribute('aria-haspopup','menu');return b;
}
document.addEventListener('pointerdown',e=>{if(!e.target.closest?.('#draw-sync-menu,[aria-label^="Drawing sync:"]'))closeDrawingSyncMenu();},true);
document.addEventListener('keydown',e=>{if(e.key==='Escape')closeDrawingSyncMenu();});
window.addEventListener('resize',closeDrawingSyncMenu);
// Same-page peers receive idempotent operations immediately, without resetting tools.
const peerDrawingOps=new Map(),seenPeerOps=new Set();let peerDrawingTimer;
window.receivePeerDrawings=message=>{
 if(message.key!==loadedKey)return;
 for(const op of message.syncState?.pending||[])if(!seenPeerOps.has(op.op)){seenPeerOps.add(op.op);peerDrawingOps.set(op.op,clone(op));}
 if(seenPeerOps.size>4000)seenPeerOps.clear();
 clearTimeout(peerDrawingTimer);applyPeerDrawings();
};
function applyPeerDrawings(){
 if(!peerDrawingOps.size)return;
 if(drag||textResize||draft||gesture||(editor.style.display==='block'||textEdit)){peerDrawingTimer=setTimeout(applyPeerDrawings,50);return;}
 const pending=new Set(syncState.pending.map(o=>o.op)),merged=new Map(drawings.map(d=>[d.id,d]));
 for(const op of peerDrawingOps.values()){if(pending.has(op.op))continue;syncState.pending.push(op);if(op.kind==='delete')merged.delete(op.id);else if(op.value)merged.set(op.id,clone(op.value));}
 peerDrawingOps.clear();drawings=[...merged.values()];syncBaseline=clone(drawings);clearHiddenSelection();revision++;renderToolbar();
}
const nativeRequests=new Map();
window.receiveDrawingSync=message=>{const pending=nativeRequests.get(message.requestID);if(!pending)return;nativeRequests.delete(message.requestID);clearTimeout(pending.timer);message.error?pending.reject(Error(message.error)):pending.resolve(message.value);};
function drawingRequest(cid,operations){
 if(window.webkit?.messageHandlers.drawingSync)return new Promise((resolve,reject)=>{const requestID=drawingOperationID(),timer=setTimeout(()=>{nativeRequests.delete(requestID);reject(Error('Drawing sync timeout'));},15000);nativeRequests.set(requestID,{resolve,reject,timer});window.webkit.messageHandlers.drawingSync.postMessage({requestID,cid,operations});});
 return fetch('/api/chart-drawings/'+cid,{method:operations.length?'POST':'GET',cache:'no-store',headers:{'Content-Type':'application/json','X-All-You-Need-Is-Wheel':'1'},body:operations.length?JSON.stringify({operations}):undefined,signal:AbortSignal.timeout(15000)}).then(r=>{if(!r.ok)throw Error('Drawing sync '+r.status);return r.json();});
}
async function syncDrawings(){
 const cid=syncCID();if(!cid||syncBusy||document.hidden||drag||textResize||draft||gesture||(editor.style.display==='block'||textEdit))return;
 const generation=syncGeneration,sent=clone(syncState.pending);syncBusy=true;
 try{const result=await drawingRequest(cid,sent);if(generation!==syncGeneration||result.con_id!==cid)return;
 const sentIDs=new Set(sent.map(o=>o.op));syncState.pending=syncState.pending.filter(o=>!sentIDs.has(o.op));
 // Remote changes wait until a local gesture finishes; never overwrite a dragged line.
 if(drag||textResize||draft||gesture||textEdit){save(false);return;}
 syncState.revision=result.revision;
 const merged=new Map((result.drawings||[]).filter(validDrawing).map(d=>[d.id,normalizeDrawingScope(d)]));for(const op of syncState.pending){if(op.kind==='delete')merged.delete(op.id);else merged.set(op.id,op.value);}
 drawings=[...merged.values()];syncBaseline=clone(drawings);clearHiddenSelection();revision++;save(false);renderToolbar();
 }catch(error){console.debug('Drawing sync pending',error.message);}finally{syncBusy=false;}
}
setInterval(syncDrawings,3000);
let drawingSaveTimer=null,pendingDrawingSave=null;
function flushDrawingSave(){
 clearTimeout(drawingSaveTimer);drawingSaveTimer=null;
 if(pendingDrawingSave){window.webkit?.messageHandlers.drawingsChanged?.postMessage(pendingDrawingSave);pendingDrawingSave=null;}
}
function save(track=true){
 if(track){commitHistory();queueDrawingChanges();for(const op of syncState.pending)seenPeerOps.add(op.op);queueMicrotask(syncDrawings);}
 revision++;if(!loadedKey)return;
 // Freeze both payload and originating key; a later chart switch must not mix them.
 pendingDrawingSave=JSON.parse(JSON.stringify({key:loadedKey,drawings,favorites,collapsed,order,magnet,toolsVisible,toolStyles,locked,hidden,syncState}));
 window.webkit?.messageHandlers.drawingsChanged?.postMessage(pendingDrawingSave);
 clearTimeout(drawingSaveTimer);drawingSaveTimer=setTimeout(flushDrawingSave,2000);
}
window.addEventListener('pagehide',flushDrawingSave);
document.addEventListener('visibilitychange',()=>{if(document.hidden)flushDrawingSave();});
function pathOptions(value){
 const options={};
 for(const key of ['startArrow','endArrow','dotted']){
  if(typeof value[key]==='boolean')options[key]=value[key];
 }
 return options;
}
function rememberStyle(d){toolStyles[d.type]=JSON.parse(JSON.stringify({...(d.type==='fib'?toolStyles.fib:{}),color:d.color,width:d.width,dash:d.dash,...(d.type==='path'?pathOptions(d):{}),...(d.type==='text'?{fontSize:textSize(d),bold:d.bold!==false,italic:d.italic!==false}:{})}));save();}
function syncToolVisibility(){
 const shown=toolsShown();
 document.body.classList.toggle('draw-tools-hidden',!shown);
 // Keep one set of object controls, docked in the open rail or floating by itself.
 if(shown && properties.parentNode!==toolbar)toolbar.insertBefore(properties,toolRail);
 else if(!shown && properties.parentNode!==document.body)document.body.append(properties);
 const logo=document.getElementById('tv-attr-logo');
 if(logo){logo.setAttribute('role','button');logo.setAttribute('aria-label',toolsVisible?'Hide drawing tools':'Show drawing tools');logo.setAttribute('aria-pressed',String(toolsVisible));logo.setAttribute('aria-expanded',String(toolsShown()));logo.title=toolsVisible?'Hide drawing tools':'Show drawing tools';}
}
window.setPaneChrome=visible=>{
 document.body.classList.toggle('auxiliary-chrome-hidden',!visible);
 chart.applyOptions({layout:{attributionLogo:visible}});
 if(!visible){clearToolsPreview();if(toolsVisible)toggleToolVisibility();}
};
const paneStyle=document.createElement('style');paneStyle.textContent='body.auxiliary-chrome-hidden #option-quote,body.auxiliary-chrome-hidden #draw-toolbar,body.auxiliary-chrome-hidden #draw-menu,body.auxiliary-chrome-hidden #draw-magnet,body.auxiliary-chrome-hidden #draw-hint{display:none!important}';document.head.append(paneStyle);
window.resetChartView=()=>{
 if(!previous.length)return;
 activePriceScale().applyOptions({autoScale:true});
 const last=latestBarLogical();if(last===null)return;
 chart.timeScale().setVisibleLogicalRange({from:last-(displayOptions.nativeCompact?31:49),to:last+(displayOptions.nativeCompact?21:11)});
};
function toggleToolVisibility(){
 clearTimeout(toolsLeaveTimer);toolsPreview=false;suppressLogoHover=toolsVisible;
 if(toolsVisible){
  if(active||gesture||draft||drag)touch.onpointercancel?.();
  menu.style.display='none';closeLineWidthMenu();closeDrawingSyncMenu();
 }
 toolsVisible=!toolsVisible;
 if(toolsVisible){toolbarMoved=false;toolbar.style.left='0px';toolbar.style.top='80px';}
 syncToolVisibility();
 if(toolsVisible)requestAnimationFrame(clampPanels);
 save(false);
}
// Hover is transient; only an explicit click/touch/keyboard action pins the rail.
document.addEventListener('pointerover',e=>{
 if(e.pointerType!=='mouse'||e.buttons||!matchMedia('(any-hover: hover) and (any-pointer: fine)').matches)return;
 if(inToolArea(e.target))clearTimeout(toolsLeaveTimer);
 if(e.target.closest?.('#tv-attr-logo')&&!toolsVisible&&!toolsPreview&&!suppressLogoHover&&!document.body.classList.contains('auxiliary-chrome-hidden')){
  toolsPreview=true;syncToolVisibility();requestAnimationFrame(clampPanels);
 }
},true);
document.addEventListener('pointerout',e=>{
 if(e.pointerType!=='mouse'||!inToolArea(e.target)||inToolArea(e.relatedTarget))return;
 suppressLogoHover=false;
 if(toolsPreview&&!toolsVisible){clearTimeout(toolsLeaveTimer);toolsLeaveTimer=setTimeout(clearToolsPreview,150);}
},true);
document.addEventListener('pointerdown',e=>{if(inToolArea(e.target)&&!e.target.closest?.('#tv-attr-logo'))pinTools();},true);
document.addEventListener('keydown',e=>{if(inToolArea(e.target)&&!e.target.closest?.('#tv-attr-logo')&&['Enter',' '].includes(e.key))pinTools();},true);
window.addEventListener('blur',clearToolsPreview);
document.addEventListener('visibilitychange',()=>{if(document.hidden)clearToolsPreview();});
document.addEventListener('click',e=>{if(e.target.closest?.('#tv-attr-logo')){e.preventDefault();e.stopImmediatePropagation();toggleToolVisibility();}},true);
document.addEventListener('keydown',e=>{if(e.target.closest?.('#tv-attr-logo')&&e.key===' '){e.preventDefault();toggleToolVisibility();}},true);
function remember(){historyBefore=clone(drawings);}
function commitHistory(){
 if(!historyBefore)return;
 const before=new Map(historyBefore.map(d=>[d.id,d])),after=new Map(drawings.map(d=>[d.id,d]));
 const changes=[...new Set([...before.keys(),...after.keys()])].filter(id=>JSON.stringify(before.get(id))!==JSON.stringify(after.get(id))).map(id=>({id,before:before.get(id),after:clone(after.get(id)??null)}));
 historyBefore=null;if(!changes.length)return;
 undo.push(changes);if(undo.length>50)undo.shift();redo=[];
}
// JSON sync can reorder object fields. Anchor arrays still compare in drawing order.
function drawingHistoryValue(drawing){
 return JSON.stringify(drawing,(_,value)=>{
  if(!value||typeof value!=='object'||Array.isArray(value))return value;
  return Object.fromEntries(Object.keys(value).sort().map(key=>[key,value[key]]));
 });
}
function applyHistory(forward=false){
 if(locked||drag||draft||gesture||textEdit||editor.style.display!=='none')return false;
 const source=forward?redo:undo,target=forward?undo:redo,changes=source.at(-1);if(!changes)return false;
 const expected=forward?'before':'after',desired=forward?'after':'before';
 // Refuse stale edits; never overwrite another pane's newer change.
 if(changes.some(c=>drawingHistoryValue(drawings.find(d=>d.id===c.id)??null)!==drawingHistoryValue(c[expected]??null)))return false;
 source.pop();historyBefore=null;
 for(const c of changes){const i=drawings.findIndex(d=>d.id===c.id),value=c[desired];if(value){if(i<0)drawings.push(clone(value));else drawings[i]=clone(value);}else if(i>=0)drawings.splice(i,1);}
 target.push(changes);selected=null;save();renderToolbar();return true;
}
function drawingHistoryShortcut(e){
 if(e.isComposing||e.repeat||e.altKey||!(e.metaKey||e.ctrlKey)||e.code!=='KeyZ'||e.target?.closest?.('input,textarea,select,[contenteditable]:not([contenteditable="false"]),[role="textbox"]'))return false;
 e.preventDefault();applyHistory(e.shiftKey);return true;
}
function finish(repeat=stayInDrawingMode){
 if(draft?.p.length>=2)commit(repeat);
 else choose(null);
}
function placementHint(id){
 if(id==='path')return matchMedia('(pointer:coarse)').matches
  ?'Place points · tap the last point or ✓ to finish':'Click to add points · right-click to finish';
 if(id==='highlight')return 'Drag to highlight';
 if(id==='long'||id==='short')return 'Place entry · drag handles to adjust target, stop and width';
 if(id==='text'||id==='note')return 'Place the anchor, then enter text';
 const count=tools.find(tool=>tool[0]===id)?.[3];
 const place=matchMedia('(pointer:coarse)').matches?'Move crosshair · tap':'Click';
 return count>1?`${place} to place ${count} points`:`${place} to place point`;
}
function selectTool(id){
 if(id===active){menu.style.display='none';return;}
 choose(id);
}
function choose(id){
 if(textEdit)finishTextEdit();
 editor.style.display='none';delete editor.dataset.drawing;
 snapFeedback=null;if(id)selected=null;active=id;draft=null;ghost=null;gesture=null;
 cursor=id?anchor((plotLeft()+plotRight())/2,(innerHeight-30)/2):null;
 showDrawingPrice(cursor);
 chart.clearCrosshairPosition();touch.style.display=id?'block':'none';menu.style.display='none';
 hint.dataset.tool=id||'';hint.style.display=id?'block':'none';hint.textContent=id?placementHint(id):'';
 renderToolbar();
}
function deleteSelected(){if(textEdit)finishTextEdit(true);if(!selected||locked||drawings.find(d=>d.id===selected)?.locked)return;remember();drawings=drawings.filter(d=>d.id!==selected);selected=null;save();renderToolbar();}
function draggable(control,panel=toolbar){let origin;control.style.touchAction='none';control.onpointerdown=e=>{e.preventDefault();e.stopPropagation();control.dataset.dragged='0';origin={x:e.clientX,y:e.clientY,left:panel.offsetLeft,top:panel.offsetTop};control.setPointerCapture(e.pointerId);};control.onpointermove=e=>{if(!origin)return;const dx=e.clientX-origin.x,dy=e.clientY-origin.y;if(Math.hypot(dx,dy)<5&&control.dataset.dragged!=='1')return;control.dataset.dragged='1';if(panel===toolbar)toolbarMoved=true;e.preventDefault();panel.style.left=Math.max(0,Math.min(innerWidth-panel.offsetWidth,origin.left+dx))+'px';panel.style.top=Math.max(0,Math.min(innerHeight-panel.offsetHeight-30,origin.top+dy))+'px';if(panel===textProperties)textPanelPosition={left:panel.offsetLeft,top:panel.offsetTop};};control.onpointerup=control.onpointercancel=()=>{origin=null;};}
function magnetIcon(target,mode){
 target.replaceChildren();
 target.style.webkitTapHighlightColor='transparent';target.style.touchAction='manipulation';
 const icon=element('svg',{viewBox:'0 0 24 24',width:24,height:24,fill:'none',stroke:'currentColor','stroke-width':1.5,'stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':'true'},target);
 element('path',{d:'M5 16V9a7 7 0 0 1 14 0v7h-4V9a3 3 0 0 0-6 0v7zM5 12h4M15 12h4'},icon);
 if(mode==='strong')element('path',{d:'M7 23v-5m-2 2 2-2 2 2M17 23v-5m-2 2 2-2 2 2'},icon);
 if(mode==='off')element('path',{d:'m3 3 18 18'},icon);
 target.dataset.magnetMode=mode;
}
let temporaryMagnet=false;
// Pointer modifiers survive the first focus transfer into a chart or alert line.
const effectiveMagnet=event=>(event?.metaKey??temporaryMagnet)&&magnet==='off'?'weak':magnet;
window.setTemporaryMagnet=value=>{temporaryMagnet=!!value;snapFeedback=null;updateMagnetButtons();};
function updateMagnetButtons(){const mode=effectiveMagnet();for(const target of document.querySelectorAll('[data-magnet-mode]')){magnetIcon(target,mode);target.className=mode==='off'?'':'on';target.style.opacity=mode==='off'?'.5':'1';target.title='Magnet: '+mode+' · Hold ⌘ to snap';target.setAttribute('aria-label',target.title);}}
function cycleMagnet(){
 magnet={off:'weak',weak:'strong',strong:'off'}[magnet];snapFeedback=null;save();
 // Update in place so tapping does not replace the pressed control or flash the rail.
 for(const target of document.querySelectorAll('[data-magnet-mode]')){
  magnetIcon(target,magnet);target.className=magnet==='off'?'':'on';
  target.style.opacity=magnet==='off'?'.5':'1';
  const title='Magnet: '+magnet;
  target.title=title;target.setAttribute('aria-label',title);
 }
}
const toolRail=document.createElement('div');toolRail.id='draw-favorites';
const railButtons=new Map(tools.map(tool=>[tool[0],toolButton(tool,()=>selectTool(tool[0]))]));
const finishPathButton=button('✓','Finish path',finish);
const cancelToolButton=button('×','Cancel drawing',()=>choose(null));
const railMagnet=button('','Magnet: '+magnet,cycleMagnet);
magnetIcon(railMagnet,magnet);
toolbar.append(railMagnet,properties,toolRail,button('⌄','Drawing tools and favorites',()=>{
 menu.style.display=menu.style.display==='block'?'none':'block';renderMenu();
}),finishPathButton,cancelToolButton);
let renderedOrder='';
function renderToolbar(){
 requestAnimationFrame(clampPanels);renderProperties();updateMagnetButtons();
 const orderKey=order.join(',');
 if(orderKey!==renderedOrder){
  toolRail.replaceChildren(...order.map(id=>railButtons.get(id)));renderedOrder=orderKey;
 }
 for(const [id,control] of railButtons){
  control.classList.toggle('on',id===active);control.setAttribute('aria-pressed',String(id===active));
 }
 finishPathButton.hidden=active!=='path';finishPathButton.disabled=(draft?.p.length??0)<2;cancelToolButton.hidden=!active;
}
// Floating controls belong to the chart viewport, not its old full-screen size.
function clampPanels(){
 const width=document.documentElement.clientWidth,height=document.documentElement.clientHeight;
 if(!width||!height)return;
 editor.style.top=Math.max(5,Math.min(100,height-editor.offsetHeight-32))+'px';
 if(!toolsShown())return;
 // Dock the complete tool rail to the left, leaving the header and TV logo clear.
 toolbar.style.left='0px';
 toolbar.style.top=Math.min(80,Math.max(5,height-180))+'px';
 if(menu.style.display==='block'){
  const bar=toolbar.getBoundingClientRect();menu.style.maxHeight=Math.max(40,Math.min(360,height*.55,height-42))+'px';
  const b=menu.getBoundingClientRect();
  const left=width-bar.right-10>=b.width?bar.right+5:bar.left-b.width-5;
  menu.style.left=Math.max(5,Math.min(left,width-b.width-5))+'px';
  menu.style.top=Math.max(5,Math.min(bar.top,height-b.height-32))+'px';
 }
}
window.addEventListener('chart-viewport-resized',()=>{if(drag||gesture){touch.onpointercancel?.();}ghost=null;revision++;clampPanels();});
window.addEventListener('resize',()=>requestAnimationFrame(clampPanels));
const lineWidthMenu=document.createElement('div');lineWidthMenu.id='draw-line-width';lineWidthMenu.style.cssText='position:absolute;z-index:15;display:none;padding:4px;background:#303332;color:#eee;border:1px solid #777;border-radius:6px;box-shadow:0 2px 6px #0003';document.body.append(lineWidthMenu);
function closeLineWidthMenu(){lineWidthMenu.style.display='none';}
// These are the original tool presets. Explicit styles stored on drawings win.
const linePresets={
 path:{color:'#8ce5df',width:1}, // Fallback for paths saved before explicit width.
 trend:{color:'#222222',width:1,dash:'4 4'},info:{color:'#73ff00',width:2,dash:'9 8'}
};
function showLineWidthMenu(control,d){
 if(lineWidthMenu.style.display!=='none'){closeLineWidthMenu();return;}
 lineWidthMenu.replaceChildren();
 for(const size of [1,2,3,4]){
  const choice=button('',size+'px',()=>{if(locked||d.locked||selected!==d.id){closeLineWidthMenu();return;}remember();d.width=size;rememberStyle(d);renderProperties();});
  choice.style.cssText='display:flex;align-items:center;gap:10px;width:88px;height:34px;padding:0 9px;border:0;border-radius:3px;color:inherit;font:12px -apple-system;background:'+((d.width??linePresets[d.type]?.width??1)===size?'#52675f':'transparent')+';-webkit-tap-highlight-color:transparent';
  const sample=document.createElement('span');sample.style.cssText='width:23px;border-radius:2px;border-top:'+size+'px solid currentColor';choice.append(sample,document.createTextNode(size+'px'));lineWidthMenu.append(choice);
 }
 lineWidthMenu.style.display='block';const r=control.getBoundingClientRect();
 lineWidthMenu.style.left=Math.max(4,Math.min(r.right+6,innerWidth-lineWidthMenu.offsetWidth-4))+'px';
 lineWidthMenu.style.top=Math.max(4,Math.min(r.top,innerHeight-lineWidthMenu.offsetHeight-34))+'px';
}
document.addEventListener('pointerdown',e=>{if(!e.target.closest?.('#draw-line-width,[aria-label="Drawing line width"]'))closeLineWidthMenu();},true);
window.addEventListener('resize',closeLineWidthMenu);
window.addEventListener('chart-viewport-resized',closeLineWidthMenu);
function appendFibPreset(d){
 const preset=d?d.fibPreset:(toolStyles.fib?.fibPreset??'retracement');
 const current=Object.hasOwn(fibLevels,preset)?preset:'original';
 const label=document.createElement('label');label.className='fib-preset';
 const caption=document.createTextNode('');
 label.append(caption);
 const select=document.createElement('select');
 select.setAttribute('aria-label','Fib preset');
 if(current==='original'){const original=new Option('Original levels','original');original.disabled=true;select.add(original);}
 select.add(new Option('Retracement','retracement'));select.add(new Option('Measured move (MM)','mm'));
 select.value=current;
 const updateCaption=()=>{
  caption.data={retracement:'RET ▾',mm:'MM ▾',original:'Fib ▾'}[select.value];
  label.title='Fib preset · '+select.selectedOptions[0].text;
 };
 updateCaption();
 select.disabled=locked||!!d?.locked;
 select.onchange=()=>{
  if(locked||!Object.hasOwn(fibLevels,select.value))return;
  if(d){
   if(d.locked||d.id!==selected||!drawings.includes(d))return;
   remember();d.fibPreset=select.value;
  }else{
   if(active!=='fib')return;
   if(draft)draft.fibPreset=select.value;
  }
  toolStyles.fib={...toolStyles.fib,fibPreset:select.value};
  select.querySelector('option[value="original"]')?.remove();
  updateCaption();save(!!d);
 };
 label.append(select);properties.append(label);
}
function renderProperties(){
 closeLineWidthMenu();
 renderTextProperties();properties.replaceChildren();
 if(active==='fib'){properties.style.display='flex';appendFibPreset();return;}
 const d=drawings.find(d=>d.id===selected);properties.style.display=d&&d.type!=='text'&&!active?'flex':'none';if(!d||active||d.type==='text')return;
 if(d.type==='fib')appendFibPreset(d);
 const color=document.createElement('input');color.type='color';color.value=d.color||(d.type==='range'?rangeStroke(d):linePresets[d.type]?.color)||'#315fc4';color.setAttribute('aria-label','Drawing color');color.disabled=locked||d.locked;color.onchange=()=>{remember();d.color=color.value;rememberStyle(d);};properties.append(color);
 const width=button('☰','Drawing line width',()=>{if(locked||d.locked)return;showLineWidthMenu(width,d);});width.disabled=locked||d.locked;width.title='Drawing line width · '+(d.width??linePresets[d.type]?.width??1)+'px';properties.append(width);
 const dashed=d.dash??Boolean(linePresets[d.type]?.dash);
 if(d.type==='path'){
  const pattern=d.dotted?'Dotted':dashed?'Dashed':'Solid';
  const patternButton=button({Solid:'—',Dashed:'┄',Dotted:'···'}[pattern],'Drawing line style',()=>{
   if(locked||d.locked)return;
   remember();d.dash=pattern!=='Dotted';d.dotted=pattern==='Dashed';rememberStyle(d);renderProperties();
  });
  patternButton.title='Path line style · '+pattern;patternButton.disabled=locked||d.locked;properties.append(patternButton);
  for(const [key,label,glyph] of [['startArrow','Start arrow','←'],['endArrow','End arrow','→']]){
   const enabled=d[key]??(key==='endArrow');
   const control=button(glyph,label,()=>{
    if(locked||d.locked)return;
    remember();d[key]=!enabled;rememberStyle(d);renderProperties();
   });
   control.dataset.pathEnd=key;control.setAttribute('aria-pressed',String(enabled));
   control.disabled=locked||d.locked;properties.append(control);
  }
 }else properties.append(button(dashed?'┄':'—','Drawing line style',()=>{if(locked||d.locked)return;remember();d.dash=!dashed;rememberStyle(d);renderProperties();}));
 if(d.type==='note'){
  const edit=button('T','Edit drawing text',()=>{editor.dataset.drawing=d.id;editor.querySelector('input').value=d.text||'';editor.style.display='block';clampPanels();editor.querySelector('input').focus();});
  edit.disabled=locked||d.locked;properties.append(edit);
 }
 properties.append(lockButton(!!d.locked,'Lock selected drawing',()=>{if(locked)return;remember();d.locked=!d.locked;save();renderProperties();}));
 if(d.type==='hray')properties.append(button('◷','Add alert on horizontal ray',()=>window.chartAlerts?.open({price:d.p[0].price,drawing:d.id})));
 properties.append(drawingSyncButton(d));
 const remove=button('⌫','Delete drawing',deleteSelected);remove.disabled=locked||d.locked;remove.style.color=remove.disabled?'#888':'#ff9393';properties.append(remove);
}
function renderMenu(){menu.replaceChildren();menu.append(button('Reset tool order','Reset tool order',()=>{order=[...referenceOrder];save();renderMenu();renderToolbar();}));for(const t of orderedTools()){ const row=document.createElement('div');row.className='row';const name=button(t[2]+'  '+t[1],t[1],()=>selectTool(t[0]));name.className='name';const star=button(favorites.includes(t[0])?'★':'☆','Favorite '+t[1],()=>{favorites=favorites.includes(t[0])?favorites.filter(f=>f!==t[0]):[...favorites,t[0]];save();renderMenu();renderToolbar();});star.className='star';row.append(name,star);const grip=button('⠿','Reorder '+t[1],()=>{});grip.style.touchAction='none';row.dataset.tool=t[0];let sorting=false;grip.onpointerdown=e=>{e.preventDefault();e.stopPropagation();sorting=true;grip.setPointerCapture(e.pointerId);row.style.background='#52675f';};grip.onpointermove=e=>{if(!sorting)return;e.preventDefault();const bounds=menu.getBoundingClientRect();if(e.clientY<bounds.top+35)menu.scrollTop-=12;if(e.clientY>bounds.bottom-35)menu.scrollTop+=12;const rows=[...menu.querySelectorAll('.row')].filter(r=>r!==row);const target=rows.find(r=>{const b=r.getBoundingClientRect();return e.clientY>=b.top&&e.clientY<=b.bottom;});if(!target)return;const middle=target.getBoundingClientRect().top+target.offsetHeight/2;menu.insertBefore(row,e.clientY<middle?target:target.nextSibling);grip.setPointerCapture(e.pointerId);order=[...menu.querySelectorAll('.row')].map(r=>r.dataset.tool);renderToolbar();};grip.onpointerup=grip.onpointercancel=()=>{if(!sorting)return;sorting=false;row.style.background='';save();};row.append(grip);menu.append(row);}
 const actions=document.createElement('div');actions.style.cssText='display:flex;align-items:center;justify-content:center;gap:6px;padding:2px 0 6px';actions.append(actionIconButton('undo','Undo drawing edit',()=>applyHistory()),actionIconButton('delete','Delete selected drawing',deleteSelected),lockButton(locked,'Lock drawings',()=>{locked=!locked;save();renderMenu();renderToolbar();}),actionIconButton(hidden?'eyeOff':'eye','Hide drawings',()=>{hidden=!hidden;if(hidden){selected=null;choose(null);closeDrawingSyncMenu();}save();renderMenu();}));const repeat=button('Stay in drawing mode','Stay in drawing mode',()=>{
  stayInDrawingMode=!stayInDrawingMode;renderMenu();
 });
 repeat.textContent=(stayInDrawingMode?'✓ ':'')+'Stay in drawing mode';
 repeat.setAttribute('aria-pressed',String(stayInDrawingMode));
 menu.prepend(actions,repeat);requestAnimationFrame(clampPanels);}
// Candle indices are not chart logical indices: indicator series add their own times.
function candleLogical(i){const x=timeToScreenCoordinate(previous[i].time);return x===null?null:screenToLogical(x);}
function timeLogical(time){
 if(!previous.length||!Number.isFinite(time))return null;
 let lo=0,hi=previous.length-1;while(lo<hi){const mid=Math.ceil((lo+hi)/2);if(previous[mid].time<=time)lo=mid;else hi=mid-1;}
 const base=candleLogical(lo);if(base===null)return null;
 if(time<previous[0].time||lo===previous.length-1)return base+(time-previous[lo].time)/((countdownPacket?.interval||1)*60);
 const next=candleLogical(lo+1);return next===null?null:base+(time-previous[lo].time)/(previous[lo+1].time-previous[lo].time)*(next-base);
}
function anchor(x,y,continuous=false){
 if(!previous.length)return null;let l=screenToLogical(x);const price=series.coordinateToPrice(y);
 // The chart API rounds pixel coordinates to bars. Fib manipulation keeps the
 // sub-bar offset so free dragging does not jump one candle at a time.
 if(continuous&&l!==null){const scale=chart.timeScale(),x0=scale.logicalToCoordinate(l),x1=scale.logicalToCoordinate(l+1);if(x0!==null&&x1!==null&&x1!==x0)l+=(x-plotLeft()-x0)/(x1-x0);}if(l===null||price===null||price<=0)return null;
 let lo=0,hi=previous.length-1;while(lo<hi){const mid=Math.ceil((lo+hi)/2);if(candleLogical(mid)<=l)lo=mid;else hi=mid-1;}
 const base=candleLogical(lo);if(base===null)return null;
 let time;
 if(l<base||lo===previous.length-1)time=previous[lo].time+(l-base)*(countdownPacket?.interval||1)*60;
 else {const next=candleLogical(lo+1);if(next===null||next===base)return null;time=previous[lo].time+(l-base)/(next-base)*(previous[lo+1].time-previous[lo].time);}
 return Number.isFinite(time)?{time,price}:null;
}
function xy(p){const logical=timeLogical(p.time);if(logical===null)return null;const scale=chart.timeScale(),left=Math.floor(logical),fraction=logical-left,x0=scale.logicalToCoordinate(left),x1=scale.logicalToCoordinate(left+1),x=x0===null||x1===null?null:plotLeft()+x0+(x1-x0)*fraction,y=series.priceToCoordinate(p.price);return Number.isFinite(x)&&Number.isFinite(y)?{x,y}:null;}
function element(tag,attrs,parent=svg){const e=document.createElementNS(ns,tag);for(const [k,v] of Object.entries(attrs))e.setAttribute(k,v);parent.append(e);return e;}
function text(x,y,value,parent){const t=element('text',{x,y,fill:'#173e36','font-size':11,'font-family':'-apple-system','paint-order':'stroke',stroke:'#ecefe9','stroke-width':3},parent);t.textContent=value;return t;}
function positionEnd(d){const a=xy(d.p[0]);return Number.isFinite(d.endTime)?d.endTime:Math.max(...d.p.map(p=>p.time),a?anchor(a.x+85,a.y)?.time||0:0);}
function risingRange(d){return d.type==='range' && d.p.length>1 && d.p[1].price>d.p[0].price;}
function rangeStroke(d){return risingRange(d)?'#349563':'#e88383';}
function paintMeasurement(group,d,end){
 const delta=d.p[1].price-d.p[0].price;
 const value=priceText(Math.abs(delta))+' ('+(delta/d.p[0].price*100).toFixed(2)+'%)';
 const width=Math.max(90,value.length*6+16),height=24,top=end.y+3;
 const range=d.type==='range';
 let left=end.x;
 if(range){
  left=end.x-width/2;
  const min=plotLeft(),max=plotRight();
  if(end.x>=min && end.x<=max && width<=max-min)left=Math.max(min,Math.min(left,max-width));
 }
 element('rect',{x:left,y:top,width,height,rx:3,fill:'#eee',stroke:'none'},group);
 const t=text(range?left+width/2:left+5,range?top+height/2:top+15,value,group);
 t.setAttribute('fill',risingRange(d) && !d.color?'#19603d':'#222');t.setAttribute('stroke','none');
 if(range){t.setAttribute('text-anchor','middle');t.setAttribute('dominant-baseline','central');}
}
function paintPath(group,points,d){
 const width=d.width||linePresets.path.width,color=d.color||linePresets.path.color;
 const dash=d.dotted?`0 ${3*width}`:d.dash?`${5*width} ${3*width}`:'none';
 element('polyline',{points:points.map(p=>`${p.x},${p.y}`).join(' '),stroke:color,'stroke-width':width,
  'stroke-linejoin':'round','stroke-linecap':'round','stroke-dasharray':dash,fill:'none'},group);
 function arrow(index,step){
  const tip=points[index];
  // Older paths and a preview at the last fixed point can contain coincident points.
  for(let i=index+step;i>=0&&i<points.length;i+=step){
   const dx=points[i].x-tip.x,dy=points[i].y-tip.y,length=Math.hypot(dx,dy);
   if(length<.5)continue;
   const scale=Math.min(5*width,.35*length)/length;
   const bx=tip.x+dx*scale,by=tip.y+dy*scale;
   element('polyline',{points:`${bx-dy*scale},${by+dx*scale} ${tip.x},${tip.y} ${bx+dy*scale},${by-dx*scale}`,
    stroke:color,'stroke-width':width,'stroke-linecap':'round','stroke-linejoin':'round',fill:'none','data-path-arrow':step===1?'start':'end'},group);
   break;
  }
 }
 if(d.startArrow===true)arrow(0,1);
 if(d.endArrow!==false)arrow(points.length-1,-1);
}
function paint(d,isDraft=false){
 // Before the oldest candle, elapsed hours cannot locate a bar across closed sessions.
 const firstTime=previous[0]?.time;
 const clipped=d.type==='rect'&&!isDraft?d.p.findIndex(point=>point.time<firstTime):-1;
 if(clipped>=0){
  window.requestRectangleHistory?.();
  if(d.p.every(point=>point.time<firstTime))return;
 }
 const p=d.p.map((point,i)=>xy(i===clipped?{...point,time:firstTime}:point));
 if(p.some(v=>!v))return;
 const g=element('g',{'data-drawing':d.id,stroke:d.id===selected?'#315fc4':'#285b50','stroke-width':1.5,fill:'none','pointer-events':active?'none':'visiblePainted',style:'touch-action:none;cursor:pointer'});g.onclick=e=>{e.stopPropagation();selected=d.id;renderToolbar();};g.onpointerdown=e=>{if(e.button!==0||active||isDraft)return;if(locked||d.locked){e.stopPropagation();selected=d.id;revision++;renderToolbar();return;}e.preventDefault();e.stopPropagation();const editOnTap=d.type==='text'&&selected===d.id;selected=d.id;renderToolbar();drag={d,editOnTap,index:null,origin:anchor(e.clientX,e.clientY),points:d.p.map(p=>({...p})),endTime:d.endTime,startX:e.clientX,startY:e.clientY,moved:false};touch.style.display='block';touch.setPointerCapture(e.pointerId);};const line=(a,b)=>element('line',{x1:a.x,y1:a.y,x2:b.x,y2:b.y},g),label=(x,y,s)=>text(x,y,s,g);let a=p[0],b=p[1]||a,c=p[2]||b;
 if(['trend','info','arrow','range'].includes(d.type)){const end=d.type==='range'?{x:a.x,y:b.y}:b;const l=line(a,end);if(d.type==='range'){g.setAttribute('stroke',rangeStroke(d));g.setAttribute('stroke-width','1');line({x:a.x-5,y:a.y},{x:a.x+5,y:a.y});line({x:a.x-5,y:b.y},{x:a.x+5,y:b.y});}const preset=linePresets[d.type];if(preset){l.setAttribute('stroke',preset.color);l.setAttribute('stroke-dasharray',preset.dash);l.setAttribute('stroke-width',preset.width);}if(d.type==='arrow'){g.setAttribute('stroke','#367baa');g.setAttribute('stroke-width','1');const angle=Math.atan2(b.y-a.y,b.x-a.x);line(b,{x:b.x-6*Math.cos(angle-.5),y:b.y-6*Math.sin(angle-.5)});line(b,{x:b.x-6*Math.cos(angle+.5),y:b.y-6*Math.sin(angle+.5)});}if(['info','range'].includes(d.type)&&d.p.length>1)paintMeasurement(g,d,end);}
 else if(d.type==='hray')line(a,{x:plotRight(),y:a.y});
 else if(d.type==='rect'){
  const left=Math.min(a.x,b.x),right=Math.max(a.x,b.x),top=Math.min(a.y,b.y),bottom=Math.max(a.y,b.y);
  const style={fill:'#508be640',stroke:'none'};
  if(clipped>=0){
   // The fill closes automatically. Leave the unknown left border open.
   element('path',{d:`M ${left} ${top} H ${right} V ${bottom} H ${left}`,...style},g);
  }else element('rect',{x:left,y:top,width:right-left,height:bottom-top,...style},g);
 }
 else if(d.type==='channel'){g.setAttribute('stroke','#888888');g.setAttribute('stroke-width','1');line(a,b);const offset=c.y-(a.y+(b.y-a.y)*(c.x-a.x)/(b.x-a.x||1));line({x:a.x,y:a.y+offset},{x:b.x,y:b.y+offset});}
 else if(d.type==='fib'||d.type==='fibext'){
  const ext=d.type==='fibext';
  // Older drawings have no preset and keep the levels they were saved with.
  const levels=ext?[0,.618,1,1.618,2,2.618]:(Object.hasOwn(fibLevels,d.fibPreset)?fibLevels[d.fibPreset]:originalFibLevels);
  const first=d.p[0].price,second=d.p[1]?.price??first;
  const origin=ext?d.p.at(-1).price:second,span=ext?second-first:first-second;
  const left=Math.min(a.x,b.x),right=Math.max(a.x,b.x,c.x);
  for(const ratio of levels){
   const price=origin+span*ratio,y=series.priceToCoordinate(price);
   const color=ext?'#285b50':ratio===.5?'#fff500':[2,3].includes(ratio)?'#73ff00':ratio===.382?'#2e7d32':[1.5,2.5].includes(ratio)?'#c0c0c0':'#555';
   const l=line({x:left,y},{x:right,y});l.setAttribute('stroke',color);l.setAttribute('stroke-width','1');
   const t=label(left-5,y+3,priceText(snapPrice(price)??price));t.setAttribute('text-anchor','end');t.setAttribute('fill',color);t.setAttribute('stroke','none');t.setAttribute('font-size','9');
  }
 }
 else if(d.type==='long'||d.type==='short'){const right=xy({time:positionEnd(d),price:d.p[0].price})?.x||a.x+85;element('rect',{x:a.x,y:Math.min(a.y,b.y),width:right-a.x,height:Math.abs(a.y-b.y),fill:'#88888838',stroke:'none'},g);element('rect',{x:a.x,y:Math.min(a.y,c.y),width:right-a.x,height:Math.abs(a.y-c.y),fill:'#508be640',stroke:'none'},g);line(a,{x:right,y:a.y});if(d.p.length===3&&d.id===selected){const risk=Math.abs(d.p[1].price-d.p[0].price),reward=Math.abs(d.p[2].price-d.p[0].price);label(a.x+4,a.y-5,(d.type==='long'?'Long':'Short')+' · R:R '+(risk?reward/risk:0).toFixed(2));label(a.x+4,b.y+14,'SL '+priceText(d.p[1].price));label(a.x+4,c.y-6,'TP '+priceText(d.p[2].price));}}
 else if(d.type==='path')paintPath(g,p,d);
 else if(d.type==='highlight'||d.type==='triangle'){element(d.type==='triangle'?'polygon':'polyline',{points:p.map(v=>v.x+','+v.y).join(' '),'stroke-width':d.type==='highlight'?12:1,stroke:d.type==='triangle'?'none':'#f0d97870','stroke-linecap':'round',fill:d.type==='triangle'?'#9781bb50':'none'},g);}
 else if(d.type==='curve'){g.setAttribute('stroke','#72c285');element('path',{d:`M ${a.x} ${a.y} Q ${b.x} ${b.y} ${c.x} ${c.y}`},g);}
 else if(d.type==='price'){const end=d.p.length>1?b:{x:a.x+45,y:a.y-60};g.setAttribute('stroke','#f3efdc');g.setAttribute('stroke-width','1');line(a,end);element('circle',{cx:a.x,cy:a.y,r:2,fill:'#f3efdc',stroke:'none'},g);const t=label(end.x,end.y-5,priceText(snapPrice(d.p[0].price)??d.p[0].price));t.setAttribute('fill','#f3efdc');t.setAttribute('stroke','none');}
 else if(d.type==='up'||d.type==='down'){const sign=d.type==='up'?1:-1;const pts=[[0,-8],[7,-1],[3,-1],[3,5],[-3,5],[-3,-1],[-7,-1]].map(([x,y])=>(a.x+x)+','+(a.y+y*sign)).join(' ');element('polygon',{points:pts,fill:d.type==='up'?'#269b87':'#bd5666',stroke:'none'},g);}
 else if(d.type==='text'){
  if(textEdit?.id===d.id)return;
  const size=textSize(d),layout=textLayout(d);
  if(d.id===selected)element('rect',{x:a.x-3,y:a.y-size-3,width:layout.width,height:layout.height,'data-text-selection':'true',fill:'transparent',stroke:'#2962ff','stroke-width':1,'pointer-events':'all'},g);
  for(const [i,value] of layout.rows.entries()){
   const t=label(a.x,a.y+i*size*1.25,value||' ');
   t.setAttribute('fill',textColor(d));t.setAttribute('stroke','none');t.style.font=textFont(d);
  }
 }
 else if(d.type==='note')label(a.x,a.y,'▣ '+(d.text||'Text'));
 if(isDraft&&d.type==='path'){
  for(const point of p.slice(0,draft.p.length)){
   element('circle',{cx:point.x,cy:point.y,r:3,fill:'#eef4ee',stroke:'#315fc4','stroke-width':1,'pointer-events':'none','data-path-pivot':''},g);
  }
 }
 // Saved styles apply to geometry only; labels retain their tool-specific contrast.
 for(const node of [...g.children])if(['line','path','polyline','polygon','rect'].includes(node.tagName)&&!node.hasAttribute('data-text-selection')){
  if(d.color){if(node.getAttribute('fill')&&node.getAttribute('fill')!=='none')node.setAttribute('fill',d.color+'40');if(node.getAttribute('stroke')!=='none')node.setAttribute('stroke',d.color);}
  if(d.width){node.setAttribute('stroke-width',d.width);if(d.type==='rect')node.setAttribute('stroke',d.color||'#508be6');}
  if(d.type!=='path'&&d.dash!==undefined)node.setAttribute('stroke-dasharray',d.dash?'5 4':'none');
  const hit=node.cloneNode(false);hit.setAttribute('stroke','transparent');hit.setAttribute('stroke-width','22');hit.setAttribute('stroke-dasharray','none');hit.setAttribute('fill','none');hit.setAttribute('pointer-events','stroke');g.insertBefore(hit,g.firstChild);
 }
 if(d.id===selected&&!locked&&!d.locked&&!active&&!isDraft){
  let handles=p.map((point,index)=>({point,index}));
  if(d.type==='rect'&&p.length>=2)handles=[{point:a,index:0},{point:b,index:1},{point:{x:a.x,y:b.y},axis:[0,1]},{point:{x:b.x,y:a.y},axis:[1,0]},{point:{x:(a.x+b.x)/2,y:a.y},axis:[null,0]},{point:{x:(a.x+b.x)/2,y:b.y},axis:[null,1]},{point:{x:a.x,y:(a.y+b.y)/2},axis:[0,null]},{point:{x:b.x,y:(a.y+b.y)/2},axis:[1,null]}];
  if(clipped>=0)handles=handles.filter(h=>(h.index??h.axis[0])===1-clipped);
  if(['long','short'].includes(d.type)&&p.length===3){const right=xy({time:positionEnd(d),price:d.p[0].price});handles=[{point:a,role:'entry'},{point:{x:a.x,y:b.y},role:'stop'},{point:{x:a.x,y:c.y},role:'target'},{point:right,role:'width'}];}
  for(const h of handles){if(!h.point)continue;const {x,y}=h.point;element('circle',{cx:x,cy:y,r:3,fill:'#eef4ee',stroke:'#315fc4','pointer-events':'none'},g);const hit=element('circle',{cx:x,cy:y,r:14,fill:'transparent',stroke:'none','pointer-events':'all','data-handle':h.role||String(h.index??h.axis),style:'touch-action:none'},g);hit.onpointerdown=e=>{if(e.button!==0)return;e.preventDefault();e.stopPropagation();remember();drag={d,index:h.index,axis:h.axis,role:h.role,origin:anchor(e.clientX,e.clientY),points:d.p.map(p=>({...p})),endTime:d.endTime,...(['fib','fibext'].includes(d.type)?{pointerOffset:{x:e.clientX-x,y:e.clientY-y}}:{})};touch.style.display='block';touch.setPointerCapture(e.pointerId);};}
 }

}
function commit(repeat=stayInDrawingMode){
 if(!draft)return;
 if(drawings.length>=200){hint.textContent='200 drawings maximum; delete drawings first';return;}
 const type=draft.type;remember();drawings.push(draft);selected=draft.id;draft=null;save();
 choose(repeat?type:null);
}
// Angle is a screen-space constraint. Use fractional bars so rounding a time
// coordinate cannot bend the preview or the saved segment away from 45°.
function constrainedTrendPoint(e,origin){
 const start=xy(origin);if(!start)return null;
 const dx=e.clientX-start.x,dy=e.clientY-start.y;
 const angle=Math.round(Math.atan2(dy,dx)/(Math.PI/4))*(Math.PI/4);
 const length=Math.hypot(dx,dy);
 return anchor(start.x+length*Math.cos(angle),start.y+length*Math.sin(angle),true);
}
function capture(e){
 if(e.shiftKey&&e.pointerType!=='touch'){
  const origin=active==='trend'?draft?.p[0]:drag?.d.type==='trend'&&Number.isInteger(drag.index)?drag.points[1-drag.index]:null;
  if(origin){snapFeedback=null;return constrainedTrendPoint(e,origin);}
 }
 const fib=['fib','fibext'].includes(drag?.d.type||active);
 if(fib&&drag?.pointerOffset)e={clientX:e.clientX-drag.pointerOffset.x,clientY:e.clientY-drag.pointerOffset.y,pointerType:e.pointerType,metaKey:e.metaKey};
 const raw=anchor(e.clientX,e.clientY,fib);
 if(!raw||effectiveMagnet(e)==='off'||active==='highlight'||(drag?.index===null||drag?.role==='entry')){snapFeedback=null;return raw;}
 const result=magnetPoint(e,raw,snapFeedback);snapFeedback=result.feedback;return result.point;
}
// Share the same mode, OHLC selection and touch tolerance with alert drags.
// Each caller owns its feedback so an alert cannot change a drawing gesture.
function magnetPoint(e,raw,feedback){
 const mode=effectiveMagnet(e);
 if(!raw||mode==='off')return {point:raw,feedback:null};
 if(feedback?.mode!==mode)feedback=null;
 const bar=previous.reduce((best,b)=>!best||Math.abs(b.time-raw.time)<Math.abs(best.time-raw.time)?b:best,null);
 if(!bar)return {point:raw,feedback:null};
 const x=timeToScreenCoordinate(bar.time);
 const candidates=[['O',bar.open],['H',bar.high],['L',bar.low],['C',bar.close]].map(([name,price])=>({name,price,x,y:series.priceToCoordinate(price)}));
 const radius=e.pointerType==='touch'?28:18;
 let best=candidates.reduce((best,c)=>{c.distance=Math.hypot(x-e.clientX,c.y-e.clientY);return !best||c.distance<best.distance?c:best;},null);
 // Retain the chosen OHLC through small finger jitter, without trapping a
 // deliberate move to a closer distinct level on the same candle.
 let holding=false;
 if(feedback?.time===bar.time){const held=candidates.find(c=>c.name===feedback.name);if(held&&held.distance<=radius+8&&held.distance<=best.distance+5){best=held;holding=true;}}
 const snapped=mode==='strong'||best.distance<=radius+(holding?8:0);
 feedback={mode,time:bar.time,name:snapped?best.name:null,price:snapped?best.price:null,candidates};
 return {point:snapped?{time:bar.time,price:best.price}:raw,feedback};
}
window.chartDrawingMagnet=(event,feedback=null)=>magnetPoint(event,anchor(event.clientX,event.clientY),feedback);

function paintSnap(){
 if(!snapFeedback||(!active&&!drag))return;
 for(const c of snapFeedback.candidates){const selected=c.name===snapFeedback.name;element('circle',{cx:c.x,cy:c.y,r:selected?5:2.5,fill:selected?'#f4f5f3':'#315fc4',stroke:'#315fc4','stroke-width':1.5,'pointer-events':'none','data-snap':c.name});}
 if(snapFeedback.name){const c=snapFeedback.candidates.find(c=>c.name===snapFeedback.name);const x=Math.max(4,Math.min(innerWidth-120,c.x+14)),y=Math.max(20,c.y-14);element('rect',{x:x-3,y:y-12,width:84,height:19,rx:3,fill:'#252726',stroke:'none','pointer-events':'none'});const t=element('text',{x,y,fill:'#fff','font-size':11,'pointer-events':'none','data-snap-label':'true'});t.textContent=c.name+' '+priceText(c.price);}
}

// The drawing SVG is clipped at the edge of the plot. Keep the live price
// on the actual axis and drive it from the same point as the measuring line.
const drawingCursorPrice=document.createElement('div');
drawingCursorPrice.id='draw-cursor-price';drawingCursorPrice.dataset.cursorPrice='true';
drawingCursorPrice.hidden=true;document.body.append(drawingCursorPrice);
function showDrawingPrice(point){
 const y=point && !hidden ? series.priceToCoordinate(point.price) : null;
 const show=Number.isFinite(y) && y>=0 && y<=chart.paneSize().height;
 if(drawingCursorPrice.hidden===show){
  drawingCursorPrice.hidden=!show;
  document.body.classList.toggle('draw-price-active',show);
 }
 if(!show)return;
 const value=groupedPriceText(point.price);
 if(drawingCursorPrice.textContent!==value)drawingCursorPrice.textContent=value;
 drawingCursorPrice.style.top=y+'px';
}
function paintCursor(){
 if(!active||!cursor)return;const p=xy(cursor);if(!p)return;
 const right=plotRight(),bottom=innerHeight-30,color='#2878dc';
 element('line',{x1:0,y1:p.y,x2:right,y2:p.y,stroke:color,'stroke-width':1,'stroke-dasharray':'5 4','data-placement-cursor':'horizontal'});
 element('line',{x1:p.x,y1:0,x2:p.x,y2:bottom,stroke:color,'stroke-width':1,'stroke-dasharray':'5 4','data-placement-cursor':'vertical'});
 element('circle',{cx:p.x,cy:p.y,r:5,fill:'none',stroke:color,'stroke-width':1.5});
 const time=formatCrosshairTime(cursor.time);
 const box=element('rect',{y:bottom-20,height:20,fill:color,rx:2});
 const text=element('text',{y:bottom-10,fill:'white','font-size':10,'text-anchor':'middle','dominant-baseline':'central','xml:space':'preserve'});
 text.textContent=time;
 const left=plotLeft(),width=Math.min(right-left,Math.ceil(text.getComputedTextLength())+12);
 const x=Math.max(left,Math.min(right-width,p.x-width/2));
 box.setAttribute('x',x);box.setAttribute('width',width);text.setAttribute('x',x+width/2);
}

function completeDraft(){if(!draft)return;if(['long','short'].includes(active)&&draft.p.length===1){const a=draft.p[0],screen=xy(a),sign=active==='long'?1:-1;const risk=Math.min(a.price*.25,Math.abs(series.coordinateToPrice(screen.y+55)-a.price));if(!(risk>0))return;draft.p.push({time:a.time,price:a.price-sign*risk},{time:a.time,price:a.price+sign*risk});draft.endTime=anchor(screen.x+85,screen.y)?.time??a.time;}if(active==='text'){beginTextEdit(draft,true,gesture?.cursorPlacement?gesture.pointer:null);return;}if(active==='note'){editor.style.display='block';editor.querySelector('input').value='';editor.querySelector('input').focus();return;}if(active==='long'||active==='short'){const sign=active==='long'?1:-1,base=draft.p[0].price;if(sign*(draft.p[1].price-base)>=0||sign*(draft.p[2].price-base)<=0){draft=null;ghost=null;hint.textContent='Tap entry, then stop on risk side, then target on profit side';return;}}commit();}
const newDrawingDefaults={fib:{fibPreset:'retracement'},hray:{dash:true},path:{width:2},text:{fontSize:16}};
function newDraft(type){
 return {id:Date.now().toString(36)+Math.random().toString(36).slice(2,6),type,p:[],...newDrawingDefaults[type],...toolStyles[type]};
}
function placePathPoint(point,isTouch){
 const last=draft.p.at(-1),a=last&&xy(last),b=xy(point);
 if(a&&b&&Math.hypot(a.x-b.x,a.y-b.y)<(isTouch?10:5)){
  if(draft.p.length>=2)finish();
  return;
 }
 if(draft.p.length>=400){hint.textContent='400 points · finish this path to save it';return;}
 draft.p.push({...point});ghost=null;
 finishPathButton.disabled=draft.p.length<2;
}
// Touch uses a persistent cursor: dragging positions it, a separate tap fixes it.
// Finger deltas are applied to the unsnapped origin so a magnet cannot trap movement.
touch.onpointerdown=e=>{
 if(e.button!==0)return;
 e.preventDefault();if(!active)return;
 const count=tools.find(t=>t[0]===active)[3];
 if(e.pointerType==='touch'&&active!=='highlight'){
  const origin=cursor&&xy(cursor);if(!origin)return;
  gesture={x:e.clientX,y:e.clientY,cursorX:origin.x,cursorY:origin.y,drag:false,cursorPlacement:true,pointer:e.pointerId};
  touch.setPointerCapture(e.pointerId);return;
 }
 const p=capture(e);if(!p)return;cursor=p;ghost=null;
 if(!draft)draft=newDraft(active);
 gesture={x:e.clientX,y:e.clientY,drag:false,two:count===2&&draft.p.length===0};
 touch.setPointerCapture(e.pointerId);
 if(active==='path'){placePathPoint(p,false);return;}
 if(active==='highlight')draft.p=[p];else {draft.p.push(p);if(count&&draft.p.length===count)completeDraft();}
};
function placeCursor(){
 if(!active||!cursor)return;
 if(!draft)draft=newDraft(active);
 if(active==='path'){placePathPoint(cursor,true);return;}
 draft.p.push({...cursor});ghost=null;
 const count=tools.find(t=>t[0]===active)[3];
 if(count&&draft.p.length===count)completeDraft();
 else hint.textContent='Point '+draft.p.length+' placed · drag crosshair, tap for next';
}
touch.onpointermove=e=>{
 if(gesture?.cursorPlacement){
  const dx=e.clientX-gesture.x,dy=e.clientY-gesture.y;
  if(!gesture.drag&&Math.hypot(dx,dy)<4)return;
  gesture.drag=true;
  cursor=capture({clientX:Math.max(1,Math.min(plotRight()-5,gesture.cursorX+dx)),clientY:Math.max(1,Math.min(innerHeight-35,gesture.cursorY+dy)),pointerType:'touch'});
  ghost=cursor;showDrawingPrice(cursor);revision++;return;
 }
 const p=capture(e);if(!p)return;
 if(active || (drag?.d.type==='range' && Number.isInteger(drag.index)))showDrawingPrice(p);
 if(drag){if(drag.index===null){if(!drag.origin)return;if(!drag.moved&&Math.hypot(e.clientX-drag.startX,e.clientY-drag.startY)<4)return;if(!drag.moved)remember();if(['fib','fibext'].includes(drag.d.type)){
 // Translate each anchor through chart coordinates, not elapsed seconds: RTH
 // gaps must not stretch or shrink a Fib while its body follows the pointer.
 const dx=e.clientX-drag.startX,dy=e.clientY-drag.startY;
 const points=drag.points.map(point=>{const screen=xy(point);return screen?anchor(screen.x+dx,screen.y+dy,true):null;});
 if(points.some(point=>!point))return;drag.d.p=points;
 }else {const dt=p.time-drag.origin.time,dp=p.price-drag.origin.price;if(drag.endTime!==undefined)drag.d.endTime=drag.endTime+dt;if(drag.points.some(point=>point.price+dp<=0))return;drag.d.p=drag.points.map(point=>({time:point.time+dt,price:point.price+dp}));}}else if(drag.role){const d=drag.d,sign=d.type==='long'?1:-1;if(drag.role==='width'){if(p.time>d.p[0].time)d.endTime=p.time;}else if(drag.role==='entry'){
 const dt=p.time-drag.origin.time,dp=p.price-drag.origin.price;
 if(drag.points.some(point=>point.price+dp<=0))return;
 d.p=drag.points.map(point=>({time:point.time+dt,price:point.price+dp}));
 if(drag.endTime!==undefined)d.endTime=drag.endTime+dt;
 }else {const i=drag.role==='stop'?1:2;if((p.price-d.p[0].price)*sign*(i===1?-1:1)>0)d.p[i].price=p.price;}}else if(drag.axis){const [x,y]=drag.axis;if(x!==null)drag.d.p[x].time=p.time;if(y!==null)drag.d.p[y].price=p.price;}else drag.d.p[drag.index]=p;drag.moved=true;revision++;const bar=previous[Math.max(0,Math.min(previous.length-1,Math.round(screenToLogical(e.clientX))))];if(bar)chart.setCrosshairPosition(p.price,bar.time,series);return;}if(!active)return;cursor=p;if(!draft){revision++;return;}if(active==='highlight'){if(draft.p.length<400)draft.p.push(p);return;}if(gesture?.touchPlacement){draft.p[gesture.index]=p;ghost=null;}else ghost=p;if(gesture&&Math.hypot(e.clientX-gesture.x,e.clientY-gesture.y)>5)gesture.drag=true;const bar=previous[Math.round(screenToLogical(e.clientX))];if(bar)chart.setCrosshairPosition(p.price,bar.time,series);};
touch.onpointerup=e=>{if(gesture?.cursorPlacement){if(!gesture.drag)placeCursor();gesture=null;return;}if(drag){snapFeedback=null;const moved=drag.moved,editTarget=!moved&&drag.editOnTap?drag.d:null;drag=null;chart.clearCrosshairPosition();touch.style.display='none';if(moved){save();}else historyBefore=null;renderToolbar();if(editTarget)beginTextEdit(editTarget,false,e.pointerType==='touch'?e.pointerId:null);}else if(active==='highlight')commit();else if(gesture?.touchPlacement&&draft){const count=tools.find(t=>t[0]===active)?.[3];ghost=null;snapFeedback=null;chart.clearCrosshairPosition();if(count&&draft.p.length===count)completeDraft();}else if(gesture?.two&&gesture.drag&&draft&&ghost){draft.p.push(ghost);ghost=null;completeDraft();}gesture=null;};touch.onpointercancel=()=>{snapFeedback=null;if(drag?.points){drag.d.p=drag.points;if(drag.endTime!==undefined)drag.d.endTime=drag.endTime;revision++;}drag=null;historyBefore=null;choose(null);};
// Handle the drawing gesture before the web host opens its chart menu.
document.addEventListener('contextmenu',e=>{
 if(e.target.closest?.('#draw-text-input,#draw-text-properties,#draw-text-resize'))return;
 if(!active&&!draft&&!gesture&&!drag)return;
 e.preventDefault();e.stopImmediatePropagation();
 if(active==='path'){finish();return;}
 touch.onpointercancel();editor.style.display='none';delete editor.dataset.drawing;
 renderToolbar();
},true);
editor.querySelector('input').onkeydown=e=>{
 if(e.isComposing||!['Escape','Enter'].includes(e.key))return;
 e.preventDefault();e.stopPropagation();
 editor.querySelector(e.key==='Escape'?'#draw-cancel':'#draw-save').click();
};
editor.querySelector('#draw-save').onclick=()=>{const existing=drawings.find(d=>d.id===editor.dataset.drawing);if(existing&&!existing.locked&&!locked){remember();existing.text=editor.querySelector('input').value.trim()||'Text';save();}delete editor.dataset.drawing;if(draft){draft.text=editor.querySelector('input').value.trim()||'Text';commit();}editor.style.display='none';};editor.querySelector('#draw-cancel').onclick=()=>{editor.style.display='none';delete editor.dataset.drawing;choose(null);};
function needsRectangleHistory(){
 if(hidden||!previous.length||!(timeToScreenCoordinate(previous[0].time)>plotLeft()))return false;
 return drawings.some(d=>d.type==='rect'&&drawingVisible(d)&&d.p.some(point=>point.time<previous[0].time));
}
window.chartDrawingActions={needsRectangleHistory,horizontalRay:id=>{const d=drawings.find(d=>d.id===id&&d.type==='hray');return d?clone(d):null;},undo:()=>applyHistory(),redo:()=>applyHistory(true),shortcut:drawingHistoryShortcut,count:()=>visibleDrawings().length,removeAll:()=>{if(!visibleDrawings().length)return;remember();drag=null;drawings=drawings.filter(d=>!drawingVisible(d));selected=null;choose(null);save();renderToolbar();}};
window.configureDrawings=(config)=>{if(config.key===loadedKey)return;stayInDrawingMode=false;clearTimeout(toolsLeaveTimer);toolsPreview=false;suppressLogoHover=false;textResize=null;if(textEdit)finishTextEdit(true);flushDrawingSave();closeDrawingSyncMenu();clearTimeout(peerDrawingTimer);peerDrawingOps.clear();seenPeerOps.clear();syncGeneration++;loadedKey=config.key;revision++;const value=config.value||{};toolStyles={};for(const t of tools){const v=value.toolStyles?.[t[0]];if(!v)continue;const clean={};if(/^#[0-9a-f]{6}$/i.test(v.color))clean.color=v.color;if([1,2,3,4].includes(v.width))clean.width=v.width;if(typeof v.dash==='boolean')clean.dash=v.dash;if(t[0]==='fib'&&Object.hasOwn(fibLevels,v.fibPreset))clean.fibPreset=v.fibPreset;if(t[0]==='path')Object.assign(clean,pathOptions(v));if(t[0]==='text'){if(Number.isFinite(v.fontSize)&&v.fontSize>=8&&v.fontSize<=72)clean.fontSize=v.fontSize;for(const key of ['bold','italic'])if(typeof v[key]==='boolean')clean[key]=v[key];}toolStyles[t[0]]=clean;}order=Array.isArray(value.order)?[...new Set([...value.order.filter(id=>referenceOrder.includes(id)),...referenceOrder])]:[...referenceOrder];magnet=['off','weak','strong'].includes(value.magnet)?value.magnet:'weak';drawings=Array.isArray(value.drawings)?value.drawings.filter(validDrawing).slice(0,200):[];for(const d of drawings){if(!value.toolStyles?.[d.type]&&(d.color||d.width||d.dash!==undefined))toolStyles[d.type]=JSON.parse(JSON.stringify({color:d.color,width:d.width,dash:d.dash,...(d.type==='path'?pathOptions(d):{})}));}favorites=Array.isArray(value.favorites)?value.favorites.filter(id=>tools.some(t=>t[0]===id)):tools.map(t=>t[0]);collapsed=value.collapsed!==false;locked=value.locked===true;hidden=value.hidden===true;toolsVisible=false;syncToolVisibility();selected=null;undo=[];redo=[];historyBefore=null;choose(null);renderToolbar();syncState=clone(value.syncState||{revision:0,pending:[],migrated:false});restoreDrawingScopes();revision++;void syncDrawings();};
touch.addEventListener('dblclick',e=>{
 if(active==='path'&&draft){e.preventDefault();finish();}
});
 document.addEventListener('keydown',e=>{if(drawingHistoryShortcut(e))return;if(e.isComposing||e.target?.isContentEditable)return;if(e.target instanceof HTMLInputElement||e.target instanceof HTMLTextAreaElement||e.target instanceof HTMLSelectElement)return;if(e.key==='Escape'){if(active==='path'&&draft?.p.length>=2){e.preventDefault();finish(false);}else{selected=null;choose(null);revision++;}}else if(['Delete','Backspace'].includes(e.key)&&selected){e.preventDefault();deleteSelected();}else if(e.key==='Enter'&&active==='path')finish();});
// Capture the gesture before the chart library consumes touch events. A chart
// pan, drawing edit, or control tap must never be treated as a blank-area tap.
let outsideTap=null;
function outsideTarget(target){
 return target instanceof Element&&!target.closest('#draw-toolbar,#draw-menu,#draw-properties,#draw-text-properties,#draw-text-input,#draw-magnet,#draw-editor,#draw-touch,[data-drawing],button,input,textarea,select')&&
 (document.getElementById('chart').contains(target)||target===svg||target===document.body);
}
function beginOutsideTap(e,p){
 outsideTap=!active&&!drag&&selected&&outsideTarget(e.target)?{x:p.clientX,y:p.clientY,id:selected,moved:false}:null;
}
function moveOutsideTap(p){if(outsideTap&&Math.hypot(p.clientX-outsideTap.x,p.clientY-outsideTap.y)>6)outsideTap.moved=true;}
function endOutsideTap(e,p){
 if(!outsideTap)return;moveOutsideTap(p);const tap=outsideTap;outsideTap=null;
 if(tap.moved||active||drag||selected!==tap.id||!outsideTarget(e.target))return;
 selected=null;snapFeedback=null;chart.clearCrosshairPosition();revision++;renderToolbar();
}
document.addEventListener('pointerdown',e=>{if(e.pointerType!=='touch')beginOutsideTap(e,e);},true);
document.addEventListener('pointermove',e=>{if(e.pointerType!=='touch')moveOutsideTap(e);},true);
document.addEventListener('pointerup',e=>{if(e.pointerType!=='touch')endOutsideTap(e,e);},true);
document.addEventListener('touchstart',e=>{if(e.touches.length===1)beginOutsideTap(e,e.touches[0]);else outsideTap=null;},{capture:true,passive:true});
document.addEventListener('touchmove',e=>{if(e.touches.length===1)moveOutsideTap(e.touches[0]);else outsideTap=null;},{capture:true,passive:true});
document.addEventListener('touchend',e=>{if(!e.touches.length&&e.changedTouches.length===1)endOutsideTap(e,e.changedTouches[0]);else outsideTap=null;},{capture:true,passive:true});
document.addEventListener('touchcancel',()=>{outsideTap=null;},true);
document.addEventListener('pointercancel',e=>{if(e.pointerType!=='touch')outsideTap=null;},true);
let drawingChartKey=null;
const receiveChart=window.receive;
window.receive=packet=>{
 const next=[packet.con_id,packet.generation,packet.interval,packet.session].join(':');
 if(next!==drawingChartKey){
  if(drag?.points){drag.d.p=drag.points;if(drag.endTime!==undefined)drag.d.endTime=drag.endTime;}
  if(textEdit)finishTextEdit(true);drag=null;selected=null;cursor=null;editor.style.display='none';closeDrawingSyncMenu();choose(null);revision++;drawingChartKey=next;
 }
 return receiveChart(packet);
};
// Drawing prices join the shared DOM price-axis label allocator.
// These are analysis annotations only; no order state or broker action is involved.
const drawingPriceLabels=new Map();
window.drawingPriceAxisLines=()=>[...drawingPriceLabels].map(([key,item])=>['drawing:'+key,item.line]);
function syncDrawingPriceLabels(){
 const wanted=new Map();
 if(!hidden)for(const d of [...visibleDrawings(),...(draft?[draft]:[])]){
  let prices=[];
  if(['hray','price','up','down'].includes(d.type))prices=d.p.slice(0,1).map(p=>p.price);
  else if(['trend','info','channel','long','short','range','arrow','rect','triangle','curve'].includes(d.type))prices=d.p.map(p=>p.price);
  for(const [i,price] of prices.entries()){
   if(!Number.isFinite(price)||price<=0)continue;
   const color=d.color||(['long','short'].includes(d.type)?['#315fc4','#b54747','#287b56'][i]:'#315fc4');
   wanted.set(d.id+':'+i,{price,color,lineVisible:false,axisLabelVisible:false,title:''});
  }
 }
 for(const [key,item] of drawingPriceLabels)if(!wanted.has(key)){series.removePriceLine(item.line);drawingPriceLabels.delete(key);}
 for(const [key,options] of wanted){const signature=JSON.stringify(options),old=drawingPriceLabels.get(key);
  if(!old)drawingPriceLabels.set(key,{line:series.createPriceLine(options),signature});
  else if(old.signature!==signature){old.line.applyOptions(options);old.signature=signature;}
 }
}
let lastRender='';function render(){requestAnimationFrame(render);positionTextControls();const range=chart.timeScale().getVisibleLogicalRange();const fingerprint=JSON.stringify([range,innerWidth,innerHeight,plotLeft(),drawingChartKey,previous.length,previous[0],previous.at(-1),revision,draft,ghost,cursor,snapFeedback,selected,active,locked,hidden,series.priceToCoordinate(1),series.priceToCoordinate(2)]);if(fingerprint!==lastRender){lastRender=fingerprint;
 showDrawingPrice(active?cursor:drag?.d.type==='range'&&Number.isInteger(drag.index)?drag.d.p[drag.index]:null);
 syncDrawingPriceLabels();const oldLayer=svg;const rebuildTextLayer=drawings.some(d=>d.type==='text'||d.type==='note')||draft?.type==='text'||draft?.type==='note';if(rebuildTextLayer){svg=oldLayer.cloneNode(false);}fitPlotLayer(svg,innerHeight-30);svg.replaceChildren();if(!hidden){visibleDrawings().forEach(d=>paint(d));if(draft){const count=tools.find(t=>t[0]===draft.type)[3];paint(ghost&&(draft.p.length<count||(draft.type==='path'&&draft.p.length<400))?{...draft,p:[...draft.p,ghost]}:draft,true);}paintSnap();paintCursor();}if(rebuildTextLayer)oldLayer.replaceWith(svg);}}syncToolVisibility();renderToolbar();render();
})();
