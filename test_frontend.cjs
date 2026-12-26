const fs=require('node:fs');
const vm=require('node:vm');
const assert=require('node:assert/strict');
const {test}=require('node:test');
const source=fs.readFileSync(__dirname+'/web/static/app.js','utf8');
function extract(start,end){return source.slice(source.indexOf(start),source.indexOf(end));}
function context(){
 const elements=new Map();const c=vm.createContext({Date,JSON,encodeURIComponent,setTimeout,clearTimeout});
 c.$=id=>{if(!elements.has(id))elements.set(id,{disabled:false,textContent:'',style:{},hidden:false,children:[],classList:{toggle(){}},replaceChildren(...items){this.children=items;},append(...items){this.children.push(...items);},addEventListener(){},setAttribute(){},close(){this.open=false;}});return elements.get(id);};
 c.filesSearch='';c.filesYear='';c.resetUploadPreview=()=>{};c.previewVersion=0;c.queueDriveSync=()=>{};c.superView=false;c.manager=()=>c.role==='admin'||c.role==='superadmin';c.home=()=>c.role==='superadmin'?'/superadmin':c.role==='admin'?'/admin':'/';c.sendPresence=()=>{};c.filesKey='';c.rowsKey='';c.config={columns:['NIC','Student Name','District Rank','Island Rank','Z-Score','Subject Stream','ICT Grade']};c.dataOnly=false;c.offset=0;c.rowView='saved';c.rowsRequest=0;c.filesRequest=0;c.listView='active';c.current={id:'item',nic:'200012345678',lease_token:'lease',status:'pending',values:{}};c.workerId='worker';c.fileId='file';c.fileInfo={remaining:1,done:0,total:1};c.busy=false;c.healthy=true;c.token='human-token';c.polling=false;c.renewing=false;c.nextRenewAt=0;c.role='user';c.document={hidden:false,createElement:()=>({children:[],append(...items){this.children.push(...items);},addEventListener(type,fn){this[type]=fn;}})};c.renderControls=()=>{};c.renderProgress=()=>{};c.loadRows=async()=>{};c.resetCaptcha=()=>{c.token='';};c.ensureCaptcha=()=>{};c.workMessage=message=>{c.message=message;};c.notify=()=>{};c.claim=async()=>{};c.post=body=>({body:JSON.stringify(body)});
 vm.runInContext(extract('function assignment()','function showLogin()'),c);return c;
}
test('fetch controls reject stale or disconnected assignments',()=>{
 const c=context();vm.runInContext(extract('function renderControls()','function renderProgress()'),c);c.healthy=false;c.renderControls();assert.equal(c.$('fetch-inline').disabled,true);c.healthy=true;c.renderControls();assert.equal(c.$('fetch-inline').disabled,false);c.current=null;c.renderControls();assert.equal(c.$('fetch-inline').disabled,true);
});
test('lookup sends item ID and fencing token, never a caller-selected NIC',async()=>{
 const c=context();let sent;c.api=async(path,opts)=>{if(path.endsWith('/lookup')){sent=JSON.parse(opts.body);return {json:async()=>({item:{status:'complete'},message:'Saved.'})};}return {json:async()=>({remaining:0,total:1,done:1})};};
 vm.runInContext(extract('async function fetchResult(','function resetCaptcha()'),c);await c.fetchResult('human-token');assert.equal(sent.item_id,'item');assert.equal(sent.lease_token,'lease');assert.equal(sent.worker_id,'worker');assert.equal(sent.nic,undefined);assert.equal(c.current,null);
});
test('invalid NIC is shown specifically and assignment is cleared',async()=>{
 const c=context();c.api=async path=>({json:async()=>path.endsWith('/lookup')?{item:{status:'invalid'},message:'Invalid NIC.'}:{remaining:0,total:1,done:1}});
 vm.runInContext(extract('async function fetchResult(','function resetCaptcha()'),c);await c.fetchResult('human-token');assert.equal(c.message,'Invalid NIC.');assert.equal(c.current,null);
});
test('CAPTCHA failure retains the same assigned NIC for fresh verification',async()=>{
 const c=context();c.api=async()=>{throw Object.assign(new Error('Complete a fresh CAPTCHA.'),{status:422});};
 vm.runInContext(extract('async function fetchResult(','function resetCaptcha()'),c);await c.fetchResult('human-token');assert.equal(c.current.id,'item');assert.equal(c.token,'');assert.equal(c.busy,false);
});
test('manual timeout rechecks the lease without replaying the lookup',async()=>{
 const c=context();let lookups=0;
 c.api=async path=>{
  if(path.endsWith('/heartbeat'))return {json:async()=>({lease_until:'future'})};
  lookups++;throw Object.assign(new Error('Timed out'),{status:504});
 };
 vm.runInContext(extract('async function renew()','function resetCaptcha()'),c);
 await c.fetchResult('human-token');
 assert.equal(c.current.id,'item');assert.equal(c.token,'');assert.equal(c.healthy,false);
 await c.renew();
 assert.equal(c.healthy,true);assert.equal(lookups,1);assert.match(c.message,/fresh CAPTCHA/);
});
test('expired assignments cannot be resubmitted',async()=>{
 const c=context();c.api=async()=>{throw Object.assign(new Error('Assignment expired.'),{status:409});};
 vm.runInContext(extract('async function fetchResult(','function resetCaptcha()'),c);await c.fetchResult('human-token');assert.equal(c.current,null);assert.equal(c.token,'');
});
test('heartbeat rejection clears the stale assignment',async()=>{
 const c=context();c.api=async()=>{throw Object.assign(new Error('Assignment expired.'),{status:409});};
 vm.runInContext(extract('async function renew()','async function fetchResult('),c);await c.renew();assert.equal(c.current,null);assert.equal(c.healthy,false);
});
test('temporary heartbeat failure disables fetching without discarding the lease',async()=>{
 const c=context();c.api=async()=>{throw Object.assign(new Error('Connection lost.'),{status:0});};
 vm.runInContext(extract('async function renew()','async function fetchResult('),c);await c.renew();assert.equal(c.current.id,'item');assert.equal(c.healthy,false);
});
test('heartbeat throttles requests between lease renewals',async()=>{
 const c=context();let requests=0;c.api=async()=>{requests++;return {json:async()=>({lease_until:'future'})};};
 vm.runInContext(extract('async function renew()','async function fetchResult('),c);await c.renew();await c.renew();assert.equal(requests,1);
});
test('late file refresh cannot overwrite another open file',async()=>{
 const c=context();c.api=async()=>{c.fileId='new-file';return {json:async()=>({name:'old-file'})};};
 vm.runInContext(extract('async function refresh()','async function release()'),c);await c.refresh();assert.notEqual(c.fileInfo.name,'old-file');assert.equal(c.polling,false);
});

