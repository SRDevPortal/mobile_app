const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), vm = require('node:vm'), path = require('node:path');
function harness(eligible, roles=['Appointment Receptionist']) {
    let html='', handler, prompt, confirmations=0; const mutations=[];
    const detail={html(value){html=value;},on(event,selector,fn){handler=fn;}};
    const wrapper={addClass(){},find(){return {html(){}};}};
    const visit={name:'visit',patient:'patient',patient_name:'Test',token:'001',status:'Active',
        stage_index:0,revision:3,can_revert_checkin:eligible,stages:[{stage:'Vitals',state:'Waiting',room:'room'}]};
    const context={mobile_app:{},$:node=>({attr:()=>node.action}),frappe:{
        provide(){},utils:{escape_html:String,icon:()=>''},user_roles:roles,model:{can_create:()=>false},
        xcall:async()=>({visit,patient:{fields:[]}}),confirm(message,yes){confirmations++;yes();},
        prompt(fields,callback,title,label){prompt={fields,callback,title,label};},
        ui:{Dialog:class {constructor(){this.$wrapper=wrapper;this.fields_dict={detail:{$wrapper:detail}};}show(){}hide(){}}}
    }};
    vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../public/js/opd_queue.js'),'utf8'),context);
    const portal=Object.create(context.mobile_app.OPDPortal.prototype);
    Object.assign(portal,{clinic:'branch',data:{reception:true,rooms:[]},mutate:async(method,args)=>mutations.push({method,args})});
    return {portal,get html(){return html;},click:()=>handler({currentTarget:{action:'revert_checkin'}}),
        get prompt(){return prompt;},get confirmations(){return confirmations;},mutations};
}
test('unused visit offers reversal with confirmation, reason and revision',async()=>{
    const h=harness(true);await h.portal.manageVisit('visit');
    assert(h.html.includes('data-opd="revert_checkin"'));
    await h.click();assert.equal(h.confirmations,1);
    assert(h.prompt.fields.find(f=>f.fieldname==='reason'&&f.reqd));
    assert.equal(h.prompt.title,'Revert check-in');
    await h.prompt.callback({reason:'Not arrived'});
    assert.equal(h.mutations[0].method,'visit_action');
    assert.equal(h.mutations[0].args.action,'revert_checkin');
    assert.equal(h.mutations[0].args.expected_version,3);
});
test('ineligible visits and non-reception operators do not show reversal',async()=>{
    for(const h of [harness(false),harness(true,['Physician'])]){
        await h.portal.manageVisit('visit');assert(!h.html.includes('data-opd="revert_checkin"'));
    }
});
