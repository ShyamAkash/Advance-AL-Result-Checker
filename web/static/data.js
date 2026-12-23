'use strict';
const $=id=>document.getElementById(id);
const form=$('filters'), selected=new Set();
const columns=[
 ['name','Student Name'],['nic','NIC'],['index','Index Number'],['grade','ICT Grade'],
 ['stream','Subject Stream'],['district','District'],['island','Island Rank'],
 ['rank','District Rank'],['z','Z-Score'],['subject1','Subject 1'],['mark1','Mark 1'],
 ['subject2','Subject 2'],['mark2','Mark 2'],['year','Year','exam_year'],
 ['status','Status','status'],['file','File','filename'],['staff','Staff','staff'],
 [null,'Reused from','reused_from'],['updated','Updated','updated_at'],[null,'Note','note']
];
let files=[],page=1,sort='updated',descending=true,revision=0,applied=null,target=null;
function el(tag,text){
 const node=document.createElement(tag);
 if(text!=null)node.textContent=text;
 return node;
}
function message(text,error=false){
 $('message').textContent=text;
 $('message').classList.toggle('error',error);
}
async function request(url,data,method){
 const options={method:method||(data?'POST':'GET'),cache:'no-store'};
 if(data){options.headers={'Content-Type':'application/json'};options.body=JSON.stringify(data);}
 const response=await fetch(url,options);
 if(response.status===401||response.status===403){location.replace('/');throw Error('Sign in again.');}
 if(!response.ok){
  const detail=(await response.json().catch(()=>({}))).detail;
  throw Error(typeof detail==='string'?detail:'Could not load results. Check the filters and try again.');
 }
 return response;
}
function changed(){
 revision++;applied=null;$('export').disabled=true;
 $('results').hidden=true;message('Apply filters to update results.');
}
function selection(){
 $('selection').textContent=selected.size?selected.size+' files selected':'All files ('+files.length+')';
}
function visible(){
 const q=$('find').value.toLowerCase();
 return files.filter(f=>[f.name,f.exam_year,...(f.names||[])].join(' ').toLowerCase().includes(q));
}
function renderFiles(){
 selection();
 $('choices').replaceChildren(...visible().map(f=>{
  const row=el('div'),label=el('label'),check=el('input'),add=el('button','Add staff');
  check.type='checkbox';check.checked=selected.has(f.id);
  check.onchange=()=>{if(check.checked)selected.add(f.id);else selected.delete(f.id);selection();changed();};
  label.append(check,el('span',[f.name,f.exam_year,new Date(f.created_at).toLocaleString(),...(f.names||[])].join(' · ')));
  add.className='plain';add.type='button';
  add.onclick=()=>{
   target=f.id;$('target').textContent=f.name;$('staff').value='';$('staff-error').textContent='';
   $('assign').showModal();
  };
  row.append(label,add);return row;
 }));
}
async function options(){
 const data=await(await request('/api/superadmin/data/options')).json();
 files=data.files;
 populateYears();
 if(view==='compare')showActivity(1);
 const choices={...data.choices,year:files.map(f=>f.exam_year),staff:files.flatMap(f=>f.names||[])};
 for(const [name,values] of Object.entries(choices)){
  const input=form.elements.namedItem(name),previous=input.value,first=input.options[0];
  const distinct=new Map((values||[]).filter(Boolean).map(v=>[name==='staff'?v.toLowerCase():v,v]));
  input.replaceChildren(first,...[...distinct.values()].sort().map(v=>new Option(v,v)));
  if(previous){
   if(![...input.options].some(o=>o.value===previous))input.add(new Option(previous,previous));
   input.value=previous;
  }
 }
 renderFiles();
 if([...selected].some(id=>!files.some(f=>f.id===id)))throw Error('A selected file was deleted. Clear the selection to continue.');
}
function metrics(s,groups){
 const rate=(n,d)=>d?(100*n/d).toFixed(1)+'%':'—';
 const totals=[
  ['Records',s.total],['Files',s.files],['Distinct valid IDs',s.unique_ids],['Complete',s.complete],
  ['Completion',rate(s.complete,s.total)],['Invalid',s.invalid],['Partial',s.partial],
  ['Pending',s.pending],['Errors',s.errors],['ICT grades',s.graded],['ICT passes',s.passes],
  ['ICT pass rate',rate(s.passes,s.graded)],['Island rank < 20',s.island_top],
  ['District rank < 10',s.district_top],['Best island rank',s.best_island],['Best district rank',s.best_district],
  ['Average Z-score',s.average_z],['Highest Z-score',s.highest_z],['Lowest Z-score',s.lowest_z]
 ];
 $('numbers').replaceChildren(...totals.map(([title,n])=>{
  const card=el('div');card.append(el('span',title),el('strong',n??'—'));return card;
 }));
 $('breakdown').replaceChildren(...[['grade','ICT grades'],['stream','Streams'],['district','Districts']].map(([key,title])=>{
  const box=el('section');box.append(el('h3',title));
  const values=new Map(key==='grade'?[...'ABCSF'].map(label=>[label,0]):[]);
  let max=1;
  for(const group of groups){
   if(group.category!==key)continue;
   values.set(group.label,group.n);max=Math.max(max,group.n);
  }
  for(const [label,n] of values){
   const row=el('div'),bar=el('i');row.className='bar';bar.style.width=(n/max*100)+'%';
   row.append(el('span',label),bar,el('b',n));box.append(row);
  }
  if(!values.size)box.append(el('span','No data'));
  return box;
 }));
}
function render(data){
 metrics(data.stats,data.groups);
 $('head').replaceChildren(...columns.map(([key,label])=>{
  const th=el('th');if(!key){th.textContent=label;return th;}
  const active=sort===key,btn=el('button',label+(active?(descending?' ↓':' ↑'):''));
  if(active)th.setAttribute('aria-sort',descending?'descending':'ascending');
  btn.onclick=()=>{descending=active?!descending:false;sort=key;load(1);};
  th.append(btn);return th;
 }));
 $('records').replaceChildren(...data.rows.map(row=>{
  const tr=el('tr');
  for(const [,label,prop] of columns){
   let value=prop?row[prop]:row.data[label];
   if(prop==='reused_from'&&value)value=files.find(f=>f.id===value)?.name||value;
   if(prop==='updated_at')value=new Date(value).toLocaleString();
   if(prop==='note')value=[...new Set([row.data['Result Note'],row.note].filter(Boolean))].join(' | ');
   const td=el('td',value||'—');td.title=value||'';tr.append(td);
  }
  return tr;
 }));
 const total=data.stats.total, pages=Math.max(1,Math.ceil(total/data.page_size));
 $('count').textContent=total.toLocaleString()+' records';
 $('page').textContent='Page '+page+' of '+pages;
 $('previous').disabled=page===1;$('next').disabled=page>=pages;
 $('export').disabled=!total;$('results').hidden=false;
 message(total?'':'No matching records.');
}
async function load(next=1,refresh=false){
 const current=++revision;
 applied=null;$('export').disabled=true;message('Loading…');
 try{
  if(refresh)await options();
  if(current!==revision)return;
  const body={...Object.fromEntries(new FormData(form)),files:[...selected],sort,descending,page:next};
  for(const key of ['island_below','district_below'])if(!body[key])delete body[key];
  const data=await(await request('/api/superadmin/data',body)).json();
  if(current!==revision)return;
  page=next;applied=body;render(data);
 }catch(e){if(current===revision){$('results').hidden=true;message(e.message,true);}}
}
form.oninput=e=>{if(e.target.name)changed();};
form.onsubmit=e=>{e.preventDefault();$('files').open=false;load();};
$('select').onclick=()=>{for(const f of visible())selected.add(f.id);renderFiles();changed();};
$('find').oninput=renderFiles;
$('clear').onclick=()=>{selected.clear();renderFiles();changed();};
$('reset').onclick=()=>{form.reset();selected.clear();sort='updated';descending=true;renderFiles();load();};
$('refresh').onclick=()=>load(1,true);
$('previous').onclick=()=>load(page-1);
$('next').onclick=()=>load(page+1);
$('cancel').onclick=()=>$('assign').close();
$('add').onsubmit=async e=>{
 e.preventDefault();
 const name=$('staff').value.trim();if(!name){$('staff').focus();return;}
 try{
  await request('/api/superadmin/files/'+target+'/staff',{name});
  $('assign').close();load(1,true);
 }catch(error){$('staff-error').textContent=error.message;}
};
$('export').onclick=async()=>{
 if(!applied)return;
 const body=applied;
 $('export').disabled=true;message('Preparing workbook…');
 try{
  const blob=await(await request('/api/superadmin/data/export',body)).blob();
  const url=URL.createObjectURL(blob),link=el('a');
  link.href=url;link.download='AL-results.xlsx';link.click();
  setTimeout(()=>URL.revokeObjectURL(url),30000);
  if(body===applied)message('Workbook downloaded.');
 }catch(error){if(body===applied)message(error.message,true);}
 finally{if(body===applied)$('export').disabled=false;}
};
$('logout').onclick=async()=>{try{await request('/api/session',null,'DELETE');location.replace('/');}catch(e){message(e.message,true);}};
window.addEventListener('pageshow',e=>{if(e.persisted)location.reload();});
load(1,true);

