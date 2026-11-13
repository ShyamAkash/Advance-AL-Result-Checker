'use strict';
const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const norm=value=>String(value||'').replace(/[\s-]+/g,'').toUpperCase();
function setValue(element,value){element.value=value;element.dispatchEvent(new Event('input',{bubbles:true}));element.dispatchEvent(new Event('change',{bubbles:true}));}
async function prepare(nic,year){
  let selects;
  for(let n=0;n<25;n++){selects=[...document.querySelectorAll('select')];if(selects.some(s=>[...s.options].some(o=>o.value==='al')))break;await pause(200);}
  const exam=selects.find(s=>[...s.options].some(o=>o.value==='al'));
  if(!exam)throw new Error('The official results form is not ready.');
  setValue(exam,'al');
  let years;
  for(let n=0;n<25;n++){years=[...document.querySelectorAll('select')].find(s=>[...s.options].some(o=>o.textContent.trim()===year));if(years)break;await pause(200);}
  if(!years)throw new Error('The official page does not offer this exam year.');
  setValue(years,[...years.options].find(o=>o.textContent.trim()===year).value);
  const type=[...document.querySelectorAll('select')].find(s=>[...s.options].some(o=>o.value==='nic'));
  if(!type)throw new Error('NIC search is not available.');
  setValue(type,'nic');await pause(100);
  const input=document.querySelector('input[placeholder*="NIC" i]');
  if(!input)throw new Error('NIC input was not found.');
  setValue(input,nic);input.focus();input.scrollIntoView({block:'center'});
  return {prepared:true};
}
chrome.runtime.onMessage.addListener((message,sender,sendResponse)=>{
  if(sender.id!==chrome.runtime.id)return;
  if(message.action==='prepare'){prepare(message.nic,message.year).then(result=>sendResponse(result)).catch(error=>sendResponse({error:error.message}));return true;}
  if(message.action==='read'){
    const input=document.querySelector('input[placeholder*="NIC" i]');
    const nic=norm(input?.value);
    if(nic!==message.nic){sendResponse({error:'The official form has a different NIC. Prepare the current student again.'});return;}
    const token=document.querySelector('textarea[name="h-captcha-response"]')?.value||document.querySelector('input[name="h-captcha-response"]')?.value;
    if(!token){sendResponse({error:'Complete the CAPTCHA on the official page, without clicking Submit, then return here.'});return;}
    sendResponse({nic,token});
  }
});