test('users see a download action for partially filled files',async()=>{
 const c=context();c.fileId=null;c.api=async()=>({json:async()=>({files:[{id:'partial',name:'Class.xlsx',remaining:1,done:1,total:2,status:'partial'}]})});
 let downloaded;c.download=(url,name)=>{downloaded={url,name};};
 vm.runInContext(extract('function cell(','async function loadRows()'),c);await c.loadFiles();
 const actions=c.$('files-body').children[0].children[3].children;
 assert.deepEqual(actions.map(a=>a.textContent),['Continue','Data','Download Excel ↓']);actions[2].click();
 assert.equal(downloaded.url,'/api/files/partial/excel');assert.equal(downloaded.name,'Class.xlsx');
});
test('saved rows load for users and expose real pagination',async()=>{
 const c=context();let path;c.api=async url=>{path=url;return {json:async()=>({rows:[{values:{NIC:'200012345678','Student Name':'Saved'},status:'partial'}],has_more:true})};};
 vm.runInContext(extract('function cell(','async function loadFiles()'),c);
 vm.runInContext(extract('async function loadRows()','async function refresh()'),c);await c.loadRows();
 assert.equal(path,'/api/files/file/rows?offset=0&view=saved');assert.equal(c.$('rows-body').children.length,1);assert.equal(c.$('next-page').disabled,false);
});
test('late rows from a previous filter cannot replace the current view',async()=>{
 const c=context();c.api=async()=>{c.rowView='complete';return {json:async()=>({rows:[{}],has_more:false})};};
 vm.runInContext(extract('async function loadRows()','async function refresh()'),c);await c.loadRows();assert.equal(c.$('rows-body').children.length,0);
});
test('CAPTCHA footer shows the live counts for the whole file',()=>{
 const c=context();c.fileInfo={name:'Class.xlsx',done:3,total:6,complete:2,partial:1,invalid:1,remaining:3};
 vm.runInContext(extract('function renderProgress()','function cell('),c);c.renderProgress();
 assert.equal(c.$('data-progress').textContent,'Completed 2 · Partial 1 · Invalid 1 · Remaining 3');assert.equal(c.$('data-title').textContent,'Current data');assert.equal(c.$('check-panel').hidden,false);
});
test('completed data can be opened without claiming a NIC',async()=>{
 const c=context();c.busy=false;c.release=async()=>{};c.history={replaceState(){}};c.api=async()=>({json:async()=>({name:'Class.xlsx',remaining:0})});let claims=0;c.claim=async()=>{claims++;};
 vm.runInContext(extract('async function openFile(','async function claim()'),c);await c.openFile('done',true);assert.equal(claims,0);assert.equal(c.dataOnly,true);assert.equal(c.rowView,'complete');
});
test('the retired official page controls and bridge are absent',()=>{
 const html=fs.readFileSync(__dirname+'/web/static/index.html','utf8');
 assert.doesNotMatch(html+source,/helper-extension|helper-dialog|mode-helper|official-page-enabled|ict-results-helper/);
});
test('opening a file continues directly without prompting for staff name',async()=>{
 const c=context();c.history={replaceState(){}};c.fileId=null;
 let claimed=false;c.api=async path=>{if(path.endsWith('/claim'))claimed=true;return {json:async()=>({remaining:1,total:2,done:1,rows:[],has_more:false})};};
 vm.runInContext(extract('async function openFile(','async function claim()'),c);
 c.release=async()=>{};c.claim=async()=>{claimed=true;};
 await c.openFile('one');assert.equal(c.fileId,'one');assert.equal(claimed,true);
});
test('a claim sends only the worker identity',async()=>{
 const c=context();c.current=null;let body;
 c.api=async(path,options)=>{body=JSON.parse(options.body);return {json:async()=>({item:{id:'x'}})};};
 vm.runInContext(extract('async function claim()','async function renew()'),c);
 await c.claim();assert.deepEqual(body,{worker_id:'worker'});
});
test('unchanged live polling keeps file action buttons in place',async()=>{
 const c=context();c.fileId=null;c.api=async()=>({json:async()=>({files:[{id:'partial',name:'Class.xlsx',remaining:1,done:1,total:2,status:'partial'}]})});
 vm.runInContext(extract('function cell(','async function loadRows()'),c);await c.loadFiles();const row=c.$('files-body').children[0];await c.loadFiles();assert.equal(c.$('files-body').children[0],row);
});
test('only admin file lists have a delete action',async()=>{
 const c=context();c.role='admin';c.fileId=null;c.api=async()=>({json:async()=>({files:[{id:'one',name:'Class.xlsx',remaining:1,done:0,total:1,status:'incomplete',excel_synced:true}]})});
 vm.runInContext(extract('function cell(','async function loadRows()'),c);await c.loadFiles();
 assert.equal(c.$('files-body').children[0].children[3].children.at(-1).textContent,'Delete');
});
test('cancelling deletion confirms the filename and sends no request',async()=>{
 const c=context();c.role='admin';let prompt,requests=0;c.window={confirm:message=>{prompt=message;return false;}};c.api=async()=>{requests++;};
 vm.runInContext(extract('async function deleteFile(','async function loadRows()'),c);await c.deleteFile({id:'one',name:'Class.xlsx'});
 assert.match(prompt,/Class.xlsx/);assert.match(prompt,/recycle bin/);assert.match(prompt,/restore/);assert.equal(requests,0);assert.equal(c.busy,false);
});
test('confirmed deletion sends DELETE and refreshes the file list',async()=>{
 const c=context();c.role='admin';c.window={confirm:()=>true};let sent,loads=0;c.api=async(url,options)=>{sent={url,options};};c.loadFiles=async()=>{loads++;};
 vm.runInContext(extract('async function deleteFile(','async function loadRows()'),c);await c.deleteFile({id:'one',name:'Class.xlsx'});
 assert.equal(sent.url,'/api/admin/files/one');assert.equal(sent.options.method,'DELETE');assert.equal(JSON.parse(sent.options.body).confirmed,true);assert.equal(loads,1);assert.equal(c.busy,false);
});
test('users cannot invoke deletion even if they change the page controls',async()=>{
 const c=context();let confirmations=0,requests=0;c.window={confirm:()=>{confirmations++;return true;}};c.api=async()=>{requests++;};
 vm.runInContext(extract('async function deleteFile(','async function loadRows()'),c);await c.deleteFile({id:'one',name:'Class.xlsx'});assert.equal(confirmations,0);assert.equal(requests,0);
});
test('deleted active files return workers to the file list',async()=>{
 const c=context();c.api=async()=>{throw Object.assign(new Error('File not found.'),{status:404});};let loads=0;c.loadFiles=async()=>{loads++;};c.history={replaceState(){}};
 vm.runInContext(extract('function leaveWorkView()','async function release()'),c);await c.refresh();
 assert.equal(c.fileId,null);assert.equal(c.current,null);assert.equal(c.$('work-view').hidden,true);assert.equal(c.$('files-view').hidden,false);assert.equal(loads,1);
});

