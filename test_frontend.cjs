const fs=require('node:fs');
const vm=require('node:vm');
const assert=require('node:assert/strict');
const {test}=require('node:test');
const source=fs.readFileSync(__dirname+'/web/static/app.js','utf8');
function extract(start,end){return source.slice(source.indexOf(start),source.indexOf(end));}
function context(){
 const elements=new Map();const c=vm.createContext({Date,JSON,encodeURIComponent,setTimeout,clearTimeout});
 c.$=id=>{if(!elements.has(id))elements.set(id,{disabled:false,textContent:'',style:{}});return elements.get(id);};
 c.current={id:'item',nic:'200012345678',lease_token:'lease',status:'pending',values:{}};c.workerId='worker';c.fileId='file';c.fileInfo={remaining:1,done:0,total:1};c.busy=false;c.healthy=true;c.token='human-token';c.polling=false;c.renewing=false;c.nextRenewAt=0;c.role='user';c.document={hidden:false};c.renderControls=()=>{};c.renderProgress=()=>{};c.loadRows=async()=>{};c.resetCaptcha=()=>{c.token='';};c.ensureCaptcha=()=>{};c.workMessage=message=>{c.message=message;};c.notify=()=>{};c.claim=async()=>{};c.post=body=>({body:JSON.stringify(body)});
 vm.runInContext(extract('function assignment()','function showLogin()'),c);return c;
}
test('fetch controls reject stale or disconnected assignments',()=>{
 const c=context();vm.runInContext(extract('function renderControls()','function renderProgress()'),c);c.healthy=false;c.renderControls();assert.equal(c.$('fetch-inline').disabled,true);assert.equal(c.$('fetch-helper').disabled,true);c.healthy=true;c.renderControls();assert.equal(c.$('fetch-inline').disabled,false);c.current=null;c.renderControls();assert.equal(c.$('fetch-helper').disabled,true);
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
