import unittest
import builtins
from contextlib import nullcontext
from unittest.mock import Mock, patch

import frappe
import requests
from mobile_app import google_meet as google
from mobile_app import online_meet
from mobile_app.api import appointment_calendar as api
from mobile_app.tests import test_appointment_calendar as fixtures

LINK = 'https://meet.google.com/abc-defg-hij'


class TestOnlineMeetApproval(unittest.TestCase):
    tearDown = fixtures.TestAppointmentCalendar.tearDown

    def setUp(self):
        fixtures.TestAppointmentCalendar.setUp(self)
        frappe.local.appointment_calendar_doctors = {}
        frappe.local.appointment_calendar_identity_roster = None
        self.roles[self.doctor] = [api.ONLINE_DOCTOR_ROLE]
        frappe.get_doc({'doctype':'Healthcare Practitioner','name':self.doctor,'first_name':'Test Doctor',
            'practitioner_name':'Test Doctor','status':'Active','user_id':self.doctor,
            'custom_accept_online_appointments':1}).db_insert()
        frappe.db.set_value('Mobile App Appointment',self.name,'appointment_date',frappe.utils.today())
        self.provider = patch.object(online_meet,'ensure_meet_event',return_value={'meet_link':LINK,'event_id':'test-event'}).start()
        self.access = patch.object(online_meet,'configure_meeting_access').start()
        patch('mobile_app.consultation_settings.current',return_value=None).start()
        self.addCleanup(patch.stopall)

    def approve(self):
        return api.update_appointment('Mobile App Appointment',self.name,'approve','Pending')

    def test_approval_persists_and_returns_link(self):
        frappe.set_user(self.doctor)
        result=self.approve()
        self.assertEqual(result['status'],'Approved')
        self.assertEqual(result['meet_link'],LINK)
        self.assertEqual(frappe.db.get_value('Mobile App Appointment',self.name,'google_meet_link'),LINK)
        self.assertEqual(frappe.db.get_value('Mobile App Appointment',self.name,'google_calendar_event_id'),'test-event')
        self.provider.assert_called_once()
        with self.assertRaises(frappe.TimestampMismatchError): self.approve()
        self.provider.assert_called_once()

    def test_existing_link_is_reused(self):
        frappe.db.set_value('Mobile App Appointment',self.name,'google_meet_link',LINK)
        self.assertEqual(self.approve()['meet_link'],LINK)
        self.provider.assert_not_called()

    def test_normal_approval_sends_link_and_completes_without_recording_dependencies(self):
        from mobile_app import consultation_notifications as notifications
        settings=frappe._dict(enabled=1)
        config={'enabled':1,'channel':'Test WhatsApp','template_name':'online_consultation_approved',
                'language':'en','include_datetime':False}
        frappe.db.set_value('Mobile App Appointment',self.name,'mobile_number','919876543210')
        frappe.set_user(self.doctor)
        with patch('mobile_app.consultation_settings.current',return_value=settings), \
             patch.object(notifications,'_config',return_value=config), patch.object(notifications,'dispatch') as dispatch, \
             patch('wa_chat_hub.token_notifications.prepare',return_value=('test',{},'919876543210')), \
             patch('wa_chat_hub.token_notifications.send',return_value={'message':'test','provider_message_id':'test-id'}) as send, \
             patch.object(frappe.db,'commit'):
            approved=self.approve()
            self.assertEqual(approved['status'],'Approved')
            self.assertEqual(approved['whatsapp_notification']['status'],'Queued')
            self.assertNotIn('consultation_recording',approved)
            dispatch.assert_not_called()
            frappe.db.after_commit.run()
            key=api._key('Mobile App Appointment',self.name)
            dispatch.assert_called_once_with(key)
            notifications.deliver(key)
            notifications.deliver(key)
            self.assertEqual(notifications.summary(frappe._dict(name=key))['status'],'Sent')
            send.assert_called_once()
            self.assertIn(LINK,send.call_args.args[2])
            completed=api.update_appointment('Mobile App Appointment',self.name,'complete','Approved')
            self.assertEqual(completed['status'],'Completed')
            self.assertEqual(completed['completed_by'],self.doctor)

    def test_config_failure_keeps_pending(self):
        self.provider.side_effect=google.GoogleCalendarConfigError('Missing OAuth')
        with self.assertRaisesRegex(frappe.ValidationError,'not connected'): self.approve()
        self.assertFalse(api._workflow('Mobile App Appointment',self.name))
        self.assertFalse(frappe.db.get_value('Mobile App Appointment',self.name,'google_meet_link'))

    def test_network_failure_keeps_pending(self):
        self.provider.side_effect=requests.Timeout()
        with self.assertRaisesRegex(frappe.ValidationError,'still pending'): self.approve()
        self.assertEqual(api.get_appointment('Mobile App Appointment',self.name)['status'],'Pending')

    def test_direct_entry_failure_keeps_pending(self):
        self.access.side_effect=google.GoogleCalendarAPIError('Denied')
        with self.assertRaisesRegex(frappe.ValidationError,'direct entry'): self.approve()
        self.assertFalse(api._workflow('Mobile App Appointment',self.name))
        self.assertFalse(frappe.db.get_value('Mobile App Appointment',self.name,'google_meet_link'))

    def test_existing_link_still_requires_direct_entry(self):
        frappe.db.set_value('Mobile App Appointment',self.name,'google_meet_link',LINK)
        self.approve()
        self.access.assert_called_once_with(LINK)

    def test_invalid_google_response_keeps_pending(self):
        self.provider.return_value={'meet_link':'https://example.com/not-a-meeting'}
        with self.assertRaisesRegex(frappe.ValidationError,'valid Meet link'): self.approve()
        self.assertFalse(api._workflow('Mobile App Appointment',self.name))

    def test_unauthorized_doctor_never_contacts_google(self):
        self.roles[self.other]=[api.ONLINE_DOCTOR_ROLE]
        frappe.set_user(self.other)
        with self.assertRaises(frappe.PermissionError): self.approve()
        self.provider.assert_not_called()

    def test_opd_does_not_create_meeting(self):
        doc=frappe.get_doc('Mobile App Appointment',self.name)
        doc.is_online=0
        online_meet.ensure_approval_meeting(doc,api._context())
        self.provider.assert_not_called()

    def test_patient_encounter_approval_stores_event_and_link(self):
        name='meet-encounter-'+self.suffix
        frappe.get_doc({'doctype':'Patient Encounter','name':name,
            'sr_encounter_type':'Appointment','sr_encounter_place':'Online',
            'patient_name':'Meet Test','pe_appointment_date':frappe.utils.today(),
            'pe_appointment_time':'12:00:00','docstatus':0}).db_insert()
        original_import = builtins.__import__
        def without_clinic(module, *args, **kwargs):
            if module.startswith('clinic_appointments'):
                raise ModuleNotFoundError(module)
            return original_import(module, *args, **kwargs)
        with patch('builtins.__import__', side_effect=without_clinic):
            result=api.update_appointment('Patient Encounter',name,'approve','Pending')
        self.assertEqual(result['meet_link'],LINK)
        self.assertEqual(result['status'],'Approved')
        self.assertEqual(frappe.db.get_value('Patient Encounter',name,'google_calendar_event_id'),'test-event')

    def test_reschedule_updates_existing_meeting(self):
        self.approve()
        doc=frappe.get_doc('Mobile App Appointment',self.name)
        doc.appointment_date='2099-02-01'
        with patch.object(online_meet, 'update_meet_event') as update:
            online_meet.reschedule_meeting(doc)
        event, event_id=update.call_args.args
        self.assertEqual(event_id,'test-event')
        self.assertEqual(event.pe_appointment_date,'2099-02-01')
        self.assertEqual(event.google_meet_link,LINK)

    def test_pending_reschedule_does_not_create_meeting(self):
        with patch.object(online_meet, 'update_meet_event') as update:
            online_meet.reschedule_meeting(frappe.get_doc('Mobile App Appointment',self.name))
        update.assert_not_called()
        self.provider.assert_not_called()

    def test_reschedule_google_failure_is_not_reported_as_success(self):
        self.approve()
        with patch.object(online_meet, 'update_meet_event', side_effect=requests.Timeout()):
            with self.assertRaisesRegex(frappe.ValidationError, 'could not be rescheduled'):
                online_meet.reschedule_meeting(frappe.get_doc('Mobile App Appointment',self.name))

    def test_optional_clinic_link_sync_checks_reciprocal_encounter(self):
        doc=frappe._dict(name='encounter-a', encounter_reference='clinic-a',google_meet_link=LINK)
        with patch.object(frappe.db, 'exists', return_value=True), \
             patch.object(frappe.db, 'get_value', return_value='encounter-b'), \
             patch.object(frappe.db, 'set_value') as write:
            with self.assertRaises(frappe.ValidationError):
                online_meet._sync_linked_appointment(doc)
            write.assert_not_called()

    def test_optional_clinic_link_sync_without_clinic_doctype(self):
        doc=frappe._dict(name='encounter-a', encounter_reference='clinic-a',google_meet_link=LINK)
        with patch.object(frappe.db, 'exists', return_value=False), \
             patch.object(frappe.db, 'set_value') as write:
            online_meet._sync_linked_appointment(doc)
            write.assert_not_called()


