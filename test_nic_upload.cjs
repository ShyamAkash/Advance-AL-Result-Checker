const {test}=require('node:test');
const fs=require('node:fs');
const vm=require('node:vm');
const assert=require('node:assert/strict');

test('preview displays scientific notation warning in the upload panel',async()=>{
 const source=fs.readFileSync(__dirname+'/web/static/app.js','utf8');
 const warning='Warning. 1 NIC value uses scientific notation (CSV line 2). Upload blocked.';
 const element=()=>({children:[],setAttribute(){},replaceChildren(...nodes){this.children=nodes;}});
 const label=element(), preview=element();
 const context=vm.createContext({
  $:id=>id==='upload-preview'?preview:label,
  manager:()=>true,document:{createElement:element},FormData:class{append(){}},
  api:async()=>{throw new Error(warning);}
 });
 const start=source.indexOf('async function previewSelectedFile(');
 const end=source.indexOf('const dropZone=',start);
 assert.ok(start>=0&&end>start);
 vm.runInContext(source.slice(start,end),context);
 // Accept either single-file or multi-file preview signatures.
 await context.previewSelectedFile({name:'test.csv'},preview);
 assert.equal(preview.children[0].textContent,warning);
 assert.equal(preview.children[0].className,'invalid-sample');
});
