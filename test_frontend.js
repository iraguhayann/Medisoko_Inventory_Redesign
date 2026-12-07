// End-to-end test: runs the REAL index.html code (all screens) against the REAL server. Usage: node test_frontend.js
const fs=require('fs'), vm=require('vm'), path=require('path'), {spawn,execFileSync}=require('child_process'), os=require('os');
const PORT=8765, BASE=`http://127.0.0.1:${PORT}`, DB=path.join(fs.mkdtempSync(path.join(os.tmpdir(),'ms-')),'t.db');
const PYTHON=process.env.PYTHON || (process.platform==='win32'?'python':'python3');
const env={...process.env, MEDISOKO_DB:DB, PORT:String(PORT)};
let n=0; const ok=(c,m)=>{ if(!c){ console.log('FAIL',m); process.exit(1);} n++; console.log('ok  ',m); };
const sleep=ms=>new Promise(r=>setTimeout(r,ms));

function newBrowser(){            // a tiny fake browser, just enough for index.html
  const handlers=[], ids={}, store={}, lists={};
  const dummy=new Proxy(function(){}, {get:(t,k)=>typeof k==='symbol'?undefined:dummy, set:()=>true, apply:()=>dummy});
  const app=new Proxy({html:''}, {get:(t,k)=>k==='innerHTML'?t.html:(k in t?t[k]:dummy), set:(t,k,v)=>{t[k==='innerHTML'?'html':k]=v;return true;}});
  const mem=()=>({getItem:k=>store[k]??null,setItem:(k,v)=>{store[k]=String(v)},removeItem:k=>{delete store[k]}});
  const document={addEventListener:(t,f,c)=>handlers.push({t,f,c:!!c}), querySelector:s=>s==='#app'?app:dummy, querySelectorAll:s=>lists[s]||[], getElementById:i=>(typeof i==='string'&&ids[i])||dummy, body:dummy, activeElement:{id:''}, documentElement:dummy};
  const sb={document, localStorage:mem(), sessionStorage:mem(), navigator:{}, console, confirm:()=>true, prompt:()=>null, alert(){}, setTimeout, clearTimeout, scrollTo(){}, setInterval:(fn,ms)=>({fn,ms}), clearInterval(){}, fetch:(p,o)=>fetch(BASE+p,o), URL, Blob:function(){}, requestAnimationFrame:f=>f()};
  sb.window=sb; vm.createContext(sb);
  const html=fs.readFileSync(path.join(__dirname,'index.html'),'utf8');
  [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].forEach(m=>vm.runInContext(m[1],sb));
  const click=async(a,data={})=>{ let stopped=false; const el={dataset:{a,...data}};
    const ev={key:'',target:{closest:s=>s==='[data-a]'?el:null,dataset:{}}, stopImmediatePropagation(){stopped=true}, preventDefault(){}};
    for(const h of handlers.filter(h=>h.t==='click'&&h.c)){ await h.f(ev); if(stopped) return; }
    for(const h of handlers.filter(h=>h.t==='click'&&!h.c)) h.f(ev); };
  const $=code=>vm.runInContext(code,sb);
  const fire=async(type,target)=>{ for(const h of handlers.filter(h=>h.t===type)) await h.f({target:{dataset:{},classList:{contains:()=>false},...target},key:'',stopImmediatePropagation(){},preventDefault(){}}); };
  return {$, click, fire, setAll:(sel,arr)=>{lists[sel]=arr}, html:()=>app.html, type:(id,v)=>{ids[id]={value:v}}, sb};
}