class TestGoogleMeetingRequests(unittest.TestCase):
    def setUp(self):
        patch.object(google,'_consultation_settings',return_value=frappe._dict(google_account='clinic@example.com', access_type='OPEN', duration_minutes=30)).start()
        patch('mobile_app.google_consultation_oauth.current',return_value=None).start()
        self.event=frappe._dict(doctype='Patient Encounter',name='MEET-TEST',patient_name='Test',
            pe_appointment_date='2026-12-04',pe_appointment_time='12:30:00')
        self.token=patch.object(google,'_get_access_token',return_value='test-only').start()
        self.get=patch.object(google.requests,'get').start()
        self.post=patch.object(google.requests,'post').start()
        self.update=patch.object(google.requests,'patch').start()
        patch.object(google.time,'sleep').start()
        self.addCleanup(patch.stopall)

    def response(self,code,payload=None):
        return Mock(status_code=code,ok=200<=code<300,json=lambda:payload or {})

    def test_creates_conference_without_invitations(self):
        self.get.return_value=self.response(404)
        self.post.return_value=self.response(200,{'id':'generated','hangoutLink':LINK})
        self.assertEqual(google.ensure_meet_event(self.event)['meet_link'],LINK)
        args=self.post.call_args.kwargs
        self.assertEqual(args['params'],{'conferenceDataVersion':1,'sendUpdates':'none'})
        self.assertNotIn('attendees',args['json'])
        self.assertEqual(args['json']['id'],args['json']['conferenceData']['createRequest']['requestId'])

    def test_retry_recovers_same_event_without_duplicate(self):
        self.get.return_value=self.response(200,{'hangoutLink':LINK})
        first=google.ensure_meet_event(self.event)
        second=google.ensure_meet_event(self.event)
        self.assertEqual(first,second)
        self.assertEqual(self.get.call_args_list[0].args,self.get.call_args_list[1].args)
        self.post.assert_not_called()

    def test_pending_conference_is_polled(self):
        pending={'id':'generated','conferenceData':{'createRequest':{'status':{'statusCode':'pending'}}}}
        self.get.side_effect=[self.response(404),self.response(200,{'id':'generated','hangoutLink':LINK})]
        self.post.return_value=self.response(200,pending)
        self.assertEqual(google.ensure_meet_event(self.event)['meet_link'],LINK)
        self.assertEqual(self.get.call_count,2)

    def test_recording_event_reserves_calendar_without_calendar_created_meet(self):
        self.get.return_value = self.response(404)
        self.post.return_value = self.response(200, {'id': 'reserved'})
        with patch.object(google, '_attach_recording_space', return_value={'hangoutLink': LINK}) as attach:
            self.assertEqual(google.ensure_meet_event(self.event, managed_recording=True)['meet_link'], LINK)
        self.assertNotIn('conferenceData', self.post.call_args.kwargs['json'])
        self.assertEqual(self.post.call_args.kwargs['params']['sendUpdates'], 'none')
        attach.assert_called_once()

    def test_recording_mode_never_replaces_existing_shared_link(self):
        self.get.return_value = self.response(200, {'hangoutLink': LINK})
        with patch.object(google, '_attach_recording_space') as attach:
            self.assertEqual(google.ensure_meet_event(self.event, managed_recording=True)['meet_link'], LINK)
        attach.assert_not_called()
        self.post.assert_not_called()

    def test_recording_mode_does_not_replace_pending_calendar_conference(self):
        self.get.return_value = self.response(200, {'conferenceData': {'createRequest': {'status': {'statusCode': 'pending'}}}})
        with patch.object(google, '_attach_recording_space') as attach:
            with self.assertRaises(google.GoogleCalendarAPIError):
                google.ensure_meet_event(self.event, managed_recording=True)
        attach.assert_not_called()

    def test_recording_attachment_retry_reuses_created_space(self):
        from mobile_app import meeting_recordings as recordings
        cached = {}
        cache = Mock()
        cache.lock.return_value = nullcontext()
        cache.get_value.side_effect = cached.get
        cache.set_value.side_effect = lambda key, value, **kw: cached.update({key: value})
        cache.delete_value.side_effect = lambda key: cached.pop(key, None)
        event = {'extendedProperties': {'private': {'patient_encounter': self.event.name}}}
        space = {'name': 'spaces/test', 'meetingUri': LINK}
        with patch.object(frappe, 'cache', cache), patch.object(recordings, '_request',
                side_effect=[event, space, requests.Timeout(), event, {'hangoutLink': LINK}]) as request:
            with self.assertRaises(requests.Timeout):
                google._attach_recording_space(event, 'calendar-event-url', 'test-token', 'owner', 'event')
            self.assertTrue(cached)
            self.assertEqual(google._attach_recording_space(event, 'calendar-event-url', 'test-token', 'owner', 'event')['hangoutLink'], LINK)
        self.assertEqual([c.args[0] for c in request.call_args_list], ['GET', 'POST', 'PATCH', 'GET', 'PATCH'])
        self.assertFalse(cached)
        sent = request.call_args.kwargs
        self.assertEqual(sent['params']['sendUpdates'], 'none')
        self.assertNotIn('createRequest', sent['json']['conferenceData'])
        self.assertEqual(sent['json']['extendedProperties']['private']['patient_encounter'], self.event.name)

    def test_attachment_recovers_success_after_response_timeout(self):
        from mobile_app import meeting_recordings as recordings
        cache = Mock()
        cache.lock.return_value = nullcontext()
        with patch.object(frappe, 'cache', cache), patch.object(recordings, '_request',
                return_value={'hangoutLink': LINK}) as request:
            self.assertEqual(google._attach_recording_space({}, 'url', 'token', 'owner', 'event')['hangoutLink'], LINK)
        request.assert_called_once_with('GET', 'url', 'token')
        cache.get_value.assert_not_called()

    def test_cancelled_reservation_does_not_create_space(self):
        from mobile_app import meeting_recordings as recordings
        cache = Mock()
        cache.lock.return_value = nullcontext()
        with patch.object(frappe, 'cache', cache), patch.object(recordings, '_request',
                return_value={'status': 'cancelled'}) as request:
            with self.assertRaises(google.GoogleCalendarAPIError):
                google._attach_recording_space({}, 'url', 'token', 'owner', 'event')
        self.assertEqual(request.call_count, 1)

    def test_conflict_recovers_existing_meeting(self):
        self.get.side_effect=[self.response(404),self.response(200,{'hangoutLink':LINK})]
        self.post.return_value=self.response(409)
        self.assertEqual(google.ensure_meet_event(self.event)['meet_link'],LINK)

    def test_pending_timeout_does_not_create_another_event(self):
        self.get.return_value=self.response(200,{'conferenceData':{'createRequest':{'status':{'statusCode':'pending'}}}})
        with self.assertRaises(google.GoogleCalendarAPIError): google.ensure_meet_event(self.event)
        self.assertEqual(self.get.call_count,4)
        self.post.assert_not_called()

    def test_rescheduling_keeps_existing_conference(self):
        self.update.return_value=self.response(200,{'hangoutLink':LINK})
        google.update_meet_event(self.event,'existing')
        self.assertNotIn('conferenceData',self.update.call_args.kwargs['json'])

    def test_enables_and_verifies_open_access(self):
        self.get.return_value=self.response(200,{'name':'spaces/real-id','config':{'accessType':'TRUSTED'}})
        self.update.return_value=self.response(200,{'config':{'accessType':'OPEN'}})
        with patch.dict(frappe.conf,google_meet_access_type='OPEN'):
            google.configure_meeting_access(LINK)
        self.assertEqual(self.update.call_args.args[0],'https://meet.googleapis.com/v2/spaces/real-id')
        self.assertEqual(self.update.call_args.kwargs['params'],{'updateMask':'config.accessType'})

    def test_already_open_does_not_patch(self):
        self.get.return_value=self.response(200,{'name':'spaces/real-id','config':{'accessType':'OPEN'}})
        with patch.dict(frappe.conf,google_meet_access_type='OPEN'):
            google.configure_meeting_access(LINK)
        self.update.assert_not_called()

    def test_open_access_requires_google_permission(self):
        self.get.return_value=self.response(403)
        with patch.dict(frappe.conf,google_meet_access_type='OPEN'):
            with self.assertRaises(google.GoogleCalendarAPIError): google.configure_meeting_access(LINK)

    def test_google_must_confirm_open_access(self):
        self.get.return_value=self.response(200,{'name':'spaces/real-id','config':{'accessType':'TRUSTED'}})
        self.update.return_value=self.response(200,{'config':{'accessType':'TRUSTED'}})
        with patch.dict(frappe.conf,google_meet_access_type='OPEN'):
            with self.assertRaises(google.GoogleCalendarAPIError): google.configure_meeting_access(LINK)

    def test_shared_oauth_includes_meet_settings_scope(self):
        from urllib.parse import parse_qs, urlsplit
        from mobile_app.google_consultation_oauth import authorize_access, MEET_SCOPE
        calendar=Mock(name='Shared',enable=1)
        calendar.name='Shared'
        calendar.validate.return_value=Mock(client_id='test-client')
        with patch.dict(frappe.conf,host_name='https://example.invalid',google_calendar_connection='Shared',google_meet_access_type='OPEN',google_calendar_id='sriaasindia@gmail.com'):
            with patch.object(frappe,'get_doc',return_value=calendar), patch.object(frappe.cache,'set_value'):
                result=authorize_access('Shared',True)
                calendar.check_permission.assert_called_once_with('write')
        params=parse_qs(urlsplit(result['url']).query)
        self.assertIn(MEET_SCOPE,params['scope'][0].split())
        self.assertEqual(params['redirect_uri'],['https://example.invalid/api/method/mobile_app.google_consultation_oauth.callback'])
        self.assertEqual(params['login_hint'],['sriaasindia@gmail.com'])
        self.assertTrue(params['state'][0])

    def test_oauth_rejects_expired_state_before_network(self):
        from mobile_app.google_consultation_oauth import callback
        with patch.object(frappe.cache,'get_value',return_value=None):
            with self.assertRaises(frappe.PermissionError): callback(state='expired',code='test')
        self.post.assert_not_called()

    def test_oauth_checks_owner_and_scope_before_saving(self):
        from mobile_app.google_consultation_oauth import callback, MEET_SCOPE, CALENDAR_SCOPE
        pending={'user':frappe.session.user,'calendar':'Shared','redirect_uri':'https://example.invalid/callback',
                 'scopes':[CALENDAR_SCOPE,MEET_SCOPE],'owner':'sriaasindia@gmail.com'}
        calendar=Mock()
        calendar.name='Shared'
        self.post.return_value=self.response(200,{'refresh_token':'test-refresh','access_token':'test-access','scope':CALENDAR_SCOPE})
        with patch.object(frappe.cache,'get_value',return_value=pending), patch.object(frappe.cache,'delete_value'), patch.object(frappe,'get_doc',return_value=calendar):
            with self.assertRaisesRegex(frappe.ValidationError,'all requested Calendar and Meet'): callback(state='state',code='code')
            self.post.return_value=self.response(200,{'refresh_token':'test-refresh','access_token':'test-access','scope':CALENDAR_SCOPE+' '+MEET_SCOPE})
            self.get.return_value=self.response(200,{'id':'other@example.invalid'})
            with self.assertRaisesRegex(frappe.ValidationError,'configured shared Google account'): callback(state='state',code='code')
        calendar.save.assert_not_called()

    def test_oauth_get_callback_commits_authorization(self):
        from mobile_app.google_consultation_oauth import callback, MEET_SCOPE, CALENDAR_SCOPE, CALENDAR_METADATA_SCOPE
        scopes=[CALENDAR_SCOPE,CALENDAR_METADATA_SCOPE,MEET_SCOPE]
        pending={'user':frappe.session.user,'calendar':'Shared','redirect_uri':'https://example.invalid/callback',
                 'scopes':scopes,'owner':'sriaasindia@gmail.com'}
        calendar=Mock()
        calendar.name='Shared'
        self.post.return_value=self.response(200,{'refresh_token':'test-refresh','access_token':'test-access','scope':' '.join(scopes)})
        self.get.return_value=self.response(200,{'id':'sriaasindia@gmail.com'})
        with patch.object(frappe.cache,'get_value',return_value=pending), patch.object(frappe.cache,'delete_value'), \
             patch.object(frappe,'get_doc',return_value=calendar), patch.object(frappe.db,'commit') as commit, \
             patch.dict(frappe.local.response,clear=True):
            callback(state='state',code='code')
            calendar.save.assert_called_once()
            commit.assert_called_once()
            self.assertEqual(calendar.refresh_token,'test-refresh')
            self.assertEqual(calendar.google_calendar_id,'sriaasindia@gmail.com')
            self.assertEqual(frappe.local.response['location'],'/app/google-calendar/Shared')