test('superadmin inherits file actions',async()=>{
 const c=context();c.role='superadmin';c.fileId=null;c.api=async()=>({json:async()=>({files:[{id:'one',name:'Class.xlsx',remaining:1,done:0,total:1,status:'incomplete',excel_synced:true,onedrive_synced:true}]})});
 vm.runInContext(extract('function cell(','async function deleteFile('),c);await c.loadFiles();
 const labels=c.$('files-body').children[0].children[3].children.map(b=>b.textContent);
 assert.ok(labels.includes('Delete'));assert.ok(labels.includes('Continue'));
});
test('presence describes the current tab without accepting a role or NIC',()=>{
 const c=context();c.document.hidden=false;c.fileId='file';c.dataOnly=true;c.superView=false;
 vm.runInContext(extract('function presenceBody(','async function sendPresence('),c);
 const body=c.presenceBody();assert.equal(body.page,'data');assert.equal(body.file_id,'file');assert.equal(body.role,undefined);assert.equal(body.nic,undefined);
 c.superView=true;c.fileId=null;assert.equal(c.presenceBody().page,'superadmin');assert.equal(c.presenceBody(true).leaving,true);
});
test('presence heartbeat is throttled and can immediately report navigation',async()=>{
 const c=context();c.presenceBusy=false;c.nextPresenceAt=0;c.presenceBody=()=>({worker_id:'worker'});let calls=0;c.api=async()=>{calls++;};
 vm.runInContext(extract('async function sendPresence(','function dateLabel('),c);
 await c.sendPresence();await c.sendPresence();assert.equal(calls,1);await c.sendPresence(true);assert.equal(calls,2);
});
test('a successful retry clears the no-available-NIC message',async()=>{
 const c=context();c.current=null;c.dataOnly=false;c.nextRenewAt=0;c.message='No available NICs.';
 c.api=async()=>({json:async()=>({item:{id:'next-item',nic:'200112345678',lease_token:'next-lease',values:{}}})});
 vm.runInContext(extract('async function claim()','async function renew()'),c);await c.claim();
 assert.equal(c.current.id,'next-item');assert.equal(c.message,'');
});

