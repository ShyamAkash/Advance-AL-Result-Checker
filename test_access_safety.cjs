const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const source=fs.readFileSync(__dirname+'/web/static/app.js','utf8');
const extract=(name,next)=>source.slice(source.indexOf(name),source.indexOf(next,source.indexOf(name)+1));
function multiContext(){
 const fields=new Map(),messages=[],c=vm.createContext({
  busy:false,role:'superadmin',superView:false,fileId:null,multiFileRunning:false,multiFileStop:false,
  filesKey:'',workerId:'synthetic',manager:()=>true,
  $:id=>{if(!fields.has(id))fields.set(id,{disabled:false,hidden:false,value:'5'});return fields.get(id);},
  renderControls:()=>{},notify:(m,e)=>messages.push([m,e]),playAlertTone:()=>{},post:x=>x,
  window:{confirm:()=>true},loadFiles:async()=>{},messages
 });
 vm.runInContext(extract('async function solveAllFiles(){','function toggleSolveAll('),c);return c;
}
test('multi-file failure stops immediately and retains the error message',async()=>{
 for(const kind of ['key_busy','worker_busy','network','permanent']){
  const c=multiContext();let requests=0;
  c.api=async path=>{
   if(path==='/api/files')return {json:async()=>({files:[{id:'a',name:'Test',remaining:3}]})};
   requests++;assert.equal(c.busy,true);assert.equal(c.multiFileRunning,true);
   // A second click can request Stop, but cannot start another run.
   throw Object.assign(new Error('Request rejected'),{kind});
  };
  await c.solveAllFiles();assert.equal(requests,1);
  assert.equal(c.busy,false);assert.equal(c.multiFileRunning,false);
  assert.match(c.$('solve-all-files-status').textContent,/Stopped.*Request rejected.*Check saved data/);
 }
});
test('multi-file start is locked during the initial file-list request',async()=>{
 const c=multiContext();let calls=0,resolve;
 c.api=async()=>{calls++;return new Promise(r=>resolve=r);};
 const pending=c.solveAllFiles();assert.equal(c.busy,true);assert.equal(c.$('solve-all-files-btn').disabled,true);
 await c.solveAllFiles();assert.equal(calls,1);
 c.window.confirm=()=>false;
 resolve({json:async()=>({files:[{id:'a',remaining:1}]})});
 await pending;assert.equal(c.busy,false);assert.equal(c.$('solve-all-files-btn').disabled,false);
});
test('unresolved work does not silently report all files finished',async()=>{
 const c=multiContext();let requests=0;
 c.api=async path=>path==='/api/files'?{json:async()=>({files:[{id:'a',name:'Test',remaining:3}]})}:
  {json:async()=>{requests++;return {file:{remaining:3},claimed:0};}};
 await c.solveAllFiles();assert.equal(requests,1);
 assert.match(c.$('solve-all-files-status').textContent,/Stopped.*unresolved records/);
});
test('single-file loop stops on reported errors and does not reacquire another item',async()=>{
 const c=vm.createContext({
  fileId:'a',fileInfo:{remaining:3},busy:false,healthy:true,autoSolving:false,autoSolveAll:false,
  nonecapConfig:{has_own_key:false,common_key_allowed:true},stopRequested:false,autoSolveSize:5,
  current:null,workerId:'synthetic',dataOnly:false,Date,
  renderControls(){},renderProgress(){},resetCaptcha(){},loadRows:async()=>{},
  autoSolveMessage(){},notify(){},playAlertTone(){},post:x=>x,
  formatEta(){return '';},claim:async()=>{throw Error('Unexpected new assignment');}
 });
 let calls=0;
 c.api=async()=>{calls++;return {json:async()=>({
  claimed:1,solved:0,invalid:0,errors:1,stop_reason:'rate_limit',error:'Request rejected',file:{remaining:3}
 })}};
 vm.runInContext(extract('async function doAutoSolveBatch(','async function startApp()'),c);
 await c.doAutoSolveBatch(true,5);
 assert.equal(calls,1);assert.equal(c.busy,false);assert.equal(c.autoSolveAll,false);
});