const worker=crypto.randomUUID();
function presence(leaving=false){
 return {worker_id:worker,page:'superadmin',visible:!document.hidden,leaving};
}
function pulse(){request('/api/presence',presence()).catch(()=>{});}
pulse();
setInterval(pulse,30000);
window.addEventListener('pagehide',()=>{
 navigator.sendBeacon('/api/presence',new Blob([JSON.stringify(presence(true))],{type:'application/json'}));
});

let view='results',historyPage=1,historyVersion=0;
function populateYears(){
 const years=[...new Set(files.map(f=>Number(f.exam_year)))].sort((a,b)=>b-a);
 const latest=years[0]||new Date().getFullYear();
 const starts=years.filter(y=>years.includes(y+1)||years.includes(y+2));
 if(!starts.length)starts.push(latest-1);
 $('first-year').replaceChildren(...starts.map(y=>new Option(y,y)));
 function endings(){
  const first=Number($('first-year').value);
  $('last-year').replaceChildren(...[first+1,first+2].map(y=>new Option(y,y)));
  if(years.includes(first+2))$('last-year').value=first+2;
 }
 $('first-year').onchange=endings;endings();
}
function drawActivity(headers,rows){
 $('activity-head').replaceChildren(...headers.map(key=>el('th',key)));
 $('activity-body').replaceChildren(...rows.map(values=>{
  const tr=el('tr');
  for(const v of values){
   const td=el('td');
   if(v instanceof Node)td.append(v);
   else{
    td.textContent=v==null||v===''?'—':String(v);td.title=td.textContent;
    if(v==='Improved')td.className='gain';
    if(v==='Declined')td.className='loss';
   }
   tr.append(td);
  }
  return tr;
 }));
}
function restoreButton(file){
 const button=el('button','Restore');
 button.onclick=async()=>{
  button.disabled=true;
  try{
   await request('/api/superadmin/files/'+file.id+'/restore',{});
   if(view==='bin')await showActivity(1);
   await load(1,true);
  }catch(e){$('activity-status').textContent=e.message;button.disabled=false;}
 };
 return button;
}
function comparisonBody(page){
 return {start:Number($('first-year').value),end:Number($('last-year').value),
         search:$('query').value,direction:$('direction').value,page};
}
async function showActivity(next){
 const current=++historyVersion;
 const msg=$('activity-status');
 msg.textContent='Loading…';drawActivity([],[]);
 $('prev-history').disabled=$('next-history').disabled=$('compare-download').disabled=true;
 try{
  let more=false;
  if(view==='compare'){
   const data=await(await request('/api/superadmin/compare',comparisonBody(next))).json();
   if(current!==historyVersion)return;
   const rows=data.rows.map(row=>row.map(v=>typeof v==='number'&&v>0?'+'+v:v));
   drawActivity(data.headers,rows);
   msg.textContent=['Improved','Declined','Unchanged','Conflict','Missing'].map(k=>k+' '+(data.counts[k]||0)).join(' · ')+' · Showing '+data.total;
   more=data.total>next*data.page_size;$('compare-download').disabled=!data.total;
  }else{
   const path='/api/superadmin/activity/'+view+'?page='+next+'&search='+encodeURIComponent($('query').value);
   const data=await(await request(path)).json();
   if(current!==historyVersion)return;
   more=data.more;msg.textContent=data.rows.length?'':'No matching records.';
   if(view==='bin')drawActivity(['File','Year','Records','Deleted',''],data.rows.map(r=>[r.name,r.exam_year,r.records,new Date(r.deleted_at).toLocaleString(),restoreButton(r)]));
   if(view==='audit')drawActivity(['Time','Role / session','Action','File','File ID','Details'],data.rows.map(r=>[new Date(r.occurred_at).toLocaleString(),r.actor,r.action,r.filename,r.file_id,r.detail]));
   if(view==='duplicates')drawActivity(['NIC','Year','Files','ICT grades','Reused','Source files'],data.rows.map(r=>[r.nic,r.exam_year,r.files,r.grades,r.reused,r.names]));
  }
  historyPage=next;$('activity-page').textContent='Page '+next;
  $('prev-history').disabled=next===1;$('next-history').disabled=!more;
 }catch(e){if(current===historyVersion)msg.textContent=e.message;}
}
for(const tab of $('views').children)tab.onclick=()=>{
 view=tab.dataset.view;historyVersion++;
 for(const t of $('views').children)t.classList.toggle('active',t===tab);
 $('history').hidden=view==='results';$('browse').hidden=view!=='results';
 if(view==='results')return;
 $('report-heading').textContent=tab.textContent;
 $('query').value='';$('direction').value='';
 $('compare-options').hidden=$('compare-download').hidden=view!=='compare';
 $('explain').textContent={
  compare:'ICT only. F → S → C → B → A. Each move is one step. Net compares the first and last selected years. Counts cover all changes matching the search.',
  duplicates:'Matching NICs in different files for the same exam year.',
  audit:'Times are shown in your local time zone.',
  bin:'Restoring a file brings back its records and staff assignments.'
 }[view];
 showActivity(1);
};
$('history-form').oninput=()=>{
 historyVersion++;drawActivity([],[]);$('activity-status').textContent='Apply to update results.';
 $('prev-history').disabled=$('next-history').disabled=$('compare-download').disabled=true;
};
$('history-form').onsubmit=e=>{e.preventDefault();showActivity(1);};
$('prev-history').onclick=()=>showActivity(historyPage-1);
$('next-history').onclick=()=>showActivity(historyPage+1);
$('compare-download').onclick=async()=>{
 const current=historyVersion;
 $('compare-download').disabled=true;
 try{
  const response=await request('/api/superadmin/compare?download=true',comparisonBody(1));
  const url=URL.createObjectURL(await response.blob()),link=el('a');
  link.href=url;link.download='ICT-comparison.xlsx';link.click();
  setTimeout(()=>URL.revokeObjectURL(url),30000);
 }catch(e){$('activity-status').textContent=e.message;}
 finally{if(current===historyVersion)$('compare-download').disabled=false;}
};