test('nonecap UI displays only when enabled and hides custom key button if disallowed',()=>{
 const c=context();
 c.nonecapConfig={enabled:false,user_keys_allowed:false,common_key_allowed:false,has_own_key:false};
 c.autoSolving=false;c.autoSolveAll=false;
 vm.runInContext(extract('function renderNonecap()','function renderControls()'),c);
 c.renderNonecap();
 assert.equal(c.$('nonecap-panel').hidden,true);

 c.nonecapConfig={enabled:true,user_keys_allowed:false,common_key_allowed:true,has_own_key:false};
 c.renderNonecap();
 assert.equal(c.$('nonecap-panel').hidden,false);
 assert.equal(c.$('nonecap-key-btn').hidden,true);
 assert.equal(c.$('auto-solve-all').disabled,false);

 c.nonecapConfig={enabled:true,user_keys_allowed:true,common_key_allowed:false,has_own_key:false};
 c.renderNonecap();
 assert.equal(c.$('nonecap-panel').hidden,false);
 assert.equal(c.$('nonecap-key-btn').hidden,false);
 assert.equal(c.$('auto-solve-all').disabled,true);
 assert.match(c.$('auto-solve-message').textContent,/Enter your API key/);

 c.nonecapConfig={enabled:true,user_keys_allowed:true,common_key_allowed:false,has_own_key:true};
 c.renderNonecap();
 assert.equal(c.$('auto-solve-all').disabled,false);
 assert.equal(c.$('auto-solve-message').textContent,'');

 c.autoSolveAll=true;
 c.renderNonecap();
 assert.equal(c.$('auto-solve-all').textContent,'Stop');
});

