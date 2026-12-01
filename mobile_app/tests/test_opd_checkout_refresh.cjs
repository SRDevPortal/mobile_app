const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
function harness(){
 const listeners=new Map(),timers=new Map();let timerId=0;
 const target=prefix=>({
  addEventListener:(event,handler)=>listeners.set(prefix+event,handler),
  removeEventListener:(event,handler)=>{if(listeners.get(prefix+event)===handler)listeners.delete(prefix+event);},
 });
 const document={hidden:false,...target('document:')},window=target('window:');
 const realtime={on:(event,handler)=>listeners.set('realtime:'+event,handler),off:(event,handler)=>{if(listeners.get('realtime:'+event)===handler)listeners.delete('realtime:'+event);}};
 const wrapper={on:(event,handler)=>listeners.set('dialog:'+event,handler),off:(event,handler)=>{if(listeners.get('dialog:'+event)===handler)listeners.delete('dialog:'+event);}};
 const context={mobile_app:{},document,window,frappe:{provide(){},utils:{escape_html:String},realtime},
  setInterval:(handler,delay)=>{assert.equal(delay,5000);timers.set(++timerId,handler);return timerId;},clearInterval:id=>timers.delete(id)};
 vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../public/js/opd_queue.js'),'utf8'),context);
 const portal=Object.create(context.mobile_app.OPDPortal.prototype);
 return {portal,document,listeners,timers,dialog:{$wrapper:wrapper},tick:()=>new Promise(resolve=>setImmediate(resolve))};
}
test('saved encounter events and returning to the tab refresh checkout',async()=>{
 const h=harness();let calls=0;const stop=h.portal.watchCheckout(h.dialog,async()=>{calls++;});
 const changed=h.listeners.get('realtime:mobile_app_data_changed');
 changed({doctype:'Patient'});await h.tick();assert.equal(calls,0);
 changed({doctype:'Patient Encounter'});await h.tick();assert.equal(calls,1);
 await h.listeners.get('window:focus')();assert.equal(calls,2);
 await h.listeners.get('document:visibilitychange')();assert.equal(calls,3);
 stop();assert.equal(h.listeners.size,0);assert.equal(h.timers.size,0);
});
test('polling works without realtime and skips hidden tabs',async()=>{
 const h=harness();let calls=0;const stop=h.portal.watchCheckout(h.dialog,async()=>{calls++;});
 const poll=[...h.timers.values()][0];await poll();assert.equal(calls,1);
 h.document.hidden=true;await poll();assert.equal(calls,1);
 h.document.hidden=false;await poll();assert.equal(calls,2);stop();
});
test('refresh events coalesce while a request is pending',async()=>{
 const h=harness();let resolve,calls=0;
 const stop=h.portal.watchCheckout(h.dialog,()=>{calls++;return new Promise(r=>resolve=r);});
 const poll=[...h.timers.values()][0],pending=poll();
 await poll();h.listeners.get('realtime:mobile_app_data_changed')({doctype:'Patient Encounter'});
 assert.equal(calls,1);resolve();await pending;stop();
});
test('closing the drawer releases timers and listeners',async()=>{
 const h=harness();let calls=0;h.portal.watchCheckout(h.dialog,async()=>{calls++;});
 const poll=[...h.timers.values()][0];
 h.listeners.get('dialog:hidden.bs.modal.opdCheckoutWatch')();
 await poll();assert.equal(calls,0);assert.equal(h.listeners.size,0);assert.equal(h.timers.size,0);
});
