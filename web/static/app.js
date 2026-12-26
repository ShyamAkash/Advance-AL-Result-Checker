'use strict';
const $=id=>document.getElementById(id);
const workerId=crypto.randomUUID();
let config,role=null,fileId=null,fileInfo=null,current=null,token='',widgetId=null,widgetLoading=false;
let busy=false,healthy=true,offset=0,polling=false,renewing=false,nextRenewAt=0,timer=null,noticeTimer;
let listView='active',rowView='saved',dataOnly=false,rowsRequest=0,filesRequest=0;
let filesKey='',rowsKey='',rowsQuery='',filesSearch='',filesYear='',cachedFiles=[],rowsSearchTimer=null,pendingContinueFileId=null;
let superView=false,nextPresenceAt=0,presenceBusy=false,connectionsKey='';
let nonecapConfig={enabled:false,user_keys_allowed:false,common_key_allowed:false,common_key_configured:false,has_own_key:false,nonecap_enabled:false,nonecap_user_keys_allowed:false,nonecap_common_key_allowed:false},autoSolving=false,autoSolveAll=false,autoSolveSize=5;
let accessSettingsSaving=false,accessSettingsVersion=0;
let driveReady=false,driveConnecting=false;let driveSetup={ready:false,issues:[]};
let driveSyncing=false;const driveRetryAt=new Map();
function manager(){return role==='admin'||role==='superadmin';}
function home(){return role==='superadmin'?'/superadmin':role==='admin'?'/admin':'/';}
function notify(message,error=false){clearTimeout(noticeTimer);$('notice').textContent=message;$('notice').className=error?'error':'';$('notice').hidden=false;noticeTimer=setTimeout(()=>$('notice').hidden=true,4500);}
function workMessage(message,error=false){$('work-message').textContent=message;$('work-message').className=error?'error':'';}
async function api(path,options={}){let response;try{response=await fetch(path,{credentials:'same-origin',...options});}catch{const error=new Error('Connection lost.');error.status=0;throw error;}if(!response.ok){let data=await response.json().catch(()=>({}));const error=new Error(typeof data.detail==='string'?data.detail:'Request failed.');error.status=response.status;if(typeof data.error_kind==='string')error.kind=data.error_kind;if(typeof data.retry_after==='number')error.retryAfter=data.retry_after;if(response.status===401){role=null;showLogin();}throw error;}return response;}
const post=body=>({method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
function assignment(){return current?{worker_id:workerId,item_id:current.id,lease_token:current.lease_token}:null;}
function clearSavedApiKey(){for(const name of ['localStorage','sessionStorage']){try{window[name].removeItem('user_api_key');}catch{}}for(const id of ['nonecap-key-input','drive-connection-file']){const input=$(id);if(input)input.value='';}}
function showLogin(){resetUploadPreview();$('upload-report').hidden=true;$('upload-report').textContent='';clearSavedApiKey();nonecapConfig={enabled:false,user_keys_allowed:false,common_key_allowed:false,common_key_configured:false,has_own_key:false,nonecap_enabled:false,nonecap_user_keys_allowed:false,nonecap_common_key_allowed:false};autoSolving=false;autoSolveAll=false;clearInterval(timer);current=null;token='';$('app').hidden=true;$('login').hidden=false;resetCaptcha();}
async function loadNonecapSettings(){
 const version=accessSettingsVersion;
 try{const data=await(await api('/api/nonecap/settings?worker_id='+encodeURIComponent(workerId))).json();if(version===accessSettingsVersion&&!accessSettingsSaving){nonecapConfig=data;renderNonecap();}}catch{}
}
async function saveAccessSettings(){
 if(role!=='superadmin'||accessSettingsSaving)return;
 accessSettingsSaving=true;accessSettingsVersion++;$('nonecap-enabled').disabled=true;$('nonecap-common-key').disabled=true;$('nonecap-user-keys').disabled=true;
 try{
  const options={...post({enabled:$('nonecap-enabled').checked,common_key_allowed:Boolean($('nonecap-common-key').checked),user_keys_allowed:$('nonecap-user-keys').checked}),method:'PUT'};
  const result=await(await api('/api/superadmin/nonecap/settings',options)).json();
  nonecapConfig={...nonecapConfig,...result,enabled:role==='superadmin'||result.nonecap_enabled===true,common_key_allowed:role==='superadmin'||result.nonecap_common_key_allowed===true,user_keys_allowed:role==='superadmin'||result.nonecap_user_keys_allowed===true};
 }catch(error){notify(error.message,true);}
 finally{accessSettingsVersion++;accessSettingsSaving=false;$('nonecap-enabled').disabled=false;$('nonecap-common-key').disabled=false;$('nonecap-user-keys').disabled=false;renderNonecap();}
}
function renderNonecap(){
 const canUseOwnKey=!!(nonecapConfig.enabled&&nonecapConfig.user_keys_allowed);
 $('nav-nonecap-key-btn').hidden=!canUseOwnKey;
 $('nav-nonecap-key-btn').disabled=autoSolving||autoSolveAll;
 const show=nonecapConfig.enabled&&!dataOnly&&(!!current||autoSolving||autoSolveAll);
 $('nonecap-panel').hidden=!show;
 if(show){
  const hasKey=!!(nonecapConfig.has_own_key||nonecapConfig.common_key_allowed||(nonecapConfig.pool_count||0)>0);
  const batchAvailable=healthy&&!busy&&!autoSolving&&!!fileInfo&&fileInfo.remaining>0&&hasKey;
  const canStop=!!fileInfo&&fileInfo.remaining>0;
  const setSolveBtn=(el,size,label)=>{
   if(!el)return;
   const isActive=autoSolveAll&&(typeof autoSolveSize==='number'?autoSolveSize:5)===size;
   el.disabled=(!batchAvailable&&!isActive)||!canStop;
   el.textContent=isActive?'Stop':label;
   el.className=isActive?'plain danger':'outline';
  };
  setSolveBtn($('auto-solve-all'),5,'Solve all (5)');
  setSolveBtn($('auto-solve-50'),50,'Solve all (50)');
  setSolveBtn($('auto-solve-150'),150,'Solve all (150)');
  $('nonecap-key-btn').hidden=!nonecapConfig.user_keys_allowed;
  $('nonecap-key-btn').disabled=autoSolving||autoSolveAll;
  const msgEl=$('auto-solve-message');
  if(!hasKey&&!autoSolving&&!autoSolveAll&&!msgEl.textContent){
   msgEl.textContent=nonecapConfig.user_keys_allowed?'Enter your API key to use auto-solve.':'Common API key is disabled by superadmin.';
   msgEl.className='error';
  }else if(hasKey&&!autoSolving&&!autoSolveAll&&(msgEl.textContent==='Enter your API key to use auto-solve.'||msgEl.textContent==='Common API key is disabled by superadmin.')){
   msgEl.textContent='';
   msgEl.className='';
  }
 }
 const multiBar=$('solve-all-files-bar');
 if(multiBar){
  const hasAnyKey=!!(nonecapConfig.has_own_key||nonecapConfig.common_key_allowed||(nonecapConfig.pool_count||0)>0);
  multiBar.hidden=!(manager()&&nonecapConfig.enabled&&listView==='active'&&hasAnyKey);
 }
 if(role==='superadmin'){
  $('nonecap-enabled').checked=!!nonecapConfig.nonecap_enabled;
  $('nonecap-common-key').checked=!!nonecapConfig.nonecap_common_key_allowed;
  $('nonecap-user-keys').checked=!!nonecapConfig.nonecap_user_keys_allowed;
  const missingCommon=!!nonecapConfig.nonecap_common_key_allowed&&nonecapConfig.common_key_configured===false;
  $('nonecap-common-status').hidden=!missingCommon;
  $('nonecap-common-status').textContent=missingCommon?'Set NONECAP_API in environment variables to enable the common key.':'';
 }
}
function renderControls(){const available=!!current&&healthy&&!busy&&!dataOnly;$('fetch-inline').disabled=!available||!token;$('skip').disabled=!available;$('next').disabled=busy||!!current||!fileInfo||fileInfo.remaining===0||dataOnly;$('back').disabled=busy;$('logout').disabled=busy;$('data-tab').disabled=busy;$('nic').textContent=current?.nic||'—';$('copy-nic').hidden=!current?.nic;$('item-status').textContent=current?.status==='partial'?'Partial':'';$('previous-result').textContent=current?[current.values?.['Student Name'],current.values?.['ICT Grade']].filter(Boolean).join(' · '):'';if(typeof renderNonecap==='function')renderNonecap();}
function renderProgress(){
 if(!fileInfo)return;
 $('file-name').textContent=fileInfo.name;$('progress').textContent=fileInfo.done+' / '+fileInfo.total;
 $('progress-bar').style.width=(fileInfo.total?100*fileInfo.done/fileInfo.total:0)+'%';
 $('data-progress').textContent='Completed '+(fileInfo.complete||0)+' · Partial '+(fileInfo.partial||0)+' · Invalid '+(fileInfo.invalid||0)+(fileInfo.errors?' · Errors '+fileInfo.errors:'')+' · Remaining '+fileInfo.remaining+(fileInfo.review?' · Needs review '+fileInfo.review:'');
 $('check-panel').hidden=dataOnly||fileInfo.remaining===0;$('data-title').textContent=dataOnly?'Results':'Current data';
 $('rows-view').value=rowView;const retryCount=(fileInfo.invalid||0)+(fileInfo.review||fileInfo.errors||0);$('retry-all-invalid').hidden=!manager()||retryCount===0;$('retry-all-invalid').textContent='Retry invalid / review ('+retryCount+')';renderControls();
}
function cell(value){const td=document.createElement('td');td.textContent=value;return td;}
function action(label,handler,primary=false){const button=document.createElement('button');button.className=primary?'':'plain';button.textContent=label;button.addEventListener('click',handler);return button;}
function statusLabel(value){return {complete:'Complete',partial:'Partial',incomplete:'Incomplete',pending:'Pending',error:'Error',invalid:'Invalid NIC'}[value]||value;}
async function loadFiles(){
 const requested=listView,request=++filesRequest;
 const data=await(await api('/api/files'+(requested==='completed'?'?completed=true':''))).json();
 if(listView!==requested||request!==filesRequest||fileId)return;
 queueDriveSync(data.files);
 const baseFiles=data.files.filter(file=>requested==='completed'?file.remaining===0:file.remaining>0);
 const years=[...new Set(baseFiles.map(f=>f.exam_year).filter(Boolean))].sort().reverse();
 const yearSelect=$('files-year');
 const prevYear=typeof filesYear==='string'&&years.includes(filesYear)?filesYear:'';
 if(typeof filesYear==='string')filesYear=prevYear;
 if(yearSelect&&typeof yearSelect.replaceChildren==='function'&&years.join(',')!==(yearSelect._yearsKey||'')){
  yearSelect._yearsKey=years.join(',');
  const allOpt=document.createElement('option');allOpt.value='';allOpt.textContent='All years';
  yearSelect.replaceChildren(allOpt,...years.map(y=>{const o=document.createElement('option');o.value=y;o.textContent=y;return o;}));
  yearSelect.value=years.includes(prevYear)?prevYear:'';
 }
 const term=(typeof filesSearch==='string'?filesSearch:'').trim().toLowerCase();
 const files=baseFiles.filter(file=>{
  if(prevYear&&file.exam_year!==prevYear)return false;
  if(!term)return true;
  const hay=[file.name,file.exam_year||''].join(' ').toLowerCase();
  return hay.includes(term);
 });
 const key=JSON.stringify([role,requested,prevYear,term,files]);if(key===filesKey)return;filesKey=key;
 $('files-body').replaceChildren(...files.map(file=>{
  const row=document.createElement('tr'),name=cell(file.name);name.title=file.name;row.append(name,cell(file.done+' / '+file.total));
  const status=cell(''),label=document.createElement('span');label.className='status '+file.status;label.textContent=statusLabel(file.status);status.append(label);
  if(file.remaining>0&&((file.partial||0)+(file.errors||0)>0)){
   const parts=[];
   if(file.partial)parts.push(file.partial+' partial');
   if(file.review)parts.push(file.review+' need review');
   else if(file.errors)parts.push(file.errors+' error'+(file.errors===1?'':'s'));
   const detail=document.createElement('span');detail.className='sync-pending';
   detail.textContent=parts.join(' · ');
   status.append(detail);
  }
  if(manager()&&(!file.excel_synced||file.onedrive_synced===false)){
   const pending=document.createElement('span');pending.className='sync-pending';
   if(file.onedrive_retry_at)pending.textContent='OneDrive locked · Close workbook in Excel';
   else pending.textContent=file.onedrive_synced===false?'OneDrive pending':'Excel pending';
   status.append(pending);
  }
  if(file.blob_removed_at){
   const rebuilt=document.createElement('span');rebuilt.className='sync-pending';
   rebuilt.textContent='Excel from database';status.append(rebuilt);
  }
  if(manager()&&file.duplicates){
   const hint=document.createElement('span');hint.className='sync-pending';
   hint.textContent=file.duplicates+' duplicates · '+file.reused+' reused';status.append(hint);
  }
  row.append(status);
  const actions=cell('');actions.className='file-actions';
  if(file.remaining){
   actions.append(action('Continue',()=>openFile(file.id),true));
   if(typeof nonecapConfig==='object'&&nonecapConfig?.enabled&&nonecapConfig?.user_keys_allowed){
    actions.append(action('Key & Continue',()=>openNonecapKeyDialog(file.id,file.name)));
   }
  }
  actions.append(action('Data',()=>openFile(file.id,true)),action('Download Excel ↓',()=>download('/api/files/'+file.id+'/excel',file.name)));
  if(manager()&&((file.invalid||0)+(file.review||file.errors||0)>0))actions.append(action('Retry invalid / review',async()=>{if(!window.confirm('Queue eligible invalid and review rows in '+file.name+' again? A new lookup may cost credits.'))return;try{const res=await(await api('/api/admin/files/'+file.id+'/retry',post({}))).json();filesKey='';await loadFiles();notify('Queued '+res.retried+' row'+(res.retried===1?'':'s')+' for retry.');}catch(error){notify(error.message,true);}}));
  if(manager()&&(!file.excel_synced||file.onedrive_synced===false))actions.append(action('Sync',async()=>{try{await api('/api/admin/files/'+file.id+'/sync',post({}));await loadFiles();}catch(error){notify(error.message,true);}}));
  if(manager()){const remove=action('Delete',()=>deleteFile(file));remove.className='plain danger';actions.append(remove);}
  row.append(actions);return row;
 }));$('empty').hidden=!!files.length;
}
async function deleteFile(file){
 if(!manager()||busy)return;
 if(!window.confirm((file.onedrive_linked?'Remove the app’s copy of this linked workbook? The original OneDrive file stays.\n':'')+'Move "'+file.name+'" to the recycle bin?\nA superadmin can restore it.'))return;
 busy=true;filesRequest++;renderControls();
 try{await api('/api/admin/files/'+file.id,{...post({confirmed:true}),method:'DELETE'});filesKey='';await loadFiles();notify('Moved to recycle bin.');}
 catch(error){if(error.status===404){filesKey='';await loadFiles().catch(e=>notify(e.message,true));notify('File already deleted.');}else notify(error.message,true);}
 finally{busy=false;renderControls();}
}
async function loadRows(){
 if(!fileId)return;
 const requested=fileId,position=offset,view=rowView,query=(typeof rowsQuery==='string'?rowsQuery:'').trim(),request=++rowsRequest;
 const qs=query?'&q='+encodeURIComponent(query):'';
 const data=await(await api('/api/files/'+requested+'/rows?offset='+position+'&view='+view+qs)).json();
 if(fileId!==requested||offset!==position||rowView!==view||request!==rowsRequest)return;
 const key=JSON.stringify([requested,position,view,query,data]);if(key===rowsKey)return;rowsKey=key;
 $('rows-body').replaceChildren(...data.rows.map(item=>{
  const row=document.createElement('tr');
  for(const key of config.columns)row.append(cell(item.values[key]||'—'));
  const status=cell(item.needs_review?'Needs review · '+(item.note||statusLabel(item.status)):statusLabel(item.status));status.className='status '+item.status;status.title=item.note||'';row.append(status);
  const act=cell('');
  if((item.needs_review||item.status==='invalid'||item.status==='error')&&item.id&&/^(?:[0-9]{12}|[0-9]{9}[VX])$/.test(item.values.NIC)){
   const btn=action('Retry',async()=>{
    if(!window.confirm('Queue this ID again? A new lookup may cost credits.'))return;
    btn.disabled=true;
    try{
     const res=await(await api('/api/files/'+requested+'/items/'+item.id+'/retry',post({}))).json();
     if(requested!==fileId)return;
     if(res.file)fileInfo=res.file;
     rowsKey='';renderProgress();await loadRows();
     notify('Queued '+item.values.NIC+' for retry.');
    }catch(error){btn.disabled=false;notify(error.message,true);}
   });
   btn.className='plain retry-btn';act.append(btn);
  }
  row.append(act);return row;
 }));
 $('rows-empty').hidden=!!data.rows.length;$('previous-page').disabled=offset===0;$('next-page').disabled=!data.has_more;
 $('rows-page').textContent=data.rows.length?(offset+1)+'–'+(offset+data.rows.length):'0';
}
function leaveWorkView(){autoSolving=false;autoSolveAll=false;current=null;fileId=null;fileInfo=null;dataOnly=false;rowsRequest++;filesRequest++;filesKey='';rowsKey='';healthy=true;resetCaptcha();history.replaceState({},'',home());$('work-view').hidden=true;$('files-view').hidden=false;}
async function refresh(){if(polling||!role||document.hidden)return;polling=true;const requested=fileId;try{if(superView){await Promise.all([loadDashboard(),loadNonecapSettings(),loadPoolKeys()]);return;}if(typeof loadNonecapSettings==='function')await loadNonecapSettings();if(requested){const update=await(await api('/api/files/'+requested)).json();if(fileId!==requested)return;fileInfo=update;queueDriveSync([fileInfo]);renderProgress();await loadRows();}else await loadFiles();}catch(error){if(error.status===404&&requested&&fileId===requested&&!busy){leaveWorkView();await loadFiles().catch(e=>notify(e.message,true));notify('File deleted.');}else notify(error.message,true);}finally{polling=false;}}
async function release(){
 const previous=fileId;
 current=null;healthy=true;resetCaptcha();
 if(previous&&!dataOnly){
  try{await api('/api/files/'+previous+'/stop',post({worker_id:workerId}));}
  catch(error){if(error.status!==404)notify('Could not confirm the stop. The run will expire automatically.',true);}
 }
 renderControls();
}
async function skipItem(){
 if(busy||!current)return;
 busy=true;renderControls();
 try{
  await api('/api/files/'+fileId+'/release',post(assignment()));
  current=null;healthy=true;resetCaptcha();
 }catch(error){workMessage(error.message,true);return;}
 finally{busy=false;renderControls();}
 await claim();
}
async function openFile(id,readOnly=false){
 if(busy)return;superView=false;$('super-view').hidden=true;autoSolving=false;autoSolveAll=false;$('auto-solve-message').textContent='';$('auto-solve-message').className='';busy=true;renderControls();await release();fileId=id;fileInfo=null;offset=0;dataOnly=readOnly;rowView=readOnly?'complete':'saved';rowsQuery='';if($('rows-search'))$('rows-search').value='';rowsRequest++;filesRequest++;rowsKey='';
 history.replaceState({},'',home()+'?file='+encodeURIComponent(id)+(readOnly?'&view=data':''));
 $('files-view').hidden=true;$('work-view').hidden=false;$('rows-body').replaceChildren();$('rows-empty').hidden=true;$('check-panel').hidden=readOnly;workMessage('');
 try{fileInfo=await(await api('/api/files/'+id)).json();dataOnly=readOnly||fileInfo.remaining===0;if(dataOnly)rowView='complete';renderProgress();await loadRows();busy=false;if(!dataOnly)await claim();}
 catch(error){notify(error.message,true);}finally{busy=false;renderControls();sendPresence(true);}
}
async function claim(){if(busy||!fileId||current||dataOnly)return;busy=true;renderControls();try{const data=await(await api('/api/files/'+fileId+'/claim',post({worker_id:workerId}))).json();current=data.item;healthy=true;nextRenewAt=Date.now()+30000;resetCaptcha();if(!current){fileInfo=await(await api('/api/files/'+fileId)).json();workMessage(fileInfo.review?'Select Needs review below to inspect unresolved rows.':fileInfo.remaining?'No available NICs.':'Complete.');renderProgress();}else{workMessage('');ensureCaptcha();}}catch(error){
 if(error.kind==='run_busy'||error.kind==='key_busy'){
  if(error.kind==='key_busy')await release();
  leaveWorkView();notify(error.message,true);await loadFiles().catch(()=>{});sendPresence(true);
 }else workMessage(error.message,true);
}finally{busy=false;renderControls();}}
async function renew(){if(!current||!fileId||busy||renewing||Date.now()<nextRenewAt)return;renewing=true;const lease=current.lease_token;try{const data=await(await api('/api/files/'+fileId+'/heartbeat',post(assignment()))).json();if(current?.lease_token===lease){current.lease_until=data.lease_until;if(!healthy)workMessage('Assignment active. Complete a fresh CAPTCHA to continue.');healthy=true;nextRenewAt=Date.now()+30000;renderControls();}}catch(error){if(current?.lease_token===lease){healthy=false;nextRenewAt=Date.now()+10000;if(error.status===409||error.status===401){current=null;resetCaptcha();}workMessage(error.message,true);renderControls();}}finally{renewing=false;}}
async function fetchResult(verification){
 if(!current||busy||!healthy||!verification)return;
 const id=fileId, body={...assignment(),captcha_token:verification};
 busy=true;
 renderControls();
 try{
  const data=await(await api('/api/files/'+id+'/lookup',post(body))).json();
  current=null;
  healthy=true;
  resetCaptcha();
  workMessage(data.message,data.item.status==='invalid');
  fileInfo=await(await api('/api/files/'+id)).json();
  renderProgress();
  await loadRows();
  busy=false;
  if(fileInfo.remaining)await claim();
 }catch(error){
  resetCaptcha();
  if(error.status===504 && current){
   healthy=false;
   nextRenewAt=0;
   workMessage('Lookup timed out. Checking your assignment before you retry.',true);
  }else{
   if(error.status!==422){current=null;healthy=true;}
   workMessage(error.message,true);
  }
 }finally{
  busy=false;
  token='';
  renderControls();
 }
}
function resetCaptcha(){token='';if(widgetId!==null&&window.hcaptcha){try{window.hcaptcha.reset(widgetId);}catch{}}renderControls();}
function captchaError(){workMessage('CAPTCHA unavailable. Retry.',true);}
function ensureCaptcha(){if(!current)return;if(window.hcaptcha){renderCaptcha();return;}if(widgetLoading)return;widgetLoading=true;window.resultsCaptchaReady=renderCaptcha;const script=document.createElement('script');script.src='https://js.hcaptcha.com/1/api.js?onload=resultsCaptchaReady&render=explicit';script.async=true;script.defer=true;script.onerror=()=>{widgetLoading=false;script.remove();captchaError();};document.head.append(script);}
function renderCaptcha(){widgetLoading=false;if(widgetId!==null||!window.hcaptcha)return;try{widgetId=window.hcaptcha.render('captcha',{sitekey:config.sitekey,theme:'dark',callback:value=>{token=value;renderControls();},'expired-callback':()=>{token='';renderControls();},'error-callback':()=>{token='';captchaError();renderControls();}});}catch{captchaError();}}
async function download(url,name){try{const response=await api(url),blob=await response.blob(),link=document.createElement('a'),object=URL.createObjectURL(blob);link.href=object;link.download=response.headers.get('X-Reconstructed')?name.replace(/\.xlsm$/i,'.xlsx'):name;link.click();setTimeout(()=>URL.revokeObjectURL(object),1000);}catch(error){notify(error.message,true);}}
function setListView(value){listView=value;$('active-files').classList.toggle('active',value==='active');$('completed-files').classList.toggle('active',value==='completed');$('active-files').setAttribute('aria-pressed',String(value==='active'));$('completed-files').setAttribute('aria-pressed',String(value==='completed'));$('upload-form').hidden=!manager()||value==='completed';return loadFiles().catch(error=>notify(error.message,true));}
function autoSolveMessage(message,error=false){const el=$('auto-solve-message');el.textContent=message;el.className=error?'error':'';}
async function doAutoSolve(){
 if(!current||!fileId||busy||!healthy||autoSolving)return;
 const id=fileId;autoSolving=true;busy=true;renderControls();autoSolveMessage('Solving CAPTCHA...');
 try{
  const data=await(await api('/api/files/'+id+'/auto-solve',post(assignment()))).json();
  current=null;healthy=true;resetCaptcha();
  autoSolveMessage(data.message,data.item?.status==='invalid');workMessage(data.message,data.item?.status==='invalid');
  fileInfo=await(await api('/api/files/'+id)).json();renderProgress();await loadRows();
  autoSolving=false;busy=false;
  if(fileInfo.remaining&&fileId===id)await claim();
 }catch(error){
  if(error.kind!=='key_busy'&&(error.status===409||error.status===502)){
   current=null;healthy=true;resetCaptcha();
   if(error.status===502&&fileId===id){fileInfo=await(await api('/api/files/'+id)).json().catch(()=>fileInfo);renderProgress();await loadRows().catch(()=>{});}
  }
  autoSolveMessage(error.message,true);
 }finally{
  autoSolving=false;busy=false;renderControls();
 }
}
let stopRequested=false;
function formatEta(seconds){if(!Number.isFinite(seconds)||seconds<1)return '';const s=Math.round(seconds);if(s<60)return '~'+s+'s left';const m=Math.floor(s/60),r=s%60;return '~'+m+'m'+(r?' '+r+'s':'')+' left';}
function playAlertTone(kind='done'){
 const toggle=typeof $==='function'?$('auto-solve-sound'):null;
 if(toggle&&toggle.checked===false)return;
 try{
  const AudioCtx=typeof window!=='undefined'&&(window.AudioContext||window.webkitAudioContext);
  if(!AudioCtx)return;
  const ctx=new AudioCtx(),osc=ctx.createOscillator(),gain=ctx.createGain();
  osc.connect(gain);gain.connect(ctx.destination);
  osc.type='sine';osc.frequency.value=kind==='error'?330:660;
  gain.gain.setValueAtTime(0.08,ctx.currentTime);
  gain.gain.exponentialRampToValueAtTime(0.001,ctx.currentTime+0.35);
  osc.start();osc.stop(ctx.currentTime+0.35);
 }catch{}
}
async function doAutoSolveBatch(loop=false,batchSize=5){
 if(!fileId||busy||!healthy||autoSolving)return;
 if(!nonecapConfig.has_own_key&&!nonecapConfig.common_key_allowed&&!(nonecapConfig.pool_count||0)){
  autoSolveMessage(nonecapConfig.user_keys_allowed?'Enter your API key to use auto-solve.':'Common API key is disabled by superadmin.',true);
  return;
 }
 const id=fileId;stopRequested=false;autoSolving=true;busy=true;autoSolveAll=!!loop;autoSolveSize=batchSize;renderControls();
 let totalSaved=0,totalInvalid=0,totalErrors=0,emptyBatches=0,previous=null,keyBusy=false,batchStartMs=Date.now(),batchEta='';
 try{
  do{
   const tally=(totalSaved||totalInvalid)?' ('+totalSaved+' saved'+(totalInvalid?', '+totalInvalid+' invalid':'')+(batchEta?' · '+batchEta:'')+')':'';
   autoSolveMessage('Solving up to '+batchSize+' NICs concurrently...'+tally);
   const payload={worker_id:workerId,count:batchSize,...(current?{item_id:current.id,lease_token:current.lease_token}:{})};
   previous=current;
   current=null;resetCaptcha();
   const data=await(await api('/api/files/'+id+'/auto-solve-batch',post(payload))).json();
   previous=null;
   if(fileId!==id){autoSolveAll=false;break;}
   const batchSaved=(data.solved||0)+(data.partial||0);
   totalSaved+=batchSaved;totalInvalid+=data.invalid||0;totalErrors+=data.errors||0;
   if(data.file)fileInfo=data.file;
   else fileInfo=await(await api('/api/files/'+id)).json();
   const totalProcessed=totalSaved+totalInvalid;
   if(loop&&totalProcessed>0&&fileInfo&&fileInfo.remaining>0){
    const elapsedSec=(Date.now()-batchStartMs)/1000;
    batchEta=formatEta((elapsedSec/totalProcessed)*fileInfo.remaining);
   }else batchEta='';
   renderProgress();await loadRows();
   if(data.claimed===0){
    autoSolveAll=false;
    autoSolveMessage(fileInfo.remaining?'No available NICs to auto-solve right now.':'Completed! '+totalSaved+' saved, '+totalInvalid+' invalid.');
    break;
   }
   if(data.stop_reason==='key'){
    autoSolveAll=false;
    const prefixMsg=totalSaved||totalInvalid?totalSaved+' saved'+(totalInvalid?', '+totalInvalid+' invalid':'')+'. Stopped: ':'';
    const keyMsg=prefixMsg+(data.error||'Invalid or depleted NoneCap API key.');autoSolveMessage(keyMsg,true);notify(keyMsg,true);playAlertTone('error');
    break;
   }
   if(data.stop_reason==='rate_limit'){
    if(!autoSolveAll){
     autoSolveMessage(data.error||'NoneCap rate limit reached. Retry shortly.',true);
     break;
    }
    emptyBatches++;
    const waitSec=Math.min(Math.max(data.retry_after||Math.min(3*emptyBatches,15),2),30);
    autoSolveMessage('Rate/concurrency limit reached. Auto-retrying in '+waitSec+'s (attempt '+emptyBatches+')...',true);
    await new Promise(resolve=>setTimeout(resolve,waitSec*1000));
    if(!autoSolveAll||fileId!==id)break;
    continue;
   }
   if(batchSaved===0&&(data.invalid||0)===0){
    emptyBatches++;
    if(autoSolveAll){
     const waitSec=Math.min(2*emptyBatches,20);
     autoSolveMessage((data.error||'Temporary provider error.')+' Auto-retrying in '+waitSec+'s (attempt '+emptyBatches+')...',true);
     await new Promise(resolve=>setTimeout(resolve,waitSec*1000));
     if(!autoSolveAll||fileId!==id)break;
     continue;
    }
   }else{
    emptyBatches=0;
   }
   if(!fileInfo.remaining){
    autoSolveAll=false;
    const doneMsg='All done! '+totalSaved+' saved, '+totalInvalid+' invalid.';autoSolveMessage(doneMsg);notify(doneMsg);playAlertTone('done');
    break;
   }
   if(!loop){
    const parts=[];
    if(batchSaved)parts.push(batchSaved+' saved');
    if(data.invalid)parts.push(data.invalid+' invalid');
    if(data.errors)parts.push(data.errors+' failed');
    const summary=parts.length?'Batch done: '+parts.join(', ')+'.':'No NICs processed.';
    const onlyError=batchSaved===0&&!data.invalid&&(data.errors||0)>0;
    autoSolveMessage(onlyError&&data.error?data.error:summary,onlyError);
    break;
   }
   if(!autoSolveAll){
    autoSolveMessage('Stopped. '+totalSaved+' saved, '+totalInvalid+' invalid.');
    break;
   }
  }while(autoSolveAll&&fileId===id);
 }catch(error){
  autoSolveAll=false;
  if(error.kind==='key_busy'){
   keyBusy=true;
   if(previous)current=previous;
   autoSolveMessage(error.message,true);
  }else if(error.kind==='run_busy'){
   leaveWorkView();notify(error.message,true);await loadFiles().catch(()=>{});sendPresence(true);
  }else autoSolveMessage(error.message,true);
 }finally{
  if(stopRequested&&fileId===id)await release();
  autoSolving=false;autoSolveAll=false;busy=false;renderControls();
  if(!stopRequested&&!keyBusy&&fileId===id&&!current&&!dataOnly&&fileInfo&&fileInfo.remaining>0)await claim();
 }
}
async function startApp(){
 clearSavedApiKey();role=config.role;$('login').hidden=true;$('app').hidden=false;$('super-nav').hidden=role!=='superadmin';
 $('upload-form').hidden=!manager()||listView==='completed';
 $('page-title').textContent=manager()?'Admin':'Files';$('year').value=config.year;$('onedrive-year').value=config.year;
 document.title=role==='superadmin'?'Superadmin':manager()?'Admin':'Files';
 history.replaceState({},'',home()+location.search);await loadNonecapSettings();clearInterval(timer);
 timer=setInterval(()=>{refresh();renew();sendPresence();},2000);
 const params=new URLSearchParams(location.search),requested=params.get('file');
 if(params.has('microsoft')){notify(params.get('microsoft')==='connected'?'Microsoft connected.':'Microsoft connection failed. Check the account and server configuration.',params.get('microsoft')!=='connected');history.replaceState({},'',home());}
 if(requested&&/^[a-f0-9-]{36}$/i.test(requested))await openFile(requested,params.get('view')==='data');
 else if(role==='superadmin'&&params.get('panel')!=='files')await showOverview();
 else{superView=false;fileId=null;dataOnly=false;$('super-view').hidden=true;$('files-view').hidden=false;$('work-view').hidden=true;await refresh();}
 sendPresence(true);
}
$('login-form').addEventListener('submit',async event=>{event.preventDefault();const button=event.currentTarget.querySelector('button');button.disabled=true;try{const data=await(await api('/api/session',post({password:$('password').value}))).json();$('password').value='';$('login-error').textContent='';config.role=data.role;await startApp();}catch(error){$('login-error').textContent=error.message;}finally{button.disabled=false;}});
$('logout').addEventListener('click',async()=>{if(busy)return;await release();await api('/api/session',{method:'DELETE'});role=null;fileId=null;history.replaceState({},'','/');showLogin();});
let selectedUploads=[],previewVersion=0;
function resetUploadPreview(){
 previewVersion++;selectedUploads=[];$('file').value='';
 const lbl=$('drop-zone-label'),prev=$('upload-preview');if(lbl){const strong=document.createElement('strong');strong.textContent='Drop CSV / Excel files here';const span=document.createElement('span');span.className='muted';span.textContent=' or click to browse (.csv, .xlsx, .xlsm · 3 MB each)';lbl.replaceChildren(strong,span);}if(prev){prev.hidden=true;prev.replaceChildren();}}
function missingRows(info){
 const rows=info.missing_rows||[];
 return rows.length?' · Missing ID in '+rows.length+' excluded rows ('+rows.slice(0,12).join(', ')+(rows.length>12?'…':'')+')':'';
}
async function selectUploads(files){
 if(busy||!manager())return;
 const picked=Array.from(files);
 resetUploadPreview();
 if(!picked.length)return;
 selectedUploads=picked;
 const version=previewVersion,prev=$('upload-preview');
 $('drop-zone-label').textContent=picked.length===1?picked[0].name:picked.length+' files selected';
 prev.hidden=false;
 for(const file of picked){
  if(version!==previewVersion)return;
  const row=document.createElement('div');
  if(picked.length>1)row.append(file.name+' · ');
  const details=document.createElement('div');
  details.textContent='Checking…';row.append(details);prev.append(row);
  await previewSelectedFile(file,details);
 }
}
async function previewSelectedFile(file,prev){
 try{
  const form=new FormData();form.append('file',file);
  const info=await(await api('/api/admin/files/preview',{method:'POST',body:form})).json();
  if(!prev)return;
  const line1=document.createElement('div');
  const fStrong=document.createElement('strong');fStrong.textContent=info.format;
  line1.append('Format: ',fStrong,' · ',info.total+' row'+(info.total===1?'':'s'),' (',info.complete+' complete, ',info.partial+' partial, ',info.pending+' pending, ',info.invalid+' invalid)');
  const parts=[line1];
  if(info.missing_rows?.length)line1.append(missingRows(info));
  if(info.invalid>0&&Array.isArray(info.invalid_preview)&&info.invalid_preview.length){
   const line2=document.createElement('div');line2.className='invalid-sample';
   line2.textContent='Invalid NIC preview: '+info.invalid_preview.join(', ')+(info.invalid>info.invalid_preview.length?' ...':'');
   parts.push(line2);
  }
  prev.replaceChildren(...parts);
 }catch(error){if(prev)prev.textContent=error.message||'Could not preview file.';}
}
const dropZone=$('drop-zone'),fileInput=$('file');
if(dropZone&&fileInput){
 dropZone.addEventListener('click',()=>fileInput.click());
 dropZone.addEventListener('keydown',event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();fileInput.click();}});
 dropZone.addEventListener('dragover',event=>{event.preventDefault();dropZone.classList.add('dragover');});
 dropZone.addEventListener('dragleave',()=>dropZone.classList.remove('dragover'));
 dropZone.addEventListener('drop',event=>{
  event.preventDefault();dropZone.classList.remove('dragover');
  if(event.dataTransfer?.files?.length)selectUploads(event.dataTransfer.files);
 });
 fileInput.addEventListener('change',()=>selectUploads(fileInput.files));
}
$('upload-form').addEventListener('submit',async event=>{
 event.preventDefault();
 if(!manager()||busy)return;
 const files=selectedUploads.slice(),year=$('year').value,report=$('upload-report');
 if(!files.length){notify('Choose one or more files.',true);return;}
 busy=true;previewVersion++;
 $('upload').disabled=$('file').disabled=$('year').disabled=true;
 report.hidden=false;report.className='';
 const saved=[],outcomes=[];
 try{
  for(const [i,file] of files.entries()){
   if(!manager())break;
   $('upload').textContent='Uploading '+(i+1)+' / '+files.length;
   const form=new FormData();form.append('file',file);form.append('year',year);
   try{
    const data=await(await api('/api/admin/files',{method:'POST',body:form})).json();
    saved.push(data);
    outcomes.push(file.name+' · '+data.complete+' complete · '+data.partial+' partial · '+(data.invalid||0)+' invalid'+
     (data.duplicates?' · '+data.duplicates+' duplicates · '+data.reused+' reused':'')+missingRows(data));
   }catch(error){
    outcomes.push(file.name+' · Upload unconfirmed · '+error.message);
   }
   if(manager())report.textContent=outcomes.join('\n');
  }
  if(!manager()){report.hidden=true;report.textContent='';return;}
  const failed=files.length-saved.length;
  const summary=saved.length+' of '+files.length+' uploaded'+(failed?' · Check the file list before retrying.':'');
  report.className=failed?'error':'';
  report.textContent=[summary,...outcomes].join('\n');
  if(saved.length){
   filesSearch=filesYear='';$('files-search').value=$('files-year').value='';
   await setListView(saved.every(f=>f.remaining===0)?'completed':'active');
  }
  notify(files.length===1?outcomes[0]:summary,!!failed);
 }finally{
  resetUploadPreview();busy=false;
  $('upload').disabled=$('file').disabled=$('year').disabled=false;
  $('upload').textContent='Upload';
 }
});
$('copy-nic').addEventListener('click',async()=>{
 const text=current?.nic||'';if(!text)return;
 try{
  if(navigator.clipboard?.writeText)await navigator.clipboard.writeText(text);
  else{const ta=document.createElement('textarea');ta.value=text;document.body.append(ta);ta.select();document.execCommand('copy');ta.remove();}
  $('copy-nic').textContent='Copied!';
  setTimeout(()=>{if($('copy-nic'))$('copy-nic').textContent='Copy';},1500);
 }catch{notify('Copy failed. Highlight the NIC to copy.',true);}
});
$('retry-all-invalid').addEventListener('click',async()=>{
 if(!manager()||!fileId||busy)return;
 const id=fileId;
 if(!window.confirm('Queue eligible invalid and review rows again? A new lookup may cost credits.'))return;
 try{
  const res=await(await api('/api/admin/files/'+id+'/retry',post({}))).json();
  if(fileId!==id)return;
  if(res.file)fileInfo=res.file;
  rowsKey='';renderProgress();await loadRows();
  notify('Queued '+res.retried+' row'+(res.retried===1?'':'s')+' for retry.');
 }catch(error){notify(error.message,true);}
});
$('rows-search').addEventListener('input',()=>{
 rowsQuery=$('rows-search').value;offset=0;clearTimeout(rowsSearchTimer);
 rowsSearchTimer=setTimeout(()=>loadRows().catch(error=>notify(error.message,true)),250);
});
$('files-search').addEventListener('input',()=>{filesSearch=$('files-search').value;filesKey='';loadFiles().catch(error=>notify(error.message,true));});
$('files-year').addEventListener('change',()=>{filesYear=$('files-year').value;filesKey='';loadFiles().catch(error=>notify(error.message,true));});
$('back').addEventListener('click',async()=>{if(busy)return;await release();fileId=null;fileInfo=null;dataOnly=false;rowsRequest++;history.replaceState({},'',home());$('work-view').hidden=true;$('files-view').hidden=false;await refresh();sendPresence(true);});
$('active-files').addEventListener('click',()=>setListView('active'));$('completed-files').addEventListener('click',()=>setListView('completed'));
$('next').addEventListener('click',()=>claim());$('skip').addEventListener('click',skipItem);$('fetch-inline').addEventListener('click',()=>fetchResult(token));
function openNonecapKeyDialog(targetFileId=null,targetFileName=''){
 pendingContinueFileId=(typeof targetFileId==='string'&&targetFileId)?targetFileId:null;
 for(const id of ['nonecap-key-input','drive-connection-file']){const input=$(id);if(input)input.value='';}
 const suffix=nonecapConfig.has_own_key&&nonecapConfig.key_suffix?' (current tab key ends in …'+nonecapConfig.key_suffix+')':'';
 const commonWarn=nonecapConfig.is_common_key?' Note: this matches the common key, so concurrent files are blocked.':'';
 const prefix=pendingContinueFileId?'Set a dedicated API key for "'+(targetFileName||'this file')+'" in this tab and continue. ':'';
 $('nonecap-key-hint').textContent=prefix+(nonecapConfig.common_key_allowed?'Enter your API key for this tab, or remove it to use the common key.':'Enter your own NoneCap API key for this tab (common key is disabled).')+suffix+commonWarn;
 const submitBtn=$('nonecap-key-form')?.querySelector('button[type=submit]');
 if(submitBtn)submitBtn.textContent=pendingContinueFileId?'Save & Continue':'Save';
 $('remove-nonecap-key').hidden=!nonecapConfig.has_own_key;
 $('nonecap-key-dialog').showModal();
}
$('auto-solve-all').addEventListener('click',()=>{if(autoSolveAll){stopRequested=true;autoSolveAll=false;autoSolveMessage('Stopping after current batch finishes...');renderControls();return;}if(!window.confirm('Solve all remaining NICs (5 at a time)? This will use API credits.'))return;doAutoSolveBatch(true);});$('nonecap-key-btn').addEventListener('click',()=>openNonecapKeyDialog());$('nav-nonecap-key-btn').addEventListener('click',()=>openNonecapKeyDialog());
$('download-results').addEventListener('click',()=>download('/api/files/'+fileId+'/excel',fileInfo.name));
$('rows-view').addEventListener('change',()=>{rowView=$('rows-view').value;offset=0;loadRows().catch(error=>notify(error.message,true));});
$('previous-page').addEventListener('click',()=>{offset=Math.max(0,offset-50);loadRows().catch(error=>notify(error.message,true));});$('next-page').addEventListener('click',()=>{offset+=50;loadRows().catch(error=>notify(error.message,true));});
window.addEventListener('pagehide',()=>{if(role)navigator.sendBeacon('/api/presence',new Blob([JSON.stringify(presenceBody(true))],{type:'application/json'}));if(fileId&&!busy&&!dataOnly){navigator.sendBeacon('/api/files/'+fileId+'/stop',new Blob([JSON.stringify({worker_id:workerId})],{type:'application/json'}));}});
document.addEventListener('visibilitychange',()=>{sendPresence(true);if(!document.hidden){refresh();renew();}});
async function queueDriveSync(files){
 if(!role||driveSyncing)return;
 const now=Date.now();
 const file=(files||[]).find(f=>f.onedrive_connected&&f.onedrive_synced===false&&
  (driveRetryAt.get(f.id)||0)<=now&&(!f.onedrive_retry_at||Date.parse(f.onedrive_retry_at)<=now));
 if(!file)return;driveSyncing=true;driveRetryAt.set(file.id,Date.now()+30000);
 try{const data=await(await api('/api/files/'+file.id+'/onedrive/sync',post({}))).json();if(data.synced)driveRetryAt.set(file.id,Date.now()+5000);}
 catch{}finally{driveSyncing=false;}
}
function presenceBody(leaving=false){return {worker_id:workerId,file_id:fileId,page:superView?'superadmin':fileId?(dataOnly?'data':'work'):'files',visible:!document.hidden,leaving};}
async function sendPresence(force=false){
 if(!role||presenceBusy||(!force&&Date.now()<nextPresenceAt))return;
 presenceBusy=true;nextPresenceAt=Date.now()+15000;
 try{await api('/api/presence',post(presenceBody()));}catch(error){if(error.status!==401)nextPresenceAt=Date.now()+5000;}finally{presenceBusy=false;}
}
function dateLabel(value){return value?new Date(value).toLocaleString():'';}
function monitorRows(id,rows,values){
 $(id).replaceChildren(...rows.map(row=>{const tr=document.createElement('tr');for(const value of values(row))tr.append(cell(value??'—'));return tr;}));
 if(!rows.length){const tr=document.createElement('tr'),td=cell('None');td.colSpan=8;tr.append(td);$(id).append(tr);}
}
function renderDriveSetup(setup){
 driveSetup=setup;driveReady=setup.ready===true;
 const message=(setup.issues||[]).map(issue=>issue.message).filter(Boolean).join(' ')||'OneDrive is not ready. Check deployment setup.';
 $('connect-microsoft').disabled=false;
 $('microsoft-setup').hidden=driveReady;$('microsoft-setup').textContent=driveReady?'':message;
 $('drive-connect-status').hidden=driveReady;$('drive-connect-status').textContent=driveReady?'':message;
 $('save-drive-connect').disabled=driveConnecting||!driveReady;
}
async function loadDashboard(){
 if(role!=='superadmin')return;
 const data=await(await api('/api/superadmin/overview')).json();if(!superView)return;
 $('monitor-status').textContent='Live · '+new Date().toLocaleTimeString();
 const labels={online_sessions:'Sessions',tabs:'Active tabs',editing:'Editing',files:'Files',remaining:'Remaining',complete:'Completed',partial:'Partial',errors:'Errors'};
 $('metrics').replaceChildren(...Object.entries(labels).map(([key,label])=>{const card=document.createElement('div'),number=document.createElement('strong'),name=document.createElement('span');number.textContent=data.counts[key]||0;name.textContent=label;card.append(number,name);return card;}));
 renderDriveSetup(data.onedrive_setup||{ready:data.onedrive_configured===true,issues:[]});queueDriveSync(data.files);
 const key=JSON.stringify(data.connections);if(key!==connectionsKey){connectionsKey=key;const selected=$('microsoft-account').value;
  $('connections').replaceChildren(...data.connections.map(connection=>{const card=document.createElement('div'),text=document.createElement('div'),title=document.createElement('strong'),detail=document.createElement('span');card.className='connection-card';title.textContent=connection.display_name||connection.email;detail.textContent=(connection.email||'OneDrive')+' · '+connection.files+' files'+(connection.provider!=='rclone'?' · Reconnect required':'');text.append(title,detail);card.append(text,action('Disconnect',()=>disconnectMicrosoft(connection)));return card;}));
  const writable=data.connections.filter(c=>c.provider==='rclone');
  $('microsoft-account').replaceChildren(...writable.map(connection=>{const option=document.createElement('option');option.value=connection.id;option.textContent=connection.email||connection.display_name;return option;}));
  if(data.connections.some(c=>c.id===selected))$('microsoft-account').value=selected;
 }
 $('onedrive-form').hidden=!data.connections.some(c=>c.provider==='rclone');
 monitorRows('monitor-files',data.files,file=>[file.name,file.done+' / '+file.total,file.sessions,file.tabs,file.editing,
  (!file.excel_synced?'Excel pending':'Excel saved')+(file.onedrive?' · '+(file.onedrive.sync_error||(!file.onedrive.connection_id?'Disconnected':file.onedrive.synced_revision<file.revision?'OneDrive pending':'OneDrive saved')):'')]);
 monitorRows('monitor-tabs',data.tabs,tab=>[tab.session,tab.file_name||'—',tab.page,tab.nic||'—',tab.nic?'Editing':tab.visible?'Viewing':'Background',dateLabel(tab.last_seen)]);
 monitorRows('monitor-sessions',data.sessions,session=>[session.session,session.role,session.signed_out?'Signed out':session.online?'Online':'Offline',session.tabs,dateLabel(session.created_at),dateLabel(session.last_seen),session.agent]);
}
async function showOverview(){
 if(role!=='superadmin'||busy)return;await release();fileId=null;fileInfo=null;superView=true;rowsRequest++;filesRequest++;
 $('files-view').hidden=true;$('work-view').hidden=true;$('super-view').hidden=false;history.replaceState({},'','/superadmin');
 await loadDashboard();sendPresence(true);
}
async function showFiles(){
 if(role!=='superadmin'||busy)return;await release();fileId=null;fileInfo=null;superView=false;
 $('super-view').hidden=true;$('work-view').hidden=true;$('files-view').hidden=false;history.replaceState({},'','/superadmin?panel=files');
 await refresh();sendPresence(true);
}
async function disconnectMicrosoft(connection){
 if(!window.confirm('Disconnect '+(connection.email||connection.display_name)+'? Linked workbooks will stop syncing. Saved results stay.'))return;
 try{await api('/api/superadmin/onedrive/connections/'+connection.id,{...post({confirmed:true}),method:'DELETE'});await loadDashboard();notify('Disconnected.');}catch(error){notify(error.message,true);}
}
$('data-tab').addEventListener('click',async()=>{
 if(role!=='superadmin'||busy)return;
 await release();location.assign('/superadmin/data');
});
$('overview-tab').addEventListener('click',()=>showOverview().catch(error=>notify(error.message,true)));
$('files-tab').addEventListener('click',()=>showFiles().catch(error=>notify(error.message,true)));
$('nonecap-enabled').addEventListener('change',()=>saveAccessSettings());
$('nonecap-common-key').addEventListener('change',()=>saveAccessSettings());
$('nonecap-user-keys').addEventListener('change',()=>saveAccessSettings());
$('connect-microsoft').addEventListener('click',()=>{renderDriveSetup(driveSetup);$('drive-connect-dialog').showModal();});
$('close-drive-connect').addEventListener('click',()=>{$('drive-connection-file').value='';$('drive-connect-dialog').close();});
$('drive-connect-form').addEventListener('submit',async event=>{
 event.preventDefault();
 if(driveConnecting)return;
 if(!driveReady){notify((driveSetup.issues||[]).map(issue=>issue.message).join(' ')||'Finish OneDrive deployment setup first.',true);return;}
 const file=$('drive-connection-file').files[0];if(!file)return;
 driveConnecting=true;renderDriveSetup(driveSetup);
 try{const form=new FormData();form.append('file',file);form.append('name',$('drive-label').value);await api('/api/superadmin/onedrive/connect',{method:'POST',body:form});$('drive-connection-file').value='';$('drive-connect-dialog').close();await loadDashboard();notify('OneDrive connected.');}
 catch(error){notify(error.message,true);}
 finally{driveConnecting=false;renderDriveSetup(driveSetup);}
});
$('onedrive-form').addEventListener('submit',async event=>{event.preventDefault();const button=$('link-workbook');button.disabled=true;try{await api('/api/superadmin/onedrive/files',post({connection_id:$('microsoft-account').value,url:$('onedrive-link').value,year:$('onedrive-year').value}));$('onedrive-link').value='';await loadDashboard();notify('Workbook added.');}catch(error){notify(error.message,true);}finally{button.disabled=false;}});
$('close-nonecap-key').addEventListener('click',()=>{pendingContinueFileId=null;$('nonecap-key-dialog').close();});
$('nonecap-key-form').addEventListener('submit',async event=>{event.preventDefault();const key=$('nonecap-key-input').value.trim();if(!key){notify('Enter an API key.',true);return;}try{const res=await(await api('/api/nonecap/key',{...post({api_key:key,worker_id:workerId}),method:'PUT'})).json();$('nonecap-key-input').value='';$('nonecap-key-dialog').close();nonecapConfig.has_own_key=true;nonecapConfig.is_common_key=!!res.is_common_key;nonecapConfig.key_suffix=res.key_suffix||'';const nextFile=pendingContinueFileId;pendingContinueFileId=null;notify(res.is_common_key?'Saved, but this matches the common key (concurrent files need a different personal key).':'API key saved for this tab'+(res.key_suffix?' (…'+res.key_suffix+')':'')+'.',!!res.is_common_key);renderNonecap();if(nextFile)await openFile(nextFile);}catch(error){$('nonecap-key-hint').textContent=error.message;}});
$('remove-nonecap-key').addEventListener('click',async()=>{try{await api('/api/nonecap/key?worker_id='+encodeURIComponent(workerId),{method:'DELETE'});clearSavedApiKey();$('nonecap-key-input').value='';$('nonecap-key-dialog').close();nonecapConfig.has_own_key=false;nonecapConfig.is_common_key=false;nonecapConfig.key_suffix='';notify(nonecapConfig.common_key_allowed?'Using common API key.':'API key removed for this tab.');renderNonecap();}catch(error){$('nonecap-key-hint').textContent=error.message;}});
let multiFileRunning=false,multiFileStop=false;
async function loadPoolKeys(){
 const list=$('pool-keys-list');
 if(!list||role!=='superadmin')return;
 try{
  const data=await(await api('/api/superadmin/nonecap/keys')).json();
  const keys=Array.isArray(data.keys)?data.keys:[];
  if(!keys.length){list.textContent='No pooled API keys added yet.';return;}
  list.replaceChildren(...keys.map(k=>{
   const row=document.createElement('div');row.className='connection-row';
   const info=document.createElement('span');
   const name=k.label||'Key';
   const suffix=k.key_suffix?' (…'+k.key_suffix+')':'';
   const err=k.last_error?' · Last error: '+k.last_error:'';
   const cool=k.cooldown_until&&new Date(k.cooldown_until)>new Date()?' · Cooling down':'';
   info.textContent=name+suffix+' · '+(k.enabled?'Enabled':'Disabled')+' · '+k.usage_count+' used'+cool+err;
   const actions=document.createElement('span');actions.className='actions';
   const toggle=action(k.enabled?'Disable':'Enable',async()=>{
    try{await api('/api/superadmin/nonecap/keys/'+k.id,{...post({enabled:!k.enabled}),method:'PATCH'});await loadPoolKeys();await loadNonecapSettings();}
    catch(e){notify(e.message,true);}
   });
   const del=action('Remove',async()=>{
    if(!window.confirm('Remove '+name+suffix+' from pool?'))return;
    try{await api('/api/superadmin/nonecap/keys/'+k.id,{method:'DELETE'});await loadPoolKeys();await loadNonecapSettings();}
    catch(e){notify(e.message,true);}
   });
   del.className='plain danger';
   actions.append(toggle,del);row.append(info,actions);return row;
  }));
 }catch{}
}
async function solveAllFiles(){
 if(multiFileRunning){
  multiFileStop=true;
  const st=$('solve-all-files-status');if(st){st.hidden=false;st.textContent='Stopping after current batch...';}
  return;
 }
 const btn=$('solve-all-files-btn'),st=$('solve-all-files-status'),sel=$('solve-all-concurrency');
 const batchSize=Math.max(1,Math.min(150,parseInt(sel?.value||'5',10)||5));
 let targets=[];
 try{
  const data=await(await api('/api/files')).json();
  targets=(data.files||[]).filter(f=>f.remaining>0);
 }catch(e){notify(e.message,true);return;}
 if(!targets.length){notify('No in-progress files.');return;}
 if(!window.confirm('Solve all '+targets.length+' in-progress files ('+batchSize+' workers per batch)?'))return;
 multiFileRunning=true;multiFileStop=false;
 if(btn){btn.textContent='Stop all files';btn.className='plain danger';}
 if(st)st.hidden=false;
 let totalSaved=0,totalInvalid=0;
 try{
  for(let i=0;i<targets.length;i++){
   if(multiFileStop)break;
   const file=targets[i];
   let retries=0;
   while(!multiFileStop){
    if(st)st.textContent='File '+(i+1)+'/'+targets.length+': '+file.name+' ('+batchSize+' workers) · '+totalSaved+' saved, '+totalInvalid+' invalid'+(retries?' · retry '+retries:'');
    let res;
    try{
     res=await(await api('/api/files/'+file.id+'/auto-solve-batch',post({worker_id:workerId,count:batchSize}))).json();
    }catch(e){
     if(e.kind==='key_busy'){retries++;await new Promise(r=>setTimeout(r,3000));continue;}
     retries++;
     if(st)st.textContent='File '+(i+1)+'/'+targets.length+': '+e.message+' · retrying...';
     await new Promise(r=>setTimeout(r,Math.min(2000*retries,15000)));
     continue;
    }
    totalSaved+=(res.solved||0)+(res.partial||0);
    totalInvalid+=res.invalid||0;
    if(res.stop_reason==='key'){
     notify(res.error||'All API keys failed or ran out of credits.',true);
     multiFileStop=true;break;
    }
    if(!res.file||res.file.remaining===0||res.claimed===0)break;
    if(res.stop_reason==='rate_limit'||((res.solved||0)+(res.partial||0)+(res.invalid||0))===0){
     retries++;
     const waitSec=Math.min(Math.max(res.retry_after||Math.min(3*retries,15),2),30);
     await new Promise(r=>setTimeout(r,waitSec*1000));
    }else{retries=0;}
   }
  }
  const doneText=multiFileStop?'Stopped. '+totalSaved+' saved, '+totalInvalid+' invalid.':'All files finished! '+totalSaved+' saved, '+totalInvalid+' invalid.';
  if(st)st.textContent=doneText;
  notify(doneText);playAlertTone('done');
  filesKey='';await loadFiles();
 }finally{
  multiFileRunning=false;multiFileStop=false;
  if(btn){btn.textContent='Solve all files';btn.className='outline';}
 }
}
function toggleSolveAll(size){
 if(autoSolveAll&&autoSolveSize===size){stopRequested=true;autoSolveAll=false;autoSolveMessage('Stopping after current batch finishes...');renderControls();return;}
 if(!window.confirm('Solve all remaining NICs ('+size+' at a time)? This will use API credits.'))return;
 doAutoSolveBatch(true,size);
}
if($('auto-solve-50'))$('auto-solve-50').addEventListener('click',()=>toggleSolveAll(50));
if($('auto-solve-150'))$('auto-solve-150').addEventListener('click',()=>toggleSolveAll(150));
if($('solve-all-files-btn'))$('solve-all-files-btn').addEventListener('click',()=>solveAllFiles());
if($('pool-key-form'))$('pool-key-form').addEventListener('submit',async event=>{
 event.preventDefault();
 const key=$('pool-key-input').value.trim(),label=$('pool-key-label').value.trim();
 if(!key){notify('Enter an API key.',true);return;}
 try{
  await api('/api/superadmin/nonecap/keys',post({api_key:key,label}));
  $('pool-key-input').value='';$('pool-key-label').value='';
  await loadPoolKeys();await loadNonecapSettings();notify('API key added to pool.');
 }catch(e){notify(e.message,true);}
});
(async()=>{clearSavedApiKey();try{config=await(await fetch('/api/config')).json();if(config.role)await startApp();else{showLogin();if(!config.auth_configured)$('login-error').textContent='Set APP_PASSWORD and ADMIN_PASSWORD.';}}catch(error){showLogin();$('login-error').textContent=error.message||'Unavailable.';}})();
