const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const {test} = require('node:test');
const {randomUUID} = require('node:crypto');
const source = fs.readFileSync(__dirname+'/web/static/app.js','utf8');
const columns = ['NIC','Student Name','District Rank','Island Rank','Z-Score','Subject Stream','ICT Grade'];
function setup(){
  const context=vm.createContext({crypto:{randomUUID},COLUMNS:columns,STATUSES:new Set(['pending','complete','partial','failed','invalid','skipped']),config:{max_rows:10000}});
  vm.runInContext(source.slice(source.indexOf('function freshRow('), source.indexOf('function active(')),context);
  return context;
}
const backup=rows=>({version:1,year:'2025',fileName:'test.xlsx',rows});
const values=nic=>Object.fromEntries(columns.map(c=>[c,c==='NIC'?nic:c==='ICT Grade'?'A':'Example']));
test('backup restores statuses, values and leading-zero NICs',()=>{
  const c=setup();const nic='001234567890';const restored=c.validateBackup(backup([{nic,status:'complete',values:values(nic)}]));
  assert.equal(restored.rows[0].nic,nic);assert.equal(restored.rows[0].status,'complete');assert.equal(restored.rows[0].values['ICT Grade'],'A');
});
test('incomplete completed records are flagged when restored',()=>{const c=setup();assert.equal(c.validateBackup(backup([{nic:'200012345678',status:'complete',values:{}}])).rows[0].status,'partial');});
test('invalid NICs cannot be restored as completed',()=>{const c=setup();assert.equal(c.validateBackup(backup([{nic:'BAD',status:'complete',values:values('BAD')}])).rows[0].status,'invalid');});
test('unknown backup versions and oversized lists are rejected',()=>{const c=setup();assert.throws(()=>c.validateBackup({version:2,year:'2025',rows:[]}));c.config.max_rows=1;assert.throws(()=>c.validateBackup(backup([{},{}])));});
test('restored rows get unique IDs and unrecognised fields are dropped',()=>{const c=setup();const restored=c.validateBackup(backup([{id:'same',nic:'200012345678',status:'pending',token:'secret'},{id:'same',nic:'200012345678',status:'pending'}]));assert.notEqual(restored.rows[0].id,restored.rows[1].id);assert.equal(restored.rows[0].token,undefined);});
function lookupContext(){
  const c=setup();c.state=backup([]);c.state.autoNext=false;c.running=true;c.busy=false;c.captchaToken='one-use-token';c.log=()=>{};c.render=()=>{};c.toast=()=>{};c.resetCaptcha=()=>{};c.ensureCaptcha=()=>{};c.selectNext=()=>{};c.save=async()=>{};c.jsonOptions=body=>body;
  c.activeId='current';c.active=()=>c.state.rows.find(r=>r.id===c.activeId);
  vm.runInContext(source.slice(source.indexOf('async function lookup('),source.indexOf('async function importFile(')),c);
  return c;
}
test('successful lookup updates duplicates including previously completed rows',async()=>{
  const c=lookupContext(),nic='200012345678';c.state.rows=[{id:'current',nic,status:'pending',values:{}},{id:'duplicate',nic,status:'complete',values:{'ICT Grade':'B'}},{id:'other',nic:'912345678V',status:'pending',values:{}}];
  c.api=async()=>({json:async()=>({values:values(nic),status:'complete',note:''})});
  await c.lookup('one-use-token');assert.equal(c.state.rows[0].status,'complete');assert.equal(c.state.rows[1].values['ICT Grade'],'A');assert.equal(c.state.rows[2].status,'pending');assert.equal(c.captchaToken,'');assert.equal(c.busy,false);
});
test('failed lookup preserves prior verified results',async()=>{
  const c=lookupContext(),nic='200012345678';c.state.rows=[{id:'current',nic,status:'complete',values:values(nic)}];c.api=async()=>{throw new Error('expired');};await c.lookup('one-use-token');assert.equal(c.state.rows[0].status,'complete');assert.equal(c.state.rows[0].values['ICT Grade'],'A');assert.equal(c.running,false);
});
test('failed pending lookup records an actionable error and pauses',async()=>{
  const c=lookupContext();c.state.rows=[{id:'current',nic:'200012345678',status:'pending',values:{}}];c.api=async()=>{throw new Error('Complete a fresh CAPTCHA');};await c.lookup('one-use-token');assert.equal(c.state.rows[0].status,'failed');assert.match(c.state.rows[0].note,/fresh CAPTCHA/);assert.equal(c.running,false);assert.equal(c.busy,false);
});