test('legacy browser credentials are erased from both storage areas',()=>{
 const c=context(),removed=[];c.window={localStorage:{removeItem:key=>removed.push(['local',key])},sessionStorage:{removeItem:key=>removed.push(['session',key])}};
 c.$('nonecap-key-input').value='old-private-key';
 vm.runInContext(extract('function clearSavedApiKey()','function showLogin()'),c);c.clearSavedApiKey();
 assert.deepEqual(removed,[['local','user_api_key'],['session','user_api_key']]);assert.equal(c.$('nonecap-key-input').value,'');
});
function accessContext(){
 const c=context();c.accessSettingsVersion=0;c.accessSettingsSaving=false;c.autoSolving=false;c.autoSolveAll=false;
 c.nonecapConfig={enabled:true,user_keys_allowed:true,has_own_key:false,nonecap_enabled:false,nonecap_user_keys_allowed:false};
 vm.runInContext(extract('async function loadNonecapSettings()','function renderControls()'),c);return c;
}
test('a new login never restores another login’s browser-stored key',async()=>{
 const c=accessContext(),requests=[];c.localStorage={getItem:()=>{throw new Error('Browser keys must not be read');}};
 c.api=async(path,options)=>{requests.push({path,options});return {json:async()=>({enabled:true,user_keys_allowed:true,has_own_key:false,nonecap_enabled:true,nonecap_user_keys_allowed:true})};};
 await c.loadNonecapSettings();assert.equal(requests.length,1);assert.equal(requests[0].options,undefined);assert.equal(c.nonecapConfig.has_own_key,false);
});
test('permission checkboxes retain the server-confirmed state after saving',async()=>{
 const c=accessContext();c.role='superadmin';c.$('nonecap-enabled').checked=true;c.$('nonecap-common-key').checked=true;c.$('nonecap-user-keys').checked=true;
 let sent;
 c.api=async(path,opts)=>{sent=JSON.parse(opts.body);return {json:async()=>({nonecap_enabled:true,nonecap_common_key_allowed:true,nonecap_user_keys_allowed:true})};};
 await c.saveAccessSettings();
 assert.equal(sent.common_key_allowed,true);
 assert.equal(c.$('nonecap-enabled').checked,true);assert.equal(c.$('nonecap-common-key').checked,true);assert.equal(c.$('nonecap-user-keys').checked,true);
 assert.equal(c.nonecapConfig.nonecap_enabled,true);assert.equal(c.nonecapConfig.nonecap_common_key_allowed,true);assert.equal(c.$('nonecap-enabled').disabled,false);
});
test('stale permission polls cannot overwrite a completed administrative change',async()=>{
 const c=accessContext();c.role='superadmin';let answer;
 c.api=async(path,options)=>options?{json:async()=>({nonecap_enabled:true,nonecap_user_keys_allowed:true})}:new Promise(resolve=>{answer=resolve;});
 const polling=c.loadNonecapSettings();c.$('nonecap-enabled').checked=true;c.$('nonecap-user-keys').checked=true;await c.saveAccessSettings();
 answer({json:async()=>({enabled:true,user_keys_allowed:true,has_own_key:false,nonecap_enabled:false,nonecap_user_keys_allowed:false})});await polling;
 assert.equal(c.$('nonecap-enabled').checked,true);assert.equal(c.$('nonecap-user-keys').checked,true);
});
test('failed permission saves restore the last confirmed state and release the controls',async()=>{
 const c=accessContext();c.role='superadmin';c.$('nonecap-enabled').checked=true;c.api=async()=>{throw new Error('Offline');};
 await c.saveAccessSettings();assert.equal(c.$('nonecap-enabled').checked,false);assert.equal(c.$('nonecap-enabled').disabled,false);assert.equal(c.accessSettingsSaving,false);
});
test('ordinary roles cannot invoke the administrative permission save',async()=>{
 const c=accessContext();let requests=0;c.api=async()=>{requests++;};await c.saveAccessSettings();assert.equal(requests,0);
});
test('superadmin overview refreshes permission state alongside monitoring',async()=>{
 const c=context();c.superView=true;let settings=0,overview=0;c.loadNonecapSettings=async()=>{settings++;};c.loadDashboard=async()=>{overview++;};
 vm.runInContext(extract('async function refresh()','async function release()'),c);await c.refresh();assert.equal(settings,1);assert.equal(overview,1);
});
test('sign-out UI clears remembered credentials and the previous permission cache',()=>{
 const c=context();let cleared=0;c.clearSavedApiKey=()=>{cleared++;};c.nonecapConfig={has_own_key:true,enabled:true,user_keys_allowed:true};c.clearInterval=()=>{};c.timer=null;
 vm.runInContext(extract('function showLogin()','async function loadNonecapSettings()'),c);c.showLogin();assert.equal(cleared,1);assert.equal(c.nonecapConfig.has_own_key,false);assert.equal(c.nonecapConfig.enabled,false);
});

