import unittest
from unittest.mock import patch

import frappe
from mobile_app import consultation_notifications as notifications
from mobile_app.api import appointment_calendar as api
from mobile_app.tests import test_appointment_calendar as fixtures

LINK = 'https://meet.google.com/abc-defg-hij'


class TestConsultationNotifications(unittest.TestCase):
    tearDown = fixtures.TestAppointmentCalendar.tearDown

    def setUp(self):
        fixtures.TestAppointmentCalendar.setUp(self)
        frappe.get_doc({'doctype':'Healthcare Practitioner','name':self.doctor,'first_name':'Test Doctor',
            'practitioner_name':'Test Doctor','status':'Active','user_id':self.doctor,
            'custom_accept_online_appointments':1}).db_insert()
        self.config = {'enabled': 1, 'channel': 'Test WhatsApp',
                       'template_name': 'online_consultation_approved', 'language': 'en'}
        config = patch.dict(frappe.conf, online_consultation_whatsapp=self.config)
        config.start(); self.addCleanup(config.stop)
        self.dispatch = patch.object(notifications, 'dispatch').start()
        self.addCleanup(patch.stopall)
        patch('mobile_app.consultation_settings.current',return_value=None).start()
        frappe.db.set_value('Mobile App Appointment', self.name, {
            'appointment_date': frappe.utils.today(), 'mobile_number': '919876543210',
            'google_meet_link': LINK, 'doctor_name': 'Dr. Test Doctor'})
        self.doc = frappe.get_doc('Mobile App Appointment', self.name)
        self.state = frappe.get_doc({'doctype': api.WORKFLOW,
            'appointment_key': api._key(self.doc.doctype,self.name),
            'reference_doctype': self.doc.doctype, 'reference_name': self.name,
            'workflow_status': 'Approved'}).insert(ignore_permissions=True)

    def record(self):
        return frappe.get_doc(notifications.DT, self.state.name)

    def test_status_endpoint_enforces_appointment_access(self):
        notifications.queue_approval(self.doc,self.state)
        self.assertEqual(api.get_whatsapp_status(self.doc.doctype,self.name)['status'],'Queued')
        self.roles[self.other]=['Mobile App Doctor']
        frappe.set_user(self.other)
        with self.assertRaises(frappe.PermissionError):api.get_whatsapp_status(self.doc.doctype,self.name)

    def test_status_reads_delivery_receipts_without_scheduler_or_resend(self):
        notifications.queue_approval(self.doc,self.state)
        frappe.db.set_value(notifications.DT,self.state.name,{'status':'Sent','chat_message':'test-receipt'})
        original=frappe.db.get_value
        for receipt in ('Sent','Delivered','Read','Failed'):
            def value(doctype,*args,**kwargs):
                return receipt if doctype=='Chat Message' else original(doctype,*args,**kwargs)
            with patch.object(frappe.db,'get_value',side_effect=value):
                result=api.get_whatsapp_status(self.doc.doctype,self.name)
            self.assertEqual(result['status'],receipt)
            if receipt=='Failed':self.assertTrue(result['last_error'])
        self.assertEqual(self.record().status,'Sent')
        self.dispatch.assert_not_called()

    def test_own_doctor_completes_online_without_check_in(self):
        frappe.set_user(self.doctor)
        result = api.get_appointment(self.doc.doctype, self.name)
        self.assertIn('complete', result['actions'])
        self.assertNotIn('check_in', result['actions'])
        with self.assertRaises(frappe.PermissionError):
            api.update_appointment(self.doc.doctype, self.name, 'check_in', 'Approved')
        result = api.update_appointment(self.doc.doctype, self.name, 'complete', 'Approved')
        self.assertEqual(result['status'], 'Completed')
        self.assertEqual(result['completed_by'], self.doctor)
        self.assertTrue(result['completed_at'])
        self.assertFalse(result['checked_in_at'])

    def test_legacy_checked_in_online_can_still_complete(self):
        frappe.db.set_value(api.WORKFLOW,self.state.name,'workflow_status','Checked In')
        frappe.set_user(self.doctor)
        self.assertEqual(api.update_appointment(self.doc.doctype,self.name,'complete','Checked In')['status'],'Completed')

    def test_opd_retains_check_in_and_cannot_complete_directly(self):
        self.doc.is_online=0
        actions=api._actions(self.doc,self.state,api._context())
        self.assertIn('check_in',actions)
        self.assertNotIn('complete',actions)

    def sent_record(self):
        notifications.queue_approval(self.doc,self.state)
        frappe.db.set_value(notifications.DT,self.state.name,{'status':'Sent','attempts':1,'chat_message':'previous-message'})
        frappe.db.after_commit.reset()

    def test_explicit_resend_queues_once_and_preserves_link(self):
        self.sent_record()
        frappe.set_user(self.doctor)
        result=api.resend_consultation_whatsapp(self.doc.doctype,self.name,1)
        self.assertEqual(result['status'],'Queued')
        self.assertEqual(result['attempts'],1)
        self.assertIsNone(result['sent_at'])
        self.assertEqual(frappe.parse_json(self.record().payload)['values'][-1],LINK)
        self.dispatch.assert_not_called()
        with self.assertRaises(frappe.ValidationError):
            api.resend_consultation_whatsapp(self.doc.doctype,self.name,1)
        frappe.db.after_commit.run()
        self.dispatch.assert_called_once_with(self.state.name)

    def test_resend_denied_for_other_doctor_and_closed_appointment(self):
        self.sent_record()
        self.roles[self.other]=[api.ONLINE_DOCTOR_ROLE]
        frappe.set_user(self.other)
        with self.assertRaises(frappe.PermissionError):
            api.resend_consultation_whatsapp(self.doc.doctype,self.name,1)
        frappe.set_user(self.doctor)
        for status in ('Completed','Cancelled','Pending'):
            frappe.db.set_value(api.WORKFLOW,self.state.name,'workflow_status',status)
            with self.assertRaises(frappe.PermissionError):
                api.resend_consultation_whatsapp(self.doc.doctype,self.name,1)
        self.dispatch.assert_not_called()

    def test_resend_rejects_stale_attempts_and_uncertain_delivery(self):
        self.sent_record()
        with self.assertRaises(frappe.TimestampMismatchError):
            api.resend_consultation_whatsapp(self.doc.doctype,self.name,0)
        for status in ('Queued','Sending','Unknown'):
            frappe.db.set_value(notifications.DT,self.state.name,'status',status)
            with self.assertRaises(frappe.ValidationError):
                api.resend_consultation_whatsapp(self.doc.doctype,self.name,1)
        self.dispatch.assert_not_called()

    def test_sent_time_comes_from_message_and_is_cleared_on_resend(self):
        self.sent_record()
        original=frappe.db.get_value
        def value(doctype,name,field,*args,**kwargs):
            if doctype=='Chat Message':
                return '2026-12-04 12:15:00' if field=='creation' else 'Sent'
            return original(doctype,name,field,*args,**kwargs)
        with patch.object(frappe.db,'get_value',side_effect=value):
            self.assertEqual(notifications.summary(self.state)['sent_at'],'2026-12-04 12:15:00')
        result=api.resend_consultation_whatsapp(self.doc.doctype,self.name,1)
        self.assertIsNone(result['sent_at'])

    def test_disabled_configuration_does_not_requeue(self):
        self.sent_record()
        self.config['enabled']=0
        with self.assertRaises(frappe.ValidationError):
            api.resend_consultation_whatsapp(self.doc.doctype,self.name,1)
        self.assertEqual(self.record().status,'Sent')
        self.dispatch.assert_not_called()

    def test_resend_worker_sends_once_using_mock_provider(self):
        self.sent_record()
        api.resend_consultation_whatsapp(self.doc.doctype,self.name,1)
        with patch('wa_chat_hub.token_notifications.prepare',return_value=('test',{},'919876543210')), \
             patch('wa_chat_hub.token_notifications.send',return_value={'message':'new-test','provider_message_id':'new-test-id'}) as send, \
             patch.object(frappe.db,'commit'):
            notifications.deliver(self.state.name)
            notifications.deliver(self.state.name)
        self.assertEqual(self.record().status,'Sent')
        self.assertEqual(self.record().attempts,2)
        send.assert_called_once()

    def test_selected_template_overrides_obsolete_format_setting(self):
        settings=frappe._dict(enabled=1,whatsapp_enabled=1,whatsapp_channel='Test WhatsApp',
            whatsapp_template='online_consultation_approved',whatsapp_language='en',
            whatsapp_include_datetime=1)
        row=frappe._dict(template_name='online_consultation_approved',language_code='en',body_variable_count=3)
        account=frappe._dict(interakt_template_catalog=[row])
        with patch('mobile_app.consultation_settings.current',return_value=settings), \
             patch.object(frappe.db,'exists',return_value=True),patch.object(frappe,'get_doc',return_value=account):
            self.assertFalse(notifications._config()['include_datetime'])
            row.body_variable_count=5
            settings.whatsapp_include_datetime=0
            self.assertTrue(notifications._config()['include_datetime'])

    def test_queue_is_durable_unique_and_waits_for_commit(self):
        notifications.queue_approval(self.doc,self.state)
        notifications.queue_approval(self.doc,self.state)
        self.assertEqual(frappe.db.count(notifications.DT, {'appointment_key':self.state.name}),1)
        self.assertEqual(self.record().status,'Queued')
        self.dispatch.assert_not_called()
        values=frappe.parse_json(self.record().payload)['values']
        self.assertEqual(len(values),5)
        self.assertEqual(values[1],'Test Doctor')
        self.assertEqual(values[4],LINK)
        frappe.db.after_commit.run()
        self.dispatch.assert_called_once_with(self.state.name)

    def test_rollback_does_not_dispatch(self):
        notifications.queue_approval(self.doc,self.state)
        frappe.db.rollback()
        frappe.db.after_commit.run()
        self.dispatch.assert_not_called()

    def test_disabled_is_visible_as_skipped(self):
        self.config['enabled']=0
        notifications.queue_approval(self.doc,self.state)
        self.assertEqual(notifications.summary(self.state)['status'],'Skipped')
        self.dispatch.assert_not_called()

    def test_missing_phone_skips(self):
        self.doc.mobile_number=None
        notifications.queue_approval(self.doc,self.state)
        self.assertEqual(self.record().status,'Skipped')

    def test_duplicate_worker_sends_once(self):
        notifications.queue_approval(self.doc,self.state)
        with patch('wa_chat_hub.token_notifications.prepare',return_value=('test',{},'919876543210')), \
             patch('wa_chat_hub.token_notifications.send',return_value={'message':'test','provider_message_id':'test-id'}) as send, \
             patch.object(frappe.db,'commit'):
            notifications.deliver(self.state.name)
            notifications.deliver(self.state.name)
        self.assertEqual(self.record().status,'Sent')
        send.assert_called_once()

    def test_three_variable_template_queues_and_delivers_correct_link(self):
        self.config['include_datetime']=0
        notifications.queue_approval(self.doc,self.state)
        values=frappe.parse_json(self.record().payload)['values']
        self.assertEqual(values,[self.doc.patient_name or 'Patient','Test Doctor',LINK])
        with patch('wa_chat_hub.token_notifications.prepare',return_value=('test',{},'919876543210')) as prepare, \
             patch('wa_chat_hub.token_notifications.send',return_value={'message':'test','provider_message_id':'test-id'}) as send, \
             patch.object(frappe.db,'commit'):
            notifications.deliver(self.state.name)
        self.assertEqual(prepare.call_args.args[5],values)
        self.assertEqual(send.call_args.args[2],'Online consultation confirmed: '+LINK)
        self.assertEqual(self.record().status,'Sent')

    def test_changed_template_format_prevents_queued_delivery(self):
        notifications.queue_approval(self.doc,self.state)
        self.config['include_datetime']=0
        with patch('wa_chat_hub.token_notifications.prepare') as prepare, patch.object(frappe.db,'commit'):
            notifications.deliver(self.state.name)
        self.assertEqual(self.record().status,'Skipped')
        prepare.assert_not_called()

    def test_cancelled_appointment_never_sends(self):
        notifications.queue_approval(self.doc,self.state)
        frappe.db.set_value(api.WORKFLOW,self.state.name,'workflow_status','Cancelled')
        with patch('wa_chat_hub.token_notifications.prepare') as prepare, patch.object(frappe.db,'commit'):
            notifications.deliver(self.state.name)
        self.assertEqual(self.record().status,'Skipped')
        prepare.assert_not_called()

    def test_uncertain_delivery_never_auto_retries(self):
        notifications.queue_approval(self.doc,self.state)
        with patch('wa_chat_hub.token_notifications.prepare',return_value=('test',{},'919876543210')), \
             patch('wa_chat_hub.token_notifications.send',side_effect=TimeoutError()) as send, \
             patch.object(frappe,'log_error'), patch.object(frappe.db,'commit'):
            notifications.deliver(self.state.name)
            notifications.deliver(self.state.name)
        self.assertEqual(self.record().status,'Unknown')
        send.assert_called_once()