(async()=>{
  const py=spawn(PYTHON,['-c','import seed,server;seed.run(demo_data=True);server.init_db(server.connect())'],{cwd:__dirname,env}); await new Promise(r=>py.on('close',r));
  const srv=spawn(PYTHON,['server.py'],{cwd:__dirname,env,stdio:'ignore'}); await sleep(2500);
  try{
    const b=newBrowser();
    ok(b.html().includes('id="em"'),'login screen shows email + password form');
    ok(!b.html().includes('Demo prototype'),'no "demo prototype" banner');
    b.type('em','pharmacy@demo.rw'); b.type('pw','wrong'); await b.click('dologin');
    ok(b.$('S.session')===null,'wrong password does not log in');
    b.type('pw','demo1234'); await b.click('dologin');
    ok(b.$('S.session.role')==='pharmacy' && b.html().length>500,'pharmacy login works, home screen renders');
    ok(b.$('S.wholesalers.length')===4,'wholesalers come from the server');
    b.$("ui.draft=newDraft([itemFromCat('paracetamol-500',1)]); ui.view='new'; render();");
    ok(b.html().includes('Purchase as') && b.html().includes('Loose tablets'),'pharmacy requisition supports pack or loose-unit purchasing');
    b.$("ui.draft=null; ui.view='home'; render();");

    // new request through the real new-request screen state
    b.$("ui.draft=newDraft([itemFromCat('paracetamol-500',10),itemFromCat('amoxicillin-500',5),{key:'custom-1',name:'Special syrup',detail:'Custom item',pack:'Pack',base:null,qty:2}]); ui.draft.wids=S.wholesalers.map(w=>w.id); ui.view='new';");
    await b.click('send');
    ok(b.$('S.orders.length')===1 && b.$('S.orders[0].items.length')===3,'request saved on the server (3 items)');
    ok(b.$('S.orders[0].quoteDeadline-S.orders[0].createdAt')===24*60*60*1000,'new requisition receives a 24-hour quotation deadline by default');
    const oid=b.$('S.orders[0].id'), wids=b.$('S.orders[0].wids');
    for(const v of ['home','orders','order','compare','new','wholesalers','profile']) ok(b.$(`ui.view='${v}'; ui.id=${v==='order'||v==='compare'?`'${oid}'`:'null'}; ui.draft=ui.draft||newDraft(); render(); true`),`pharmacy screen "${v}" renders`);
    await b.click('signout'); ok(b.$('S.session')===null,'sign out');

    // each wholesaler: login, see only own request, send a quote
    const prices={}; let k=0;
    for(const email of ['wholesaler1@demo.rw','wholesaler2@demo.rw','wholesaler3@demo.rw']){
      b.type('em',email); await b.click('dologin');
      const wid=b.$('S.session.wid'); b.$("ui.view='prices'; render();");
      ok(b.html().includes('Inventory') && b.html().includes('Full packs in stock') && b.html().includes('Loose-unit price'),'wholesaler Inventory screen renders stock and price controls');
      ok(b.$('S.orders.length')===1 && b.$('S.orders[0].wids.length')===1,`${email}: sees the request, only itself invited`);
      for(const v of ['whome','requests','request','prices','wprofile']) b.$(`ui.view='${v}'; ui.id='${oid}'; render(); true`);
      ok(true,'wholesaler screens render');
      if(email.startsWith('wholesaler3')){ await b.click('decline',{id:oid}); ok(b.$(`S.orders[0].declined['${wid}']`)===true,'wholesaler 3 declined'); }
      else { k++; const base=2000-200*k; prices[wid]=base;
        b.$(`ui.qd={oid:'${oid}',deliveryDays:1,validUntil:'2099-01-01',note:'',lines:{}}; S.orders[0].items.forEach(it=>{ui.qd.lines[it.key]={avail:it.key!=='custom-1'&&!it.key.startsWith('i'),price:${base},expiry:''}});`);
        await b.click('sendquote',{id:oid}); ok(b.$(`Object.keys(S.orders[0].quotes).length`)===1,`${email}: quote sent`); }
      await b.click('signout');
    }
    // pharmacy compares and places the order with the cheapest wholesaler
    b.type('em','pharmacy@demo.rw'); await b.click('dologin');
    ok(b.$('Object.keys(S.orders[0].quotes).length')===2,'pharmacy sees both quotes');
    b.$(`ui.view='compare'; ui.id='${oid}'; ui.cmpSel=cheapestSel(O('${oid}')); render();`);
    await b.click('place',{id:oid});
    const w=b.$("Object.keys(S.orders[0].po)[0]"); ok(b.$('Object.keys(S.orders[0].po).length')===1 && b.$(`S.orders[0].po['${w}'].status`)==='sent','order placed with the cheapest wholesaler');
    ok(w===Object.keys(prices).sort((a,c)=>prices[a]-prices[c])[0],'the cheapest wholesaler (wholesaler 2) got the order');
    await b.click('signout');

    // A wholesaler that never quoted is notified after the pharmacy awards the order.
    b.type('em','wholesaler4@demo.rw'); await b.click('dologin');
    const w4=b.$('S.session.wid');
    ok(b.$(`S.orders[0].missed['${w4}']!=null && S.orders[0].outcomes['${w4}']==='missed'`),'non-responding wholesaler receives a persisted missed/loss outcome');
    b.$("ui.view='requests'; ui.wtab='missed'; render();");
    ok(b.html().includes('Missed · Loss') && b.html().includes('Missed'),'wholesaler Requests has a dedicated Missed tab');
    await b.click('openr',{id:oid});
    ok(b.html().includes('You missed this opportunity') && b.html().includes('recorded as a'),'missed request detail explains the failure and loss');
    ok(b.$(`!!S.orders[0].missedSeen['${w4}']`),'opening the missed outcome acknowledges its notification');
    ok(!b.html().includes('<span class="dot">1</span>'),'acknowledged missed outcome clears the Requests navigation badge');
    b.$("ui.view='requests'; ui.wtab='missed'; render();");
    ok(b.html().includes('Missed · Loss'),'acknowledged missed opportunity remains in Missed history');
    await b.click('signout');

    // A wholesaler who quoted but was not selected gets a loss, not a perpetually pending quote.
    b.type('em','wholesaler1@demo.rw'); await b.click('dologin');
    const w1=b.$('S.session.wid');
    ok(b.$(`S.orders[0].outcomes['${w1}']==='lost' && wStats('${w1}').losses===1`),'quoted but unselected wholesaler receives a loss and updated win/loss stats');
    await b.click('signout');

    // that wholesaler confirms and dispatches
    for(const e of ['wholesaler1@demo.rw','wholesaler2@demo.rw']){ b.type('em',e); await b.click('dologin'); if(b.$(`S.orders[0].po['${b.$('S.session.wid')}']`)){ await b.click('confirm',{id:oid}); await b.click('dispatch',{id:oid}); ok(b.$(`S.orders[0].po['${b.$('S.session.wid')}'].status`)==='dispatched','wholesaler confirmed + dispatched'); } await b.click('signout'); }
    // pharmacy receives and pays
    b.type('em','pharmacy@demo.rw'); await b.click('dologin');
    await b.click('received',{id:oid,w}); ok(b.$(`S.orders[0].po['${w}'].status`)==='delivered','pharmacy marked received');
    b.$(`ui.modal={type:'pay',id:'${oid}',w:'${w}',method:'Mobile Money'}`); await b.click('pay',{id:oid,w});
    ok(b.$(`S.orders[0].po['${w}'].paid`)===true,'payment recorded on the server');
    b.$(`ui.view='order'; ui.id='${oid}'; render();`); ok(b.html().length>500,'finished order screen renders');

    // ===== Smart Import: a messy real-world workbook, driven through the real screens =====
    const xlsx64=execFileSync(PYTHON,['-c',`
import base64,io
from openpyxl import Workbook
wb=Workbook(); wb.active.title='Cover'; wb.active['B2']='Pharmacy July order sheet'
ws=wb.create_sheet('Orders July')
for i,h in enumerate(['Drug','Dosage','Qty needed','Current stock']): ws.cell(6,3+i,h)
rows=[('Paracetamol','500 mg',10,40),('PCM 500mg tabs','',5,2),('Mystery tonic','',2,1),('Ibuprofen 200mg','',1,0),('Metformin 500mg','','ten',3),('Cetirizine','10 mg',4,9)]
for r,(a,b2,c,d) in enumerate(rows,7):
    ws.cell(r,3,a); ws.cell(r,4,b2 or None); ws.cell(r,5,c); ws.cell(r,6,d)
b=io.BytesIO(); wb.save(b); print(base64.b64encode(b.getvalue()).decode())`]).toString().trim();
    b.sb.__b64=xlsx64;
    const imp=await b.$("__ms.api('POST','/api/imports',{purpose:'procurement',filename:'july.xlsx',content_base64:__b64})");
    ok(imp.suggestion&&imp.suggestion.header_row===6&&imp.sheet_name==='Orders July','upload suggests the right worksheet and heading row (row 6, not row 1)');
    b.sb.__impid=imp.id;
    await b.$("(async()=>{ui.importCfg=null;ui.importBatch=await __ms.api('GET','/api/imports/'+__impid);ui.view='import';render();})()");
    ok(b.$("importCfg(ui.importBatch).map['2']")==='medicine'&&b.$("importCfg(ui.importBatch).map['4']")==='quantity','columns C and E auto-mapped to medicine and quantity');
    ok(b.$("importCfg(ui.importBatch).map['5']")===undefined,'"Current stock" is NOT mistaken for the quantity to order');
    ok(b.html().includes('We found your table automatically')&&b.html().includes('data-map-index="2"'),'screen shows the suggestion banner and a meaning dropdown above each column');
    // regression: scrolling the preview used to wipe the user's choices
    b.type('preview-start','1'); await b.click('previewimport');
    ok(b.$("ui.importCfg.map['2']")==='medicine'&&b.$("ui.importCfg.header")===6,'scrolling the preview keeps the chosen columns and heading row');
    await b.fire('change',{dataset:{mapIndex:'5'},value:'quantity'});
    ok(b.$("ui.importCfg.map['5']")==='quantity'&&b.$("ui.importCfg.map['4']")===undefined,'choosing a meaning for a column frees it from the previous column');
    await b.fire('change',{dataset:{mapIndex:'4'},value:'quantity'});
    ok(b.$("ui.importCfg.map['4']")==='quantity'&&b.$("ui.importCfg.map['5']")===undefined,'and it can be switched back');
    await b.click('setheader',{row:'7'});
    ok(b.$("ui.importCfg.header")===7&&b.$("ui.importCfg.start")===8,'clicking a row number makes it the heading row');
    await b.click('setheader',{row:'6'});
    ok(b.$("ui.importCfg.map['2']")==='medicine','columns are re-detected from the clicked heading row');
    await b.fire('change',{id:'import-sheet',value:'Cover'});
    ok(b.html().includes('could not recognise the headings')&&b.$("ui.importCfg.header")===0,'a worksheet without recognisable headings asks the user to choose');
    await b.fire('change',{id:'import-sheet',value:'Orders July'});
    ok(b.$("ui.importCfg.header")===6,'switching back to the data worksheet restores the suggestion');

    await b.click('configureimport');
    const sum=b.$("ui.importBatch.summary");
    ok(sum.matched===2&&sum.unmatched===3&&sum.invalid===1,`rows staged: 2 matched, 3 need a match, 1 invalid (got ${JSON.stringify(sum)})`);
    ok(b.$("ui.importBatch.rows[0].match.name")==='Paracetamol'&&b.html().includes('→'),'matched rows show which catalogue medicine they matched');
    ok(b.html().includes('Needs attention (4)')&&b.html().includes('Did you mean'),'review opens on "Needs attention" with suggestions');
    const rowOf=name=>b.$(`ui.importBatch.rows.find(r=>r.data.medicine==='${name}')`);
    // 1) one-click suggestion
    await b.click('pickmatch',{row:String(rowOf('PCM 500mg tabs').id),pid:'paracetamol-500'});
    ok(rowOf('PCM 500mg tabs').state==='matched'&&rowOf('PCM 500mg tabs').match_method==='manual','one click on a suggestion matches the row (catalogue ids are text, not numbers)');
    // 2) search the catalogue inline
    await b.click('matchimportrow',{row:String(rowOf('Mystery tonic').id)});
    b.$("ui.importMatch.q='amlodipine'"); await b.$('__ms.importMatchSearch()');
    ok(b.$("ui.importMatch.results.some(p=>p.id==='amlodipine-5')")&&b.html().includes('Use this'),'inline catalogue search lists results with a "Use this" button');
    await b.click('pickmatch',{row:String(rowOf('Mystery tonic').id),pid:'amlodipine-5'});
    ok(rowOf('Mystery tonic').state==='matched','a medicine found by search can be chosen for an unrecognised row');
    // 3) contradiction asks for confirmation, then records the override
    await b.click('pickmatch',{row:String(rowOf('Ibuprofen 200mg').id),pid:'ibuprofen-400'});
    ok(rowOf('Ibuprofen 200mg').match_method==='manual_override','a 200 mg row matched to a 400 mg product needs (and records) an explicit override');
    // 4) fix an invalid quantity
    await b.$(`__ms.importRowAction(${rowOf('Metformin 500mg').id},{action:'edit',data:{medicine:'Metformin',strength:'500 mg',quantity:'10'}})`);
    ok(rowOf('Metformin').state==='matched','correcting an invalid quantity re-validates and matches the row');
    // 5) "Paracetamol" and "PCM 500mg tabs" are now the same medicine twice: flagged, and the commit is refused
    b.$("ui.importFilter='matched'"); b.$('render()');
    ok(b.html().includes('Same medicine also on sheet row')&&b.html().includes('rows list the same medicine twice'),'duplicate medicines are flagged on screen');
    b.setAll('.import-wh:checked',[{value:String(b.$('S.wholesalers[0].id'))}]);
    await b.click('commitimport');
    ok(b.$('ui.importBatch')!==null&&String(b.$('ui.toast')).includes('appears on sheet rows'),'the server refuses to create a requisition with a duplicate medicine');
    await b.click('excludeimportrow',{row:String(rowOf('PCM 500mg tabs').id)});
    // 6) exclude one more, then create the requisition
    await b.click('excludeimportrow',{row:String(rowOf('Ibuprofen 200mg').id)});
    ok(rowOf('Ibuprofen 200mg').state==='excluded','a row can be excluded');
    const before=b.$('S.orders.length');
    b.setAll('.import-wh:checked',[{value:String(b.$('S.wholesalers[0].id'))}]);
    await b.click('commitimport');
    ok(b.$('S.orders.length')===before+1&&b.$('S.orders[0].items.length')===4,'requisition created from the 4 confirmed rows (excluded rows left out)');
    ok(b.$("ui.importBatch")===null,'import closes after commit');
    // browser holds no data after logout
    ok(b.sb.localStorage.getItem('medisoko-demo-v1')===null,'no data left in localStorage');
    console.log(`\nALL ${n} FRONTEND CHECKS PASSED`);
  }catch(e){ console.log('ERROR',e); process.exitCode=1; }
  finally{ srv.kill(); }
})();