test('cloud sync requests contain only the linked file identifier and avoid duplicate in-flight jobs',async()=>{
 const c=context();c.driveSyncing=false;c.driveRetryAt=new Map();let finish,requests=0,path;
 c.api=async url=>{requests++;path=url;return new Promise(resolve=>{finish=resolve;});};
 vm.runInContext(extract('async function queueDriveSync(','function presenceBody('),c);
 const files=[{id:'linked',onedrive_connected:true,onedrive_synced:false}];
 const first=c.queueDriveSync(files);await c.queueDriveSync(files);assert.equal(requests,1);assert.equal(path,'/api/files/linked/onedrive/sync');
 finish({json:async()=>({synced:true})});await first;assert.equal(c.driveSyncing,false);
});
test('unlinked, disconnected and already-synced files do not make cloud requests',async()=>{
 const c=context();c.driveSyncing=false;c.driveRetryAt=new Map();let requests=0;c.api=async()=>{requests++;};
 vm.runInContext(extract('async function queueDriveSync(','function presenceBody('),c);
 await c.queueDriveSync([{id:'old',onedrive_connected:false,onedrive_synced:false},{id:'saved',onedrive_connected:true,onedrive_synced:true}]);assert.equal(requests,0);
});
test('automatic OneDrive sync waits until the server retry deadline',async()=>{
 const c=context();c.driveSyncing=false;c.driveRetryAt=new Map();let requests=0;
 c.api=async()=>{requests++;return {json:async()=>({synced:true})};};
 vm.runInContext(extract('async function queueDriveSync(','function presenceBody('),c);
 const file={id:'locked',onedrive_connected:true,onedrive_synced:false,onedrive_retry_at:new Date(Date.now()+45000).toISOString()};
 await c.queueDriveSync([file]);assert.equal(requests,0);
 file.onedrive_retry_at=new Date(Date.now()-1000).toISOString();
 await c.queueDriveSync([file]);assert.equal(requests,1);
});
test('fully filled uploads open Completed and show imported counts',async()=>{
 const c=context();let handler,selected,message;c.$('upload-form').addEventListener=(event,fn)=>{handler=fn;};c.selectedUploads=[{name:'completed.xlsx'}];c.resetUploadPreview=()=>{};c.missingRows=()=>'';c.$('year').value='2025';c.FormData=class{append(){}};
 c.api=async()=>({json:async()=>({complete:3,partial:0,remaining:0})});c.setListView=async value=>{selected=value;};c.notify=value=>{message=value;};
 vm.runInContext(extract("$('upload-form').addEventListener", "$('back').addEventListener"),c);c.role='admin';await handler({preventDefault(){}});
 assert.equal(selected,'completed');assert.match(message,/3 complete/);assert.equal(c.busy,false);
});

test('uploading several files isolates failures and never repeats successes',async()=>{
 const c=context();let handler,view;const sent=[];
 c.$('upload-form').addEventListener=(event,fn)=>{handler=fn;};
 c.role='admin';c.$('year').value='2026';
 c.FormData=class{append(k,v){this[k]=v;}};
 c.api=async(path,{body})=>{
  sent.push(body.file.name);assert.equal(body.year,'2026');
  if(body.file.name==='broken.csv')throw Error('Invalid data');
  return {json:async()=>({complete:1,partial:0,remaining:body.file.name==='last.csv'?1:0})};
 };
 c.setListView=async v=>{view=v;};
 vm.runInContext(extract('let selectedUploads=',"$('copy-nic').addEventListener"),c);
 vm.runInContext("selectedUploads=[{name:'first.csv'},{name:'broken.csv'},{name:'last.csv'}]",c);
 await handler({preventDefault(){}});
 await handler({preventDefault(){}});
 assert.deepEqual(sent,['first.csv','broken.csv','last.csv']);
 assert.equal(view,'active');assert.match(c.$('upload-report').textContent,/2 of 3 uploaded/);
 assert.match(c.$('upload-report').textContent,/broken.csv.*Invalid data/);
});
test('file screen keeps only Solve all and supports multiple uploads',()=>{
 const html=fs.readFileSync(__dirname+'/web/static/index.html','utf8');
 assert.doesNotMatch(html+source,/staff[_-]|id="auto-solve(?:-5)?"/i);
 assert.match(html,/id="auto-solve-all"/);assert.match(html,/id="file"[^>]+multiple/);
});
function driveSetupContext(){
 const c=context();c.driveReady=false;c.driveConnecting=false;c.driveSetup={ready:false,issues:[]};
 vm.runInContext(extract('function renderDriveSetup(','async function loadDashboard()'),c);return c;
}
test('missing deployment setup leaves instructions accessible while blocking credential submission',()=>{
 const c=driveSetupContext();c.renderDriveSetup({ready:false,issues:[{code:'token_key_missing',message:'Set ONEDRIVE_TOKEN_KEY in Vercel, then redeploy.'}]});
 assert.equal(c.$('connect-microsoft').disabled,false);assert.equal(c.$('save-drive-connect').disabled,true);
 assert.match(c.$('microsoft-setup').textContent,/ONEDRIVE_TOKEN_KEY/);assert.equal(c.$('microsoft-setup').hidden,false);
 assert.equal(c.$('drive-connect-status').textContent,c.$('microsoft-setup').textContent);
});
test('deployment recovery enables submission and clears obsolete setup notices',()=>{
 const c=driveSetupContext();c.renderDriveSetup({ready:false,issues:[{message:'Missing binary'}]});
 c.renderDriveSetup({ready:true,issues:[]});assert.equal(c.driveReady,true);assert.equal(c.$('save-drive-connect').disabled,false);
 assert.equal(c.$('microsoft-setup').hidden,true);assert.equal(c.$('drive-connect-status').textContent,'');
});
test('readiness polling cannot re-enable a connection submission already in progress',()=>{
 const c=driveSetupContext();c.driveConnecting=true;c.renderDriveSetup({ready:true,issues:[]});
 assert.equal(c.$('save-drive-connect').disabled,true);
});
test('an unconfigured connection form never uploads a selected credential file',async()=>{
 const c=driveSetupContext();let handler,calls=0,message;
 c.$('drive-connect-form').addEventListener=(event,fn)=>{handler=fn;};c.api=async()=>{calls++;};c.notify=value=>{message=value;};
 c.driveSetup={ready:false,issues:[{message:'Set ONEDRIVE_TOKEN_KEY in Vercel, then redeploy.'}]};
 vm.runInContext(extract("$('drive-connect-form').addEventListener", "$('onedrive-form').addEventListener"),c);
 await handler({preventDefault(){}});assert.equal(calls,0);assert.match(message,/ONEDRIVE_TOKEN_KEY/);
});

