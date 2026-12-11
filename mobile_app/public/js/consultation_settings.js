frappe.provide('mobile_app');

mobile_app.openConsultationSettings = async function () {
    const api = 'mobile_app.consultation_settings';
    const esc = value => frappe.utils.escape_html(String(value || ''));
    let saved = await frappe.xcall(`${api}.get_settings`);
    let busy = false;
    const dialog = new frappe.ui.Dialog({
        title: 'Online Consultation Settings', size: 'large',
        fields: [
            {fieldname:'status',fieldtype:'HTML'},
            {fieldname:'workflow_help',fieldtype:'HTML'},
            {fieldname:'enabled',fieldtype:'Check',label:'Enable Google Meet'},
            {fieldname:'google_section',fieldtype:'Section Break',label:'Google account for this site'},
            {fieldname:'google_account',fieldtype:'Data',label:'Google account email',description:'Authorize the account that will own this site’s consultation meetings.'},
            {fieldname:'public_url',fieldtype:'Data',label:'Public site URL',description:'Use the HTTPS address patients and staff use, without a trailing path.'},
            {fieldname:'callback_url',fieldtype:'Data',label:'Google authorized redirect URI',read_only:1},
            {fieldname:'setup',fieldtype:'HTML',options:'<p>In <a href="https://console.cloud.google.com/apis/credentials" target="_blank" rel="noopener noreferrer">Google Cloud</a>, enable <strong>Google Calendar API</strong> and <strong>Google Meet REST API</strong>. Create a <strong>Web application</strong> OAuth client and add the redirect URI above. Enter that client’s credentials below, then connect Google.</p>'},
            {fieldname:'client_id',fieldtype:'Data',label:'Google OAuth Client ID'},
            {fieldname:'client_secret',fieldtype:'Password',label:'Google OAuth Client Secret',description:'Enter the Client Secret from your Google Cloud OAuth client.'},
            {fieldname:'show_secret',fieldtype:'Button',label:'Show saved secret',click:()=>toggleSecret()},
            {fieldname:'access_type',fieldtype:'Select',label:'Meeting access',options:'OPEN\nTRUSTED',description:'OPEN: anyone with the link can enter. TRUSTED: uninvited guests need admission; doctors using another account may need the organizer present.'},
            {fieldname:'duration_minutes',fieldtype:'Int',label:'Meeting duration (minutes)'},
            {fieldname:'connect_google',fieldtype:'Button',label:'Save and connect Google',click:()=>connect()},
            {fieldname:'check_google',fieldtype:'Button',label:'Check saved connection',click:()=>check()},
            {fieldname:'disconnect_google',fieldtype:'Button',label:'Disconnect Google from this site',click:()=>disconnect()},
            {fieldname:'recording_section',fieldtype:'Section Break',label:'Meeting recording'},
            {fieldname:'recording_enabled',fieldtype:'Check',label:'Enable automatic meeting recording'},
            {fieldname:'doctor_google_join',fieldtype:'Check',label:'Require verified doctor co-host before approval',description:'In Doctors, a profile editor saves and verifies the Google co-host email. The Google email can differ from the clinic login. Verification enables approval; recording tests are optional. Approval configures co-host access and automatic recording.'},
            {fieldname:'recording_help',fieldtype:'HTML',options:'<p>Automatic recording requires an eligible Google subscription and a host/co-host to join on web. With doctor verification enabled, each doctor must use their saved, verified Google email in desktop Chrome. Changing the email resets readiness. A Google sign-in alone does not prove that recording works: the doctor-only test must generate a video first. Google notifies participants. Generated videos are preserved in the configured Drive folder and linked to the appointment.</p>'},
            {fieldname:'recording_folder_id',fieldtype:'Data',label:'Google Drive folder ID',description:'Optional: paste the ID after /folders/ in your Drive folder URL. Leave blank to keep recordings in the organizer’s Google Meet folder. Files remain private under Google Drive access rules.'},
            {fieldname:'create_recording_folder',fieldtype:'Button',label:'Create recording folder in Google Drive',click:()=>createFolder()},
            {fieldname:'recording_auto_complete',fieldtype:'Check',label:'Complete appointment after meeting ends and recording is checked',description:'Completes after the recording is saved, or when Google reports no recording and the verified doctor co-host did not join. The missing-recording reason remains visible.'},
            {fieldname:'recording_grace_seconds',fieldtype:'Int',label:'Wait after meeting ends (seconds)',description:'Default 120 seconds allows reconnection. Completion waits for the latest meeting to end, its recordings to be saved to the configured destination, and two distinct participants to have overlapped. Their identities are not verified as doctor and patient. Clinical records are not submitted.'},
            {fieldname:'test_recording',fieldtype:'Button',label:'Save and test recording capability',click:()=>testRecording()},
            {fieldname:'recording_result',fieldtype:'HTML'},
            {fieldname:'recording_sync_status',fieldtype:'HTML'},
            {fieldname:'whatsapp_section',fieldtype:'Section Break',label:'Patient WhatsApp message'},
            {fieldname:'whatsapp_enabled',fieldtype:'Check',label:'Send WhatsApp after approval'},
            {fieldname:'whatsapp_channel',fieldtype:'Select',label:'WhatsApp account',options:['',...saved.channels].join('\n')},
            {fieldname:'whatsapp_template',fieldtype:'Data',label:'Approved template name'},
            {fieldname:'whatsapp_language',fieldtype:'Data',label:'Template language code'},
            {fieldname:'templates',fieldtype:'Button',label:'Choose approved template',click:()=>chooseTemplate()},
            {fieldname:'template_help',fieldtype:'HTML',options:'<p>Message fields follow the selected template automatically: <strong>patient, doctor and Meet link</strong>, with <strong>date and time</strong> included when the template uses them. No header variables or dynamic buttons are supplied. Manage provider approval and chat availability in the WhatsApp account settings.</p>'},
        ],
        primary_action_label:'Save settings',
        primary_action:()=>run(async()=>{await save();frappe.show_alert({message:'Online consultation settings saved',indicator:'green'});}),
    });
    function status() {
        dialog.fields_dict.recording_sync_status.$wrapper.html(`<p><small>Recording sync: ${saved.recording_sync_last_run?'worker last seen '+esc(saved.recording_sync_last_run):saved.scheduler_enabled?'scheduled with the site scheduler':'site scheduler is off; configure the dedicated recording sync task on this server.'}</small></p>`);
        dialog.fields_dict.status.$wrapper.html(`<p><strong>Site:</strong> ${esc(saved.site)}</p><p role="status"><strong>Google:</strong> ${saved.connected?'Connected as '+esc(saved.authorized_account):'Not connected'}</p>`);
        dialog.fields_dict.workflow_help.$wrapper.html(`<p>Approve an appointment to generate its Google Meet link${Number(saved.whatsapp_enabled)?' and queue the patient WhatsApp message':''}. ${Number(saved.recording_auto_complete)?'The appointment completes after the consultation ends and its recording is saved.':'After the consultation, the doctor clicks <strong>Complete</strong>.'}</p>`);
    }
    function callback() {
        const base = (dialog.get_value('public_url') || '').replace(/\/+$/,'');
        dialog.set_value('callback_url',base?base+'/api/method/mobile_app.google_consultation_oauth.callback':'');
    }
    async function load() {
        const values = {...saved};
        delete values.client_secret;
        await dialog.set_values(values);
        await dialog.set_value('client_secret',saved.has_client_secret?'********':'');
        dialog.fields_dict.client_secret.$input.attr('type','password');
        dialog.set_df_property('show_secret','label',saved.has_client_secret?'Show saved secret':'Show secret');
        status(); callback();
    }
    async function run(fn) {
        if(busy) return;
        busy=true;
        dialog.get_primary_btn().prop('disabled',true);
        try {return await fn();} finally {busy=false;dialog.get_primary_btn().prop('disabled',false);}
    }
    async function save() {
        const values={};
        for(const key of ['enabled','public_url','google_account','client_id','client_secret','access_type','duration_minutes','whatsapp_enabled','whatsapp_channel','whatsapp_template','whatsapp_language','recording_enabled','doctor_google_join','recording_folder_id','recording_auto_complete','recording_grace_seconds']) values[key]=dialog.get_value(key);
        saved=await frappe.xcall(`${api}.save_settings`,{values,expected_revision:saved.revision});
        await load();
    }
    function toggleSecret() {return run(async()=>{
        const input=dialog.fields_dict.client_secret.$input;
        if(input.attr('type')==='text') {
            input.attr('type','password');
            dialog.set_df_property('show_secret','label','Show secret');
            return;
        }
        const value=dialog.get_value('client_secret');
        if(saved.has_client_secret && (!value || value==='********')) {
            const result=await frappe.xcall(`${api}.reveal_client_secret`,{expected_revision:saved.revision});
            await dialog.set_value('client_secret',result.client_secret);
        }
        input.attr('type','text');
        dialog.set_df_property('show_secret','label','Hide secret');
    });}
    function connect() {
        // Open synchronously so browser popup blocking does not lose the consent page.
        if(busy)return;
        const popup=window.open('about:blank','_blank');
        if(popup)popup.opener=null;
        return run(async()=>{
            try {await save();const result=await frappe.xcall(`${api}.connect`);if(popup)popup.location.href=result.url;else window.location.href=result.url;}
            catch(error){if(popup)popup.close();throw error;}
        });
    }
    function check() {return run(async()=>{
        const result=await frappe.xcall(`${api}.check_connection`);
        frappe.msgprint('Google connection verified for '+esc(result.account));
    });}
    function createFolder() {return run(async()=>{
        await save();
        const folder=await frappe.xcall('mobile_app.meeting_recordings.create_recording_folder',{expected_revision:saved.revision});
        await dialog.set_value('recording_folder_id',folder.id);
        await save();
        frappe.show_alert({message:'Recording folder saved: '+folder.name,indicator:'green'});
    });}
    function testRecording() {return run(async()=>{
        await save();
        const wrapper=dialog.fields_dict.recording_result.$wrapper;
        wrapper.text('Testing an empty meeting. No patient invitations are sent.');
        try {
            const result=await frappe.xcall('mobile_app.meeting_recordings.test_capability');
            wrapper.html(`<p class="text-success"><strong>${esc(result.account)}</strong>: ${esc(result.message)}</p>`);
        } catch(error) {
            wrapper.text('Recording test did not pass. Check the error message, Google account and permissions.');
            throw error;
        }
    });}
    function disconnect() {
        frappe.confirm('Disconnect Google for this site? Existing meeting links remain; new approvals will need Google to be connected again.',()=>run(async()=>{
            saved=await frappe.xcall(`${api}.disconnect`,{expected_revision:saved.revision});await load();
        }));
    }
    function chooseTemplate() {return run(async()=>{
        const channel=dialog.get_value('whatsapp_channel');
        if(!channel)return frappe.msgprint('Select a WhatsApp account first.');
        const rows=await frappe.xcall(`${api}.templates`,{channel});
        if(!rows.length)return frappe.msgprint('No enabled three- or five-variable templates found. Refresh and enable the template in this WhatsApp account first.');
        frappe.prompt({fieldname:'choice',fieldtype:'Select',label:'Approved template',reqd:1,options:rows.map(r=>`${r.name} (${r.language})`).join('\n')},values=>{
            const row=rows.find(r=>`${r.name} (${r.language})`===values.choice);
            dialog.set_value('whatsapp_template',row.name);dialog.set_value('whatsapp_language',row.language);
        },'Choose consultation template');
    });}
    dialog.fields_dict.recording_enabled.df.onchange=()=>{if(!dialog.get_value('recording_enabled'))dialog.set_value('recording_auto_complete',0);};
    dialog.fields_dict.public_url.df.onchange=callback;
    dialog.fields_dict.client_secret.disable_password_checks();
    dialog.fields_dict.client_secret.toggle_password.hide();
    dialog.$wrapper.on('hidden.bs.modal',()=>{
        dialog.set_value('client_secret',saved.has_client_secret?'********':'');
        dialog.fields_dict.client_secret.$input.attr('type','password');
    });
    dialog.show();await load();
};
