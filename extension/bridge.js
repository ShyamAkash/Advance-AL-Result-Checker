'use strict';
window.addEventListener('message',event=>{
  if(event.source!==window||event.origin!==location.origin||event.data?.source!=='ict-results-dashboard')return;
  const {id,action,payload}=event.data;
  if(typeof id!=='string'||!['status','prepare','read'].includes(action))return;
  chrome.runtime.sendMessage({source:'ict-results-bridge',action,payload},response=>{
    const error=chrome.runtime.lastError?.message;
    window.postMessage({source:'ict-results-helper',id,...(error?{error}:response)},location.origin);
  });
});