test('single auto-solve keeps assignment on key or captcha error and advances on success',async()=>{
 const c=context();c.autoSolving=false;c.autoSolveAll=false;
 vm.runInContext(extract('function autoSolveMessage(','async function startApp()'),c);
 c.api=async()=>{throw Object.assign(new Error('Invalid or unauthorized NoneCap API key.'),{status:402,kind:'key'});};
 await c.doAutoSolve();
 assert.equal(c.current.id,'item');
 assert.equal(c.$('auto-solve-message').className,'error');
 assert.match(c.$('auto-solve-message').textContent,/API key/);

 let claimed=0;c.claim=async()=>{claimed++;};
 c.api=async path=>({json:async()=>path.endsWith('/auto-solve')?{item:{status:'complete'},message:'Saved.'}:{remaining:1,done:1,total:2}});
 await c.doAutoSolve();
 assert.equal(c.current,null);assert.equal(claimed,1);assert.equal(c.$('auto-solve-message').textContent,'Saved.');
});

test('auto-solve-5 runs one concurrent batch of 5 and re-claims next NIC',async()=>{
 const c=context();c.autoSolving=false;c.autoSolveAll=false;c.nonecapConfig={enabled:true,common_key_allowed:true,has_own_key:false};
 vm.runInContext(extract('function autoSolveMessage(','async function startApp()'),c);
 let sent,claimed=0;c.claim=async()=>{claimed++;};
 c.api=async(path,opts)=>{sent=JSON.parse(opts.body);return {json:async()=>({claimed:5,solved:4,partial:0,invalid:1,errors:0,file:{remaining:2,done:5,total:7}})};};
 await c.doAutoSolveBatch(false);
 assert.equal(sent.count,5);assert.equal(sent.item_id,'item');assert.equal(sent.lease_token,'lease');
 assert.equal(claimed,1);assert.match(c.$('auto-solve-message').textContent,/4 saved, 1 invalid/);
});

test('auto-solve-all loops 5 at a time until done and stops immediately on key error',async()=>{
 const c=context();c.autoSolving=false;c.autoSolveAll=false;c.nonecapConfig={enabled:true,common_key_allowed:true,has_own_key:false};
 vm.runInContext(extract('function autoSolveMessage(','async function startApp()'),c);
 let calls=0;
 c.api=async()=>{calls++;
  if(calls===1)return {json:async()=>({claimed:5,solved:5,partial:0,invalid:0,errors:0,file:{remaining:3,done:5,total:8}})};
  return {json:async()=>({claimed:3,solved:3,partial:0,invalid:0,errors:0,file:{remaining:0,done:8,total:8}})};
 };
 await c.doAutoSolveBatch(true);
 assert.equal(calls,2);assert.equal(c.autoSolveAll,false);assert.match(c.$('auto-solve-message').textContent,/All done! 8 saved/);

 calls=0;
 c.api=async()=>{calls++;return {json:async()=>({claimed:5,solved:1,partial:0,invalid:0,errors:4,stop_reason:'key',error:'Credits depleted.',file:{remaining:10,done:1,total:11}})};};
 await c.doAutoSolveBatch(true);
 assert.equal(calls,1);assert.equal(c.autoSolveAll,false);assert.equal(c.$('auto-solve-message').className,'error');
 assert.match(c.$('auto-solve-message').textContent,/Credits depleted/);
});

