'use strict';
const OFFICIAL='https://www.doenets.lk/examresults';
const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function handle(message,sender){
  const {dashboardOrigin}=await chrome.storage.local.get('dashboardOrigin');
  if(!dashboardOrigin||!sender.url||new URL(sender.url).origin!==dashboardOrigin)throw new Error('Pair this workspace URL in the Chrome helper popup first.');
  if(message.action==='status')return {connected:true};
  if(!['prepare','read'].includes(message.action))throw new Error('Unsupported helper action.');
  const nic=String(message.payload?.nic||'');
  if(!/^(?:[0-9]{12}|[0-9]{9}[VX])$/.test(nic))throw new Error('Invalid NIC.');
  const current=await chrome.storage.session.get('officialTabId');
  let tab;
  try{if(current.officialTabId)tab=await chrome.tabs.get(current.officialTabId);}catch{}
  if(message.action==='prepare'){
    if(tab&&['doenets.lk','www.doenets.lk'].includes(new URL(tab.url).hostname)){await chrome.tabs.update(tab.id,{url:OFFICIAL,active:true});await chrome.tabs.reload(tab.id);}else tab=await chrome.tabs.create({url:OFFICIAL,active:true});
    await chrome.storage.session.set({officialTabId:tab.id});
    for(let attempt=0;attempt<40;attempt++){
      await delay(400);
      if((await chrome.tabs.get(tab.id)).status!=='complete')continue;
      let result;
      try {result=await chrome.tabs.sendMessage(tab.id,{action:'prepare',nic,year:String(message.payload.year)});}catch(error){if(attempt===39)throw new Error('Could not prepare the official page. Check that it loaded, then retry.');continue;}
      if(result?.error)throw new Error(result.error);
      return result;
    }
  }
  if(!tab)throw new Error('Prepare the official page first.');
  const result=await chrome.tabs.sendMessage(tab.id,{action:'read',nic});
  if(result?.error)throw new Error(result.error);
  return result;
}
chrome.runtime.onMessage.addListener((message,sender,sendResponse)=>{if(message?.source!=='ict-results-bridge')return;handle(message,sender).then(result=>sendResponse({result})).catch(error=>sendResponse({error:error.message}));return true;});
