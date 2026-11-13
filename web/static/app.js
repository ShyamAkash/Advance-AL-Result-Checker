'use strict';
const $=id=>document.getElementById(id);
const workerId=crypto.randomUUID();
let config,role=null,fileId=null,fileInfo=null,current=null,token='',widgetId=null,widgetLoading=false;
let busy=false,healthy=true,mode='inline',offset=0,polling=false,renewing=false,nextRenewAt=0,timer=null,noticeTimer;
let listView='active',rowView='saved',dataOnly=false,rowsRequest=0,filesRequest=0,settingsVersion=0,settingsSaving=false;
let filesKey='',rowsKey='';
const bridgeCalls=new Map();
function notify(message,error=false){clearTimeout(noticeTimer);$('notice').textContent=message;$('notice').className=error?'error':'';$('notice').hidden=false;noticeTimer=setTimeout(()=>$('notice').hidden=true,4500);}
function workMessage(message,error=false){$('work-message').textContent=message;$('work-message').className=error?'error':'';}
async function api(path,options={}){let response;try{response=await fetch(path,{credentials:'same-origin',...options});}catch{const error=new Error('Connection lost.');error.status=0;throw error;}if(!response.ok){let data=await response.json().catch(()=>({}));const error=new Error(typeof data.detail==='string'?data.detail:'Request failed.');error.status=response.status;if(response.status===401){role=null;showLogin();}throw error;}return response;}
const post=body=>({method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
function assignment(){return current?{worker_id:workerId,item_id:current.id,lease_token:current.lease_token}:null;}
function showLogin(){clearInterval(timer);current=null;token='';$('app').hidden=true;$('login').hidden=false;resetCaptcha();}
function officialEnabled(){return config?.official_page_enabled===true;}
function applySettings(settings){
 config.official_page_enabled=settings.official_page_enabled===true;
 const enabled=officialEnabled();$('official-page-enabled').checked=enabled;$('mode-helper').hidden=!enabled;$('modes').hidden=!enabled;
 if(!enabled){if(mode==='helper')switchMode('inline');$('helper-panel').hidden=true;if($('helper-dialog').open)$('helper-dialog').close();}
 renderControls();
}
async function loadSettings(){const version=settingsVersion;const settings=await(await api('/api/settings')).json();if(version===settingsVersion&&!settingsSaving)applySettings(settings);}
async function saveSettings(){
 if(role!=='admin'||settingsSaving)return;
 settingsSaving=true;settingsVersion++;$('official-page-enabled').disabled=true;
 try{const options={...post({official_page_enabled:$('official-page-enabled').checked}),method:'PUT'};applySettings(await(await api('/api/admin/settings',options)).json());}
 catch(error){$('official-page-enabled').checked=officialEnabled();notify(error.message,true);}
 finally{settingsVersion++;settingsSaving=false;$('official-page-enabled').disabled=false;}
}
function renderControls(){const available=!!current&&healthy&&!busy&&!dataOnly;$('fetch-inline').disabled=!available||!token;$('fetch-helper').disabled=!available||!officialEnabled();$('prepare').disabled=!available||!officialEnabled();$('skip').disabled=!available;$('next').disabled=busy||!!current||!fileInfo||fileInfo.remaining===0||dataOnly;$('back').disabled=busy;$('logout').disabled=busy;$('nic').textContent=current?.nic||'—';$('item-status').textContent=current?.status==='partial'?'Partial':'';$('previous-result').textContent=current?[current.values?.['Student Name'],current.values?.['ICT Grade']].filter(Boolean).join(' · '):'';}
function renderProgress(){
 if(!fileInfo)return;
 $('file-name').textContent=fileInfo.name;$('progress').textContent=fileInfo.done+' / '+fileInfo.total;
 $('progress-bar').style.width=(fileInfo.total?100*fileInfo.done/fileInfo.total:0)+'%';
 $('data-progress').textContent='Completed '+(fileInfo.complete||0)+' · Partial '+(fileInfo.partial||0)+' · Invalid '+(fileInfo.invalid||0)+' · Remaining '+fileInfo.remaining;
 $('check-panel').hidden=dataOnly||fileInfo.remaining===0;$('data-title').textContent=dataOnly?'Results':'Current data';
 $('rows-view').value=rowView;renderControls();
}
function cell(value){const td=document.createElement('td');td.textContent=value;return td;}
function action(label,handler,primary=false){const button=document.createElement('button');button.className=primary?'':'plain';button.textContent=label;button.addEventListener('click',handler);return button;}
function statusLabel(value){return {complete:'Complete',partial:'Partial',incomplete:'Incomplete',pending:'Pending',error:'Error',invalid:'Invalid NIC'}[value]||value;}
async function loadFiles(){
 const requested=listView,request=++filesRequest;
 const data=await(await api('/api/files'+(requested==='completed'?'?completed=true':''))).json();
 if(listView!==requested||request!==filesRequest||fileId)return;
 const files=data.files.filter(file=>requested==='completed'?file.remaining===0:file.remaining>0);
 const key=JSON.stringify([role,requested,files]);if(key===filesKey)return;filesKey=key;
 $('files-body').replaceChildren(...files.map(file=>{
  const row=document.createElement('tr'),name=cell(file.name);name.title=file.name;row.append(name,cell(file.done+' / '+file.total));
  const status=cell(''),label=document.createElement('span');label.className='status '+file.status;label.textContent=statusLabel(file.status);status.append(label);
  if(role==='admin'&&!file.excel_synced){const pending=document.createElement('span');pending.className='sync-pending';pending.textContent='Excel pending';status.append(pending);}row.append(status);
  const actions=cell('');actions.className='file-actions';
  if(file.remaining)actions.append(action('Continue',()=>openFile(file.id),true));
  actions.append(action('Data',()=>openFile(file.id,true)),action('Download Excel ↓',()=>download('/api/files/'+file.id+'/excel',file.name)));
  if(role==='admin'&&!file.excel_synced)actions.append(action('Sync',async()=>{try{await api('/api/admin/files/'+file.id+'/sync',post({}));await loadFiles();}catch(error){notify(error.message,true);}}));
  if(role==='admin'){const remove=action('Delete',()=>deleteFile(file));remove.className='plain danger';actions.append(remove);}
  row.append(actions);return row;
 }));$('empty').hidden=!!files.length;
}
async function deleteFile(file){
 if(role!=='admin'||busy)return;
 if(!window.confirm('Delete "'+file.name+'" and all saved results?\nThis cannot be undone.'))return;
 busy=true;filesRequest++;renderControls();
 try{await api('/api/admin/files/'+file.id,{...post({confirmed:true}),method:'DELETE'});filesKey='';await loadFiles();notify('Deleted.');}
 catch(error){if(error.status===404){filesKey='';await loadFiles().catch(e=>notify(e.message,true));notify('File already deleted.');}else notify(error.message,true);}
 finally{busy=false;renderControls();}
}
async function loadRows(){
 if(!fileId)return;
 const requested=fileId,position=offset,view=rowView,request=++rowsRequest;
 const data=await(await api('/api/files/'+requested+'/rows?offset='+position+'&view='+view)).json();
 if(fileId!==requested||offset!==position||rowView!==view||request!==rowsRequest)return;
 const key=JSON.stringify([requested,position,view,data]);if(key===rowsKey)return;rowsKey=key;
 $('rows-body').replaceChildren(...data.rows.map(item=>{const row=document.createElement('tr');for(const key of config.columns)row.append(cell(item.values[key]||'—'));const status=cell(statusLabel(item.status));status.className='status '+item.status;status.title=item.note||'';row.append(status);return row;}));
 $('rows-empty').hidden=!!data.rows.length;$('previous-page').disabled=offset===0;$('next-page').disabled=!data.has_more;
 $('rows-page').textContent=data.rows.length?(offset+1)+'–'+(offset+data.rows.length):'0';
}
function leaveDeletedFile(){current=null;fileId=null;fileInfo=null;dataOnly=false;rowsRequest++;filesRequest++;filesKey='';rowsKey='';healthy=true;resetCaptcha();history.replaceState({},'',role==='admin'?'/admin':'/');$('work-view').hidden=true;$('files-view').hidden=false;}
async function refresh(){if(polling||!role||document.hidden)return;polling=true;const requested=fileId;try{await loadSettings();if(requested){const update=await(await api('/api/files/'+requested)).json();if(fileId!==requested)return;fileInfo=update;renderProgress();await loadRows();}else await loadFiles();}catch(error){if(error.status===404&&requested&&fileId===requested&&!busy){leaveDeletedFile();await loadFiles().catch(e=>notify(e.message,true));notify('File deleted.');}else notify(error.message,true);}finally{polling=false;}}
async function release(){const body=assignment(),previous=fileId;current=null;healthy=true;resetCaptcha();if(body&&previous){try{await api('/api/files/'+previous+'/release',post(body));}catch{}}renderControls();}
async function openFile(id,readOnly=false){
 if(busy)return;busy=true;renderControls();await release();fileId=id;fileInfo=null;offset=0;dataOnly=readOnly;rowView=readOnly?'complete':'saved';rowsRequest++;filesRequest++;rowsKey='';
 history.replaceState({},'',(role==='admin'?'/admin':'/')+'?file='+encodeURIComponent(id)+(readOnly?'&view=data':''));
 $('files-view').hidden=true;$('work-view').hidden=false;$('rows-body').replaceChildren();$('rows-empty').hidden=true;$('check-panel').hidden=readOnly;workMessage('');
 try{fileInfo=await(await api('/api/files/'+id)).json();dataOnly=readOnly||fileInfo.remaining===0;if(dataOnly)rowView='complete';renderProgress();await loadRows();busy=false;if(!dataOnly)await claim();}
 catch(error){notify(error.message,true);}finally{busy=false;renderControls();}
}
async function claim(){if(busy||!fileId||current||dataOnly)return;busy=true;renderControls();try{const data=await(await api('/api/files/'+fileId+'/claim',post({worker_id:workerId}))).json();current=data.item;healthy=true;nextRenewAt=Date.now()+30000;resetCaptcha();if(!current){fileInfo=await(await api('/api/files/'+fileId)).json();workMessage(fileInfo.remaining?'No available NICs.':'Complete.');renderProgress();}else if(mode==='inline')ensureCaptcha();}catch(error){workMessage(error.message,true);}finally{busy=false;renderControls();}}
async function renew(){if(!current||!fileId||busy||renewing||Date.now()<nextRenewAt)return;renewing=true;const lease=current.lease_token;try{const data=await(await api('/api/files/'+fileId+'/heartbeat',post(assignment()))).json();if(current?.lease_token===lease){current.lease_until=data.lease_until;healthy=true;nextRenewAt=Date.now()+30000;renderControls();}}catch(error){if(current?.lease_token===lease){healthy=false;nextRenewAt=Date.now()+10000;if(error.status===409||error.status===401){current=null;resetCaptcha();}workMessage(error.message,true);renderControls();}}finally{renewing=false;}}
async function fetchResult(verification){if(!current||busy||!healthy||!verification)return;const id=fileId,body={...assignment(),captcha_token:verification};busy=true;renderControls();try{const data=await(await api('/api/files/'+id+'/lookup',post(body))).json();current=null;healthy=true;resetCaptcha();workMessage(data.message,data.item.status==='invalid');fileInfo=await(await api('/api/files/'+id)).json();renderProgress();await loadRows();busy=false;if(fileInfo.remaining)await claim();}catch(error){resetCaptcha();if(error.status!==422){current=null;healthy=true;}workMessage(error.message,true);}finally{busy=false;token='';renderControls();}}
function resetCaptcha(){token='';if(widgetId!==null&&window.hcaptcha){try{window.hcaptcha.reset(widgetId);}catch{}}renderControls();}
function captchaError(){workMessage(officialEnabled()?'CAPTCHA unavailable. Use Official page.':'CAPTCHA unavailable. Retry.',true);}
function ensureCaptcha(){if(!current||mode!=='inline')return;if(window.hcaptcha){renderCaptcha();return;}if(widgetLoading)return;widgetLoading=true;window.resultsCaptchaReady=renderCaptcha;const script=document.createElement('script');script.src='https://js.hcaptcha.com/1/api.js?onload=resultsCaptchaReady&render=explicit';script.async=true;script.defer=true;script.onerror=()=>{widgetLoading=false;script.remove();captchaError();};document.head.append(script);}
function renderCaptcha(){widgetLoading=false;if(widgetId!==null||!window.hcaptcha)return;try{widgetId=window.hcaptcha.render('captcha',{sitekey:config.sitekey,theme:'dark',callback:value=>{token=value;renderControls();},'expired-callback':()=>{token='';renderControls();},'error-callback':()=>{token='';captchaError();renderControls();}});}catch{captchaError();}}
function switchMode(value){if(value==='helper'&&!officialEnabled())return;mode=value;$('mode-inline').classList.toggle('active',value==='inline');$('mode-helper').classList.toggle('active',value==='helper');$('inline-panel').hidden=value!=='inline';$('helper-panel').hidden=value!=='helper';resetCaptcha();ensureCaptcha();}
function bridge(action,payload={}){if(!officialEnabled())return Promise.reject(new Error('Official page disabled.'));return new Promise((resolve,reject)=>{const id=crypto.randomUUID(),timeout=setTimeout(()=>{bridgeCalls.delete(id);reject(new Error('Install and pair the Chrome helper.'));},action==='prepare'?25000:4000);bridgeCalls.set(id,{resolve,reject,timeout});window.postMessage({source:'ict-results-dashboard',id,action,payload},location.origin);});}
window.addEventListener('message',event=>{if(event.source!==window||event.origin!==location.origin||event.data?.source!=='ict-results-helper')return;const pending=bridgeCalls.get(event.data.id);if(!pending)return;clearTimeout(pending.timeout);bridgeCalls.delete(event.data.id);event.data.error?pending.reject(new Error(event.data.error)):pending.resolve(event.data.result);});
async function download(url,name){try{const response=await api(url),blob=await response.blob(),link=document.createElement('a'),object=URL.createObjectURL(blob);link.href=object;link.download=name;link.click();setTimeout(()=>URL.revokeObjectURL(object),1000);}catch(error){notify(error.message,true);}}
function setListView(value){listView=value;$('active-files').classList.toggle('active',value==='active');$('completed-files').classList.toggle('active',value==='completed');$('active-files').setAttribute('aria-pressed',String(value==='active'));$('completed-files').setAttribute('aria-pressed',String(value==='completed'));$('upload-form').hidden=role!=='admin'||value==='completed';loadFiles().catch(error=>notify(error.message,true));}
async function startApp(){role=config.role;$('login').hidden=true;$('app').hidden=false;$('upload-form').hidden=role!=='admin'||listView==='completed';$('admin-settings').hidden=role!=='admin';$('page-title').textContent=role==='admin'?'Admin':'Files';$('year').value=config.year;document.title=role==='admin'?'Admin':'Files';history.replaceState({},'',(role==='admin'?'/admin':'/')+location.search);await loadSettings();clearInterval(timer);timer=setInterval(()=>{refresh();renew();},2000);const params=new URLSearchParams(location.search),requested=params.get('file');if(requested&&/^[a-f0-9-]{36}$/i.test(requested))await openFile(requested,params.get('view')==='data');else{fileId=null;dataOnly=false;$('files-view').hidden=false;$('work-view').hidden=true;await refresh();}}
$('login-form').addEventListener('submit',async event=>{event.preventDefault();const button=event.currentTarget.querySelector('button');button.disabled=true;try{const data=await(await api('/api/session',post({password:$('password').value}))).json();$('password').value='';$('login-error').textContent='';config.role=data.role;await startApp();}catch(error){$('login-error').textContent=error.message;}finally{button.disabled=false;}});
$('logout').addEventListener('click',async()=>{if(busy)return;await release();await api('/api/session',{method:'DELETE'});role=null;fileId=null;history.replaceState({},'','/');showLogin();});
$('upload-form').addEventListener('submit',async event=>{event.preventDefault();if(role!=='admin'||busy)return;const file=$('file').files[0];if(!file)return;busy=true;$('upload').disabled=true;try{const form=new FormData();form.append('file',file);form.append('year',$('year').value);await api('/api/admin/files',{method:'POST',body:form});$('file').value='';notify('Uploaded.');await loadFiles();}catch(error){notify(error.message,true);}finally{busy=false;$('upload').disabled=false;}});
$('back').addEventListener('click',async()=>{if(busy)return;await release();fileId=null;fileInfo=null;dataOnly=false;rowsRequest++;history.replaceState({},'',role==='admin'?'/admin':'/');$('work-view').hidden=true;$('files-view').hidden=false;await refresh();});
$('active-files').addEventListener('click',()=>setListView('active'));$('completed-files').addEventListener('click',()=>setListView('completed'));
$('official-page-enabled').addEventListener('change',()=>saveSettings());
$('next').addEventListener('click',()=>claim());$('skip').addEventListener('click',async()=>{if(busy)return;await release();await claim();});$('fetch-inline').addEventListener('click',()=>fetchResult(token));$('mode-inline').addEventListener('click',()=>switchMode('inline'));$('mode-helper').addEventListener('click',()=>switchMode('helper'));
$('prepare').addEventListener('click',async()=>{if(!current||busy||!officialEnabled())return;busy=true;renderControls();try{await bridge('prepare',{nic:current.nic,year:fileInfo.exam_year});if(officialEnabled())workMessage('Complete CAPTCHA, then return and fetch.');}catch(error){workMessage(error.message,true);if(officialEnabled())$('helper-dialog').showModal();}finally{busy=false;renderControls();}});
$('fetch-helper').addEventListener('click',async()=>{if(!current||busy||!officialEnabled())return;const nic=current.nic;busy=true;renderControls();try{const data=await bridge('read',{nic});if(!officialEnabled())return;if(data.nic!==nic)throw new Error('Different NIC. Open the official page again.');busy=false;await fetchResult(data.token);}catch(error){workMessage(error.message,true);}finally{busy=false;renderControls();}});
$('helper-guide').addEventListener('click',()=>{if(officialEnabled())$('helper-dialog').showModal();});$('close-helper').addEventListener('click',()=>$('helper-dialog').close());$('origin').value=location.origin;
$('download-results').addEventListener('click',()=>download('/api/files/'+fileId+'/excel',fileInfo.name));
$('rows-view').addEventListener('change',()=>{rowView=$('rows-view').value;offset=0;loadRows().catch(error=>notify(error.message,true));});
$('previous-page').addEventListener('click',()=>{offset=Math.max(0,offset-50);loadRows().catch(error=>notify(error.message,true));});$('next-page').addEventListener('click',()=>{offset+=50;loadRows().catch(error=>notify(error.message,true));});
window.addEventListener('pagehide',()=>{if(current&&fileId&&!busy){navigator.sendBeacon('/api/files/'+fileId+'/release',new Blob([JSON.stringify(assignment())],{type:'application/json'}));}});
document.addEventListener('visibilitychange',()=>{if(!document.hidden){refresh();renew();}});
(async()=>{try{config=await(await fetch('/api/config')).json();if(config.role)await startApp();else{showLogin();if(!config.auth_configured)$('login-error').textContent='Set APP_PASSWORD and ADMIN_PASSWORD.';}}catch(error){showLogin();$('login-error').textContent=error.message||'Unavailable.';}})();