test('auto-solve-all stops cleanly after current batch when user clicks Stop',async()=>{
 const c=context();c.autoSolving=false;c.autoSolveAll=false;c.nonecapConfig={enabled:true,common_key_allowed:true,has_own_key:false};
 vm.runInContext(extract('function autoSolveMessage(','async function startApp()'),c);
 let calls=0,claimed=0,stops=0;c.claim=async()=>{claimed++;};c.release=async()=>{stops++;};
 c.api=async()=>{calls++;vm.runInContext("stopRequested=true",c);c.autoSolveAll=false;return {json:async()=>({claimed:5,solved:5,partial:0,invalid:0,errors:0,file:{remaining:5,done:5,total:10}})};};
 await c.doAutoSolveBatch(true);
 assert.equal(calls,1);assert.equal(claimed,0);assert.equal(stops,1);assert.match(c.$('auto-solve-message').textContent,/Stopped\. 5 saved/);
});

test('busy run returns the second tab to the file list with an error',async()=>{
 const c=context();c.current=null;c.history={replaceState(){}};c.loadFiles=async()=>{};
 c.api=async()=>{throw Object.assign(new Error('A file is already running.'),{kind:'run_busy',status:409});};
 c.notify=(message,error)=>{c.notice=message;c.isError=error;};
 vm.runInContext(extract('function leaveWorkView()','async function refresh()'),c);
 vm.runInContext(extract('async function claim()','async function renew()'),c);
 await c.claim();
 assert.equal(c.fileId,null);assert.equal(c.busy,false);assert.equal(c.isError,true);
 assert.match(c.notice,/already running/);assert.equal(c.$('files-view').hidden,false);
});

test('leaving work releases the reservation even between rows, reading data does not',async()=>{
 const c=context();c.current=null;
 const posted=[];c.api=async(path,options)=>posted.push([path,JSON.parse(options.body)]);
 vm.runInContext(extract('async function release()','async function openFile('),c);
 await c.release();c.dataOnly=true;await c.release();
 assert.deepEqual(posted,[['/api/files/file/stop',{worker_id:'worker'}]]);
});

test('key_busy during auto-solve-batch keeps the file open and restores current NIC',async()=>{
 const c=context();c.autoSolving=false;c.autoSolveAll=false;c.nonecapConfig={enabled:true,user_keys_allowed:true,common_key_allowed:true,has_own_key:false};
 let claimed=0;c.claim=async()=>{claimed++;};
 c.api=async()=>{throw Object.assign(new Error('This API key is already running another file.'),{kind:'key_busy',status:409});};
 vm.runInContext(extract('function autoSolveMessage(','async function startApp()'),c);
 await c.doAutoSolveBatch(false);
 assert.equal(c.fileId,'file');assert.equal(c.current.id,'item');assert.equal(claimed,0);
 assert.equal(c.$('auto-solve-message').className,'error');
 assert.match(c.$('auto-solve-message').textContent,/API key is already running/);
});

test('key_busy during claim stops the current tab before returning to the list',async()=>{
 const c=context();c.current=null;c.history={replaceState(){}};c.loadFiles=async()=>{};
 const stops=[];
 c.api=async(path,opts)=>{
  if(path.endsWith('/stop')){stops.push([path,JSON.parse(opts.body).worker_id,c.fileId]);return;}
  throw Object.assign(new Error('This API key is already running another file.'),{kind:'key_busy',status:409});};
 c.notify=(message,error)=>{c.notice=message;c.isError=error;};
 vm.runInContext(extract('function leaveWorkView()','async function refresh()'),c);
 vm.runInContext(extract('async function claim()','async function renew()'),c);
 vm.runInContext(extract('async function release()', 'async function openFile('),c);
 await c.claim();
 assert.deepEqual(stops,[['/api/files/file/stop','worker','file']]);
 assert.equal(c.fileId,null);assert.equal(c.isError,true);assert.match(c.notice,/API key is already running/);
});

test('nav API key button tracks user_keys_allowed setting',()=>{
 const c=context();c.autoSolving=false;c.autoSolveAll=false;c.current=null;
 c.nonecapConfig={enabled:true,user_keys_allowed:true,common_key_allowed:false,has_own_key:false};
 vm.runInContext(extract('function renderNonecap()','function renderControls()'),c);
 c.renderNonecap();
 assert.equal(c.$('nav-nonecap-key-btn').hidden,false);
 c.nonecapConfig={enabled:true,user_keys_allowed:false,common_key_allowed:true,has_own_key:false};
 c.renderNonecap();
 assert.equal(c.$('nav-nonecap-key-btn').hidden,true);
});
