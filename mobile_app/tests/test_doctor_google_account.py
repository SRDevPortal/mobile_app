import unittest
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch, Mock
from types import SimpleNamespace

import frappe
from mobile_app import doctor_google_account as accounts
from mobile_app import consultation_join as join
from mobile_app import online_meet, meeting_recordings as recordings
from mobile_app.api import appointment_calendar as calendar
from mobile_app.tests.test_meeting_recordings import TestMeetingRecordings as Fixtures


class TestDoctorGoogleAccount(unittest.TestCase):
    def setUp(self):
        Fixtures.setUp(self)
        self.roles[self.doctor] = ['Appointment Manager']
        self.practitioner = 'google-doctor-' + self.suffix
        frappe.get_doc({'doctype': 'Healthcare Practitioner', 'name': self.practitioner,
            'first_name': 'Google Test', 'practitioner_name': 'Google Test', 'status': 'Active',
            'user_id': self.doctor, 'custom_accept_online_appointments': 1}).db_insert()
        calendar._doctor.return_value = (self.practitioner, 'Google Test', self.doctor)
        self.settings.doctor_google_join = 1
        self.settings.public_url = 'https://clinic.example.com'
        self.settings.authorized_scopes += ' ' + join.MEMBER_SCOPE
        self.settings.get_password = lambda *args, **kwargs: 'test-only'
        self.extra = [patch('mobile_app.api.doctor_directory._practitioner',
            side_effect=lambda name: frappe.get_doc('Healthcare Practitioner', name)),
            patch.object(join, '_session_key', return_value='doctor-session'),
            patch.object(join.oauth, 'current', return_value=self.settings),
            patch.object(frappe.db, 'commit')]
        for item in self.extra:
            item.start()
        self.states = []
        accounts.save_email(self.practitioner, 'doctor@gmail.com', '')

    def tearDown(self):
        for state in self.states:
            frappe.cache.delete_value('consultation_profile_oauth:' + state)
        for item in reversed(self.extra):
            item.stop()
        Fixtures.tearDown(self)

    def begin(self, user=None, appointment_settings=None):
        frappe.set_user(user or self.doctor)
        result = accounts.verify(self.practitioner, accounts.status(self.practitioner)['revision'], appointment_settings=appointment_settings)
        params = parse_qs(urlsplit(result['url']).query)
        self.states.append(params['state'][0])
        return params

    def test_profile_verification_behind_proxy_keeps_session_binding(self):
        with patch.object(frappe.local, 'request', SimpleNamespace(host='backend:8000',headers={'Origin':'https://clinic.example.com'}), create=True):
            params=self.begin()
        self.assertEqual(params['redirect_uri'], ['https://clinic.example.com'+join.settings_api.CALLBACK])
        pending=frappe.cache.get_value('consultation_profile_oauth:'+params['state'][0])
        self.assertEqual(pending['session'],'doctor-session')
        self.assertEqual(pending['email'],'doctor@gmail.com')
        self.assertIn('code_challenge',params)

    def test_profile_verification_rejects_other_browser_origin(self):
        with patch.object(frappe.local, 'request', SimpleNamespace(host='clinic.example.com',headers={'Origin':'https://other.example.com'}), create=True):
            with self.assertRaisesRegex(frappe.ValidationError,'same browser session'):
                self.begin()

    def verify(self):
        params = self.begin()
        with patch.object(join, '_identity', return_value=('doctor@gmail.com', 'doctor-subject')):
            accounts._finish(params['state'][0], 'one-time-code')

    def ready(self):
        self.verify()

    def appointment_draft(self):
        doc = frappe.get_doc('Healthcare Practitioner', self.practitioner)
        return {'doctor_modified': str(doc.modified), 'opd_enabled': 1, 'online_enabled': 1,
                'op_consulting_charge': '250', 'online_consulting_charge': '500'}

    def test_verified_callback_saves_appointment_settings_without_prior_online_save(self):
        frappe.db.set_value('Healthcare Practitioner', self.practitioner, 'custom_accept_online_appointments', 0)
        state = self.begin(appointment_settings=self.appointment_draft())['state'][0]
        self.assertFalse(frappe.db.get_value('Healthcare Practitioner', self.practitioner, 'custom_accept_online_appointments'))
        with patch.object(join, '_identity', return_value=('doctor@gmail.com', 'doctor-subject')):
            self.assertIn('saved automatically', accounts._finish(state, 'code'))
        result = accounts.status(self.practitioner)
        self.assertTrue(result['ready'])
        self.assertTrue(result['appointment_settings']['accepts_online_appointments'])
        self.assertEqual(result['appointment_settings']['online_consulting_charge'], 500)

    def test_cancelled_verification_does_not_save_appointment_settings(self):
        frappe.db.set_value('Healthcare Practitioner', self.practitioner, 'custom_accept_online_appointments', 0)
        state = self.begin(appointment_settings=self.appointment_draft())['state'][0]
        with self.assertRaises(frappe.ValidationError):
            accounts._finish(state, error='access_denied')
        self.assertFalse(frappe.db.get_value('Healthcare Practitioner', self.practitioner, 'custom_accept_online_appointments'))

    def test_wrong_identity_does_not_save_settings(self):
        state = self.begin(appointment_settings=self.appointment_draft())['state'][0]
        before = frappe.get_doc('Healthcare Practitioner', self.practitioner).modified
        with patch.object(join, '_identity', return_value=('wrong@gmail.com', 'wrong')):
            with self.assertRaises(frappe.ValidationError):
                accounts._finish(state, 'code')
        self.assertEqual(frappe.get_doc('Healthcare Practitioner', self.practitioner).modified, before)

    def test_callback_does_not_overwrite_concurrent_doctor_change(self):
        state = self.begin(appointment_settings=self.appointment_draft())['state'][0]
        frappe.db.set_value('Healthcare Practitioner', self.practitioner, 'custom_online_consulting_charge', 900)
        with patch.object(join, '_identity', return_value=('doctor@gmail.com', 'doctor-subject')):
            with self.assertRaises(frappe.TimestampMismatchError):
                accounts._finish(state, 'code')
        self.assertEqual(frappe.db.get_value('Healthcare Practitioner', self.practitioner, 'custom_online_consulting_charge'), 900)
        self.assertFalse(accounts.status(self.practitioner)['verified'])

    def test_invalid_price_does_not_verify_or_save_settings(self):
        draft = self.appointment_draft(); draft['online_consulting_charge'] = '-1'
        state = self.begin(appointment_settings=draft)['state'][0]
        with patch.object(join, '_identity', return_value=('doctor@gmail.com', 'doctor-subject')):
            with self.assertRaises(frappe.ValidationError):
                accounts._finish(state, 'code')
        self.assertFalse(accounts.status(self.practitioner)['verified'])

    def test_google_verification_enables_approval_without_recording_test(self):
        params = self.begin()
        self.assertEqual(set(params['scope'][0].split()), {'openid', 'email'})
        self.assertEqual(params['code_challenge_method'], ['S256'])
        self.assertEqual(params['login_hint'], ['doctor@gmail.com'])
        with patch.object(join, '_identity', return_value=('doctor@gmail.com', 'doctor-subject')):
            accounts._finish(params['state'][0], 'code')
        state = accounts.status(self.practitioner)
        self.assertTrue(state['verified'])
        self.assertTrue(state['ready'])
        self.assertEqual(state['state'], 'Ready for approval')
        self.assertIsNone(state['tested_at'])

    def test_editor_can_verify_google_email_without_linked_clinic_user(self):
        frappe.db.set_value('Healthcare Practitioner', self.practitioner, 'user_id', None)
        state = self.begin('Administrator')['state'][0]
        with patch.object(join, '_identity', return_value=('doctor@gmail.com', 'doctor-subject')):
            accounts._finish(state, 'code')
        self.assertTrue(accounts.status(self.practitioner)['verified'])
        self.assertTrue(accounts.status(self.practitioner)['can_verify'])
        self.assertEqual(accounts._row(self.practitioner).verified_user, 'Administrator')

    def test_verification_requires_profile_write_permission(self):
        from frappe.model.document import Document
        with patch.object(Document, 'check_permission', side_effect=frappe.PermissionError):
            with self.assertRaises(frappe.PermissionError):
                self.begin()

    def test_callback_rechecks_profile_write_permission(self):
        from frappe.model.document import Document
        state = self.begin()['state'][0]
        with patch.object(Document, 'check_permission', side_effect=frappe.PermissionError), \
             patch.object(join, '_identity') as identity:
            with self.assertRaises(frappe.PermissionError):
                accounts._finish(state, 'code')
        identity.assert_not_called()

    def test_callback_cannot_switch_clinic_user(self):
        state = self.begin('Administrator')['state'][0]
        frappe.set_user(self.doctor)
        with self.assertRaises(frappe.PermissionError):
            accounts._finish(state, 'code')

    def test_wrong_google_email_is_rejected_and_state_consumed(self):
        state = self.begin()['state'][0]
        with patch.object(join, '_identity', return_value=('other@gmail.com', 'other-subject')):
            with self.assertRaises(frappe.ValidationError):
                accounts._finish(state, 'code')
        self.assertFalse(accounts.status(self.practitioner)['verified'])
        with self.assertRaises(frappe.PermissionError):
            accounts._finish(state, 'code')

    def test_callback_bound_to_session(self):
        state = self.begin()['state'][0]
        with patch.object(join, '_session_key', return_value='another-session'), \
             patch.object(join, '_identity') as identity:
            with self.assertRaises(frappe.PermissionError):
                accounts._finish(state, 'code')
        identity.assert_not_called()

    def test_email_edit_resets_all_readiness(self):
        self.ready()
        frappe.set_user('Administrator')
        state = accounts.status(self.practitioner)
        changed = accounts.save_email(self.practitioner, 'changed@gmail.com', state['revision'])
        self.assertFalse(changed['verified'])
        self.assertFalse(changed['ready'])
        with self.assertRaises(frappe.TimestampMismatchError):
            accounts.save_email(self.practitioner, 'stale@gmail.com', state['revision'])

    def test_email_changed_during_oauth_rejects_callback(self):
        state = self.begin()['state'][0]
        frappe.set_user('Administrator')
        accounts.save_email(self.practitioner, 'changed@gmail.com',
            accounts.status(self.practitioner)['revision'])
        frappe.set_user(self.doctor)
        with patch.object(join, '_identity') as identity:
            with self.assertRaises(frappe.ValidationError):
                accounts._finish(state, 'code')
        identity.assert_not_called()
        self.assertFalse(accounts.status(self.practitioner)['verified'])

    def test_disabling_online_availability_blocks_ready_doctor(self):
        self.ready()
        frappe.db.set_value('Healthcare Practitioner', self.practitioner,
            'custom_accept_online_appointments', 0)
        self.assertFalse(accounts.status(self.practitioner)['ready'])
        with self.assertRaises(frappe.ValidationError):
            accounts.require_approval(self.doc)

    def test_owner_change_invalidates_but_clinic_user_change_preserves_readiness(self):
        self.ready()
        self.assertTrue(accounts.status(self.practitioner)['ready'])
        self.settings.google_account = 'another@example.com'
        self.assertFalse(accounts.status(self.practitioner)['ready'])
        self.settings.google_account = 'owner@example.com'
        frappe.db.set_value('Healthcare Practitioner', self.practitioner, 'user_id', self.other)
        self.assertTrue(accounts.status(self.practitioner)['ready'])

    def test_unverified_approval_blocked_before_google_or_whatsapp(self):
        frappe.db.set_value(calendar.WORKFLOW, self.key, 'workflow_status', 'Pending')
        with patch.object(online_meet, 'ensure_meet_event') as create, \
             patch('mobile_app.consultation_notifications.queue_approval') as queue:
            with self.assertRaises(frappe.PermissionError):
                calendar.update_appointment(self.doc.doctype, self.name, 'approve', 'Pending')
            with self.assertRaises(frappe.ValidationError):
                online_meet.ensure_approval_meeting(self.doc, calendar._context())
        create.assert_not_called()
        queue.assert_not_called()
        self.assertEqual(calendar._workflow(self.doc.doctype, self.name).workflow_status, 'Pending')

    def test_failed_cohost_assignment_does_not_approve_or_queue(self):
        self.ready()
        frappe.set_user('Administrator')
        frappe.db.set_value(calendar.WORKFLOW, self.key, 'workflow_status', 'Pending')
        with patch.object(online_meet, 'configure_meeting_access'), \
             patch.object(join, '_enable_host_management'), \
             patch.object(join, '_cohost', side_effect=recordings.GoogleCalendarAPIError('Not applied')), \
             patch('mobile_app.consultation_notifications.queue_approval') as queue:
            with self.assertRaises(frappe.ValidationError):
                calendar.update_appointment(self.doc.doctype, self.name, 'approve', 'Pending')
        queue.assert_not_called()
        self.assertEqual(calendar._workflow(self.doc.doctype, self.name).workflow_status, 'Pending')

    def test_approval_assigns_only_saved_verified_email_then_queues(self):
        self.ready()
        frappe.set_user('Administrator')
        frappe.db.set_value(calendar.WORKFLOW, self.key, 'workflow_status', 'Pending')
        order = []
        with patch.object(online_meet, 'configure_meeting_access'), \
             patch.object(join, '_enable_host_management'), \
             patch.object(join, '_cohost', side_effect=lambda *args: order.append(('cohost', args[1]))), \
             patch('mobile_app.consultation_notifications.queue_approval', side_effect=lambda *args: order.append(('message', None))):
            result = calendar.update_appointment(self.doc.doctype, self.name, 'approve', 'Pending')
        self.assertEqual(result['status'], 'Approved')
        self.assertEqual(order, [('cohost', 'doctor@gmail.com'), ('message', None)])

    def test_new_approval_uses_api_created_room_for_verified_doctor(self):
        self.ready()
        frappe.set_user('Administrator')
        self.doc.google_meet_link = None
        with patch.object(online_meet, 'ensure_meet_event',
                return_value={'meet_link': self.link, 'event_id': 'recording-event'}) as create, \
             patch.object(online_meet, 'configure_meeting_access'), \
             patch.object(join, '_enable_host_management'), patch.object(join, '_cohost') as cohost:
            online_meet.ensure_approval_meeting(self.doc, calendar._context())
        self.assertTrue(create.call_args.kwargs['managed_recording'])
        self.assertEqual(cohost.call_args.args[1], 'doctor@gmail.com')

    def test_start_test_is_idempotent_and_sends_no_invites(self):
        self.verify()
        # A permitted editor can run a test verified by a different clinic user.
        frappe.set_user('Administrator')
        with patch.object(accounts, 'ensure_meet_event', return_value={'meet_link': self.link}) as request, \
             patch.object(join, '_enable_host_management'), patch.object(join, '_cohost'):
            first = accounts.start_test(self.practitioner)
            second = accounts.start_test(self.practitioner)
        self.assertEqual(first, second)
        self.assertEqual(request.call_count, 1)
        self.assertTrue(request.call_args.kwargs['managed_recording'])
        self.assertEqual(request.call_args.args[0].doctype, accounts.DT)

    def check_result(self, people, videos):
        self.verify()
        frappe.db.set_value(accounts.DT, self.practitioner, {'test_space': 'spaces/test',
            'test_meet_link': self.link, 'test_started_at': datetime.now(timezone.utc).isoformat()})
        config = {'name': 'spaces/test', 'config': {'moderation': 'ON',
            'artifactConfig': {'recordingConfig': {'autoRecordingGeneration': 'ON'}}}}
        def pages(url, key, *args, **kwargs):
            return {'members': [{'email': 'doctor@gmail.com', 'role': 'COHOST'}],
                'conferenceRecords': [{'name': 'conferenceRecords/test'}],
                'participants': people, 'recordings': videos}[key]
        with patch.object(recordings, '_space', return_value=config), \
             patch.object(recordings, '_pages', side_effect=pages), \
             patch.object(recordings, '_preserve') as preserve:
            result = accounts.check_test(self.practitioner)
        return result, preserve

    def test_api_cohost_alone_never_marks_recording_test_passed(self):
        result, preserve = self.check_result([{'signedinUser': {'user': 'users/doctor-subject'}}], [])
        self.assertTrue(result['ready'])
        self.assertIsNone(result['tested_at'])
        preserve.assert_not_called()

    def test_owner_joining_does_not_make_doctor_test_pass(self):
        result, preserve = self.check_result([{'signedinUser': {'user': 'users/doctor-subject'}},
            {'signedinUser': {'user': 'users/owner'}}], [{'state': 'FILE_GENERATED'}])
        self.assertTrue(result['ready'])
        self.assertIsNone(result['tested_at'])
        preserve.assert_not_called()

    def test_pending_file_does_not_pass_recording_test(self):
        result, preserve = self.check_result([{'signedinUser': {'user': 'users/doctor-subject'}}], [{'state': 'STARTED'}])
        self.assertTrue(result['ready'])
        self.assertIsNone(result['tested_at'])
        preserve.assert_not_called()

    def test_generated_doctor_only_recording_marks_test_passed(self):
        result, preserve = self.check_result([{'signedinUser': {'user': 'users/doctor-subject'}}], [{'state': 'FILE_GENERATED'}])
        self.assertTrue(result['ready'])
        self.assertIsNotNone(result['tested_at'])
        preserve.assert_called_once()
