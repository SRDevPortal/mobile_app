const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const context={mobile_app:{},frappe:{provide(){},utils:{escape_html:String}}};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../public/js/opd_queue.js'),'utf8'),context);
const portal=Object.create(context.mobile_app.OPDPortal.prototype);
const visit=(state,status='Active')=>({encounter:'ENC-1',status,stage_index:0,stages:[{state}]});
test('waiting, called, not ready and on hold patients cannot open encounter',()=>{
 for(const state of ['Waiting','Called','Not Ready','On Hold']){
  const result=portal.encounterButtonState(visit(state));
  assert.equal(result.enabled,false,state);assert.match(result.reason,/The patient has not arrived yet/);
 }
});
test('arrived and started patient can open the encounter',()=>{
 const result=portal.encounterButtonState(visit('In Progress'));
 assert.equal(result.enabled,true);assert.equal(result.encounter,'ENC-1');
});
test('completed previous stage does not unlock a waiting current stage',()=>{
 const patient=visit('Completed');patient.stages.push({state:'Waiting'});patient.stage_index=1;
 assert.equal(portal.encounterButtonState(patient).enabled,false);
 patient.stages[1].state='In Progress';assert.equal(portal.encounterButtonState(patient).enabled,true);
});
test('completed route remains accessible for review',()=>{
 assert.equal(portal.encounterButtonState(visit('Completed','Completed')).enabled,true);
 assert.equal(portal.encounterButtonState(visit('In Progress','Withdrawn')).enabled,false);
});
test('missing encounter or stage stays disabled and direct encounter source resolves',()=>{
 const patient=visit('In Progress');delete patient.encounter;
 assert.equal(portal.encounterButtonState(patient).enabled,false);
 patient.source_doctype='Patient Encounter';patient.source_name='ENC-2';
 assert.equal(portal.encounterButtonState(patient).enabled,true);
 assert.equal(portal.encounterButtonState(patient).encounter,'ENC-2');
 patient.stages=[];assert.equal(portal.encounterButtonState(patient).enabled,false);
});
