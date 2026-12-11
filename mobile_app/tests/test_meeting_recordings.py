import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch, Mock

import frappe
from mobile_app import meeting_recordings as recordings
from mobile_app import consultation_settings as settings
from mobile_app import google_consultation_oauth as oauth
from mobile_app.api import appointment_calendar as calendar
from mobile_app.tests import test_appointment_calendar as fixtures


class TestMeetingRecordings(unittest.TestCase):
    def setUp(self):
        fixtures.TestAppointmentCalendar.setUp(self)
        self.settings = frappe._dict(enabled=1, recording_enabled=1,
            google_account='owner@example.com', authorized_account='owner@example.com',
            client_id='client', authorized_client_id='client', recording_auto_complete=1,
            recording_grace_seconds=120, recording_folder_id='',
            authorized_scopes=' '.join(recordings.required_scopes({})))
        self.settings.as_dict = lambda: dict(self.settings)
        self.link = 'https://meet.google.com/abc-defg-hij'
        self.key = calendar._key('Mobile App Appointment', self.name)
        frappe.db.set_value('Mobile App Appointment', self.name, {
            'appointment_date': frappe.utils.today(), 'google_meet_link': self.link})
        self.doc = frappe.get_doc('Mobile App Appointment', self.name)
        frappe.get_doc({'doctype': calendar.WORKFLOW, 'appointment_key': self.key,
            'reference_doctype': self.doc.doctype, 'reference_name': self.name,
            'workflow_status': 'Approved', 'assigned_agent': self.agent}).insert(ignore_permissions=True)
        self.patches = [patch.object(settings, 'current', return_value=self.settings),
            patch.object(settings, 'connected', return_value=True),
            patch.object(recordings, '_token', return_value='token'),
            patch.object(recordings, '_space', return_value={'name': 'spaces/test'}),
            patch.object(recordings, '_enable'),
            patch.object(calendar, '_doctor', return_value=('Doctor A', 'Doctor A', self.doctor))]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        fixtures.TestAppointmentCalendar.tearDown(self)

    def prepare(self):
        recordings.prepare_recording(self.doc, self.link)
        return frappe.get_doc(recordings.DT, self.key)

    def test_disabled_does_not_touch_google(self):
        self.settings.recording_enabled = 0
        recordings.prepare_recording(self.doc, self.link)
        recordings._token.assert_not_called()
        self.assertFalse(frappe.db.exists(recordings.DT, self.key))

    def test_recording_needs_no_doctor_or_patient_email_and_no_member_calls(self):
        with patch.object(recordings, '_request') as request:
            meeting = self.prepare()
            self.assertEqual(meeting.google_account, self.settings.google_account)
            request.assert_not_called()
        recordings._enable.assert_called_with('spaces/test', 'token')

    def test_approval_is_idempotent_and_uses_site_account(self):
        first = self.prepare()
        self.prepare()
        self.assertEqual(frappe.db.count(recordings.DT, {'name': self.key}), 1)
        self.assertEqual(first.google_account, 'owner@example.com')
        recordings._enable.assert_called_with('spaces/test', 'token')
        self.assertEqual(first.tracking_since, frappe.get_doc(recordings.DT, self.key).tracking_since)

    def test_google_failure_does_not_create_tracking_record(self):
        recordings._enable.side_effect = recordings.GoogleCalendarAPIError('Recording unavailable')
        with self.assertRaisesRegex(frappe.ValidationError, 'Recording unavailable'):
            self.prepare()
        self.assertFalse(frappe.db.exists(recordings.DT, self.key))

    def test_real_approval_path_returns_recording_status(self):
        frappe.db.set_value(calendar.WORKFLOW, self.key, 'workflow_status', 'Pending')
        with patch('mobile_app.online_meet.configure_meeting_access'):
            result = calendar.update_appointment(self.doc.doctype, self.name, 'approve', 'Pending')
        self.assertEqual(result['status'], 'Approved')
        self.assertEqual(result['consultation_recording']['status'], 'Waiting for meeting')
        self.assertEqual(result['consultation_recording']['recordings'], [])
        self.assertEqual(result['meet_link'], self.link)

    def test_another_agent_cannot_read_or_refresh(self):
        self.prepare()
        frappe.set_user(self.other)
        with self.assertRaises(frappe.PermissionError):
            calendar.get_appointment(self.doc.doctype, self.name)
        with self.assertRaises(frappe.PermissionError):
            recordings.refresh_recording(self.doc.doctype, self.name)

    def test_changed_account_does_not_touch_recording(self):
        self.prepare()
        self.settings.google_account = 'another@example.com'
        recordings.sync_one(self.key)
        self.assertIn('different Google connection', frappe.get_doc(recordings.DT, self.key).last_error)

    def test_recordings_and_completion_wait_for_google_and_are_idempotent(self):
        self.prepare()
        now = datetime.now(timezone.utc)
        conference = {'name': 'conferenceRecords/test', 'startTime': (now-timedelta(minutes=30)).isoformat(),
                      'endTime': (now-timedelta(minutes=5)).isoformat()}
        video = {'name': 'conferenceRecords/test/recordings/one', 'state': 'FILE_GENERATED',
                 'driveDestination': {'file': 'private_file'}, 'startTime': conference['startTime']}
        def pages(url, key, token, params=None):
            return [conference] if key == 'conferenceRecords' else [video]
        with patch.object(recordings, '_pages', side_effect=pages), \
             patch.object(recordings, '_request', side_effect=lambda method, url, token, **kw:
                 kw.get('json') or {'name': 'old Google meeting name'}), \
             patch.object(recordings, 'participants_overlapped', return_value=True):
            recordings.sync_one(self.key)
            meeting = frappe.get_doc(recordings.DT, self.key)
            self.assertEqual(meeting.status, 'Recording saved')
            self.assertTrue(recordings.summary(self.doc)['meeting_ended'])
            self.assertEqual(calendar._workflow(self.doc.doctype, self.name).workflow_status, 'Completed')
            self.assertTrue(meeting.auto_completed)
            self.assertEqual(len(frappe.parse_json(meeting.recordings)), 1)
            frappe.db.set_value(recordings.DT, self.key, 'next_sync_at', frappe.utils.now_datetime()-timedelta(minutes=1))
            recordings.sync_one(self.key)
            self.assertEqual(len(recordings.summary(self.doc)['recordings']), 1)
            self.assertEqual(frappe.db.count('Comment', {'reference_doctype': calendar.WORKFLOW,
                             'reference_name': self.key, 'comment_type': 'Comment'}), 1)

    def test_active_meeting_never_completes(self):
        self.prepare()
        now = datetime.now(timezone.utc)
        conference = {'name': 'conferenceRecords/test', 'startTime': now.isoformat()}
        with patch.object(recordings, '_pages', side_effect=lambda url,key,*a,**kw: [conference] if key=='conferenceRecords' else []), \
             patch.object(recordings, '_complete') as complete:
            recordings.sync_one(self.key)
            complete.assert_not_called()
            self.assertEqual(frappe.get_doc(recordings.DT, self.key).status, 'Recording not started')

    def test_recording_requires_google_started_state_for_current_call(self):
        self.prepare()
        conference = {'name': 'conferenceRecords/current',
                      'startTime': datetime.now(timezone.utc).isoformat()}
        with patch.object(recordings, '_pages', side_effect=lambda url,key,*a,**kw:
                          [conference] if key == 'conferenceRecords' else [{'state': 'STARTED'}]), \
             patch.object(recordings, '_complete') as complete:
            recordings.sync_one(self.key)
        complete.assert_not_called()
        self.assertEqual(recordings.summary(self.doc)['status'], 'Recording')
        self.assertFalse(recordings.summary(self.doc)['meeting_ended'])
        self.assertEqual(recordings.summary(self.doc)['recordings'], [])

    def test_previous_call_recording_does_not_mark_rejoined_call_as_recording(self):
        self.prepare()
        now = datetime.now(timezone.utc)
        old = {'name': 'conferenceRecords/old', 'startTime': (now-timedelta(minutes=30)).isoformat(),
               'endTime': (now-timedelta(minutes=5)).isoformat()}
        current = {'name': 'conferenceRecords/current', 'startTime': now.isoformat()}
        def pages(url, key, *args, **kwargs):
            if key == 'conferenceRecords':
                return [old, current]
            return [{'state': 'STARTED'}] if '/old/' in url else []
        with patch.object(recordings, '_pages', side_effect=pages), \
             patch.object(recordings, '_space', return_value={'name': 'spaces/test',
                 'activeConference': {'conferenceRecord': current['name']}}):
            recordings.sync_one(self.key)
        self.assertEqual(recordings.summary(self.doc)['status'], 'Recording not started')

    def test_rejoin_during_sync_prevents_completion(self):
        self.prepare()
        now = datetime.now(timezone.utc)
        conference = {'name': 'conferenceRecords/test',
            'startTime': (now-timedelta(minutes=30)).isoformat(),
            'endTime': (now-timedelta(minutes=5)).isoformat()}
        with patch.object(recordings, '_pages', side_effect=lambda url,key,*a,**kw: [conference] if key=='conferenceRecords' else [{'name':'conferenceRecords/test/recordings/one','state':'FILE_GENERATED','driveDestination':{'file':'file'}}]), \
             patch.object(recordings, '_preserve', return_value={'resource':'conferenceRecords/test/recordings/one','url':'https://drive.google.com/file/d/file/view'}), \
             patch.object(recordings, 'participants_overlapped', return_value=True), \
             patch.object(recordings, '_space', side_effect=[{'name':'spaces/test'}, {'name':'spaces/test','activeConference':{'name':'conferenceRecords/rejoined'}}]), \
             patch.object(recordings, '_complete') as complete:
            recordings.sync_one(self.key)
            complete.assert_not_called()
            self.assertEqual(frappe.get_doc(recordings.DT, self.key).status, 'Meeting in progress')

    def test_ended_meeting_without_recording_is_not_reported_as_processing(self):
        self.prepare()
        now = datetime.now(timezone.utc)
        conference = {'name': 'conferenceRecords/test', 'startTime': (now-timedelta(minutes=5)).isoformat(),
                      'endTime': now.isoformat()}
        with patch.object(recordings, '_pages', side_effect=lambda url,key,*a,**kw: [conference] if key=='conferenceRecords' else []):
            recordings.sync_one(self.key)
        self.assertEqual(frappe.get_doc(recordings.DT, self.key).status, 'Waiting for Google recording')
        self.assertTrue(recordings.summary(self.doc)['meeting_ended'])
        self.assertEqual(recordings.summary(self.doc)['recordings'], [])

    def test_processing_recording_is_not_presented_as_saved(self):
        self.prepare()
        now = datetime.now(timezone.utc)
        conference = {'name': 'conferenceRecords/test', 'startTime': (now-timedelta(minutes=5)).isoformat(),
                      'endTime': now.isoformat()}
        with patch.object(recordings, '_pages', side_effect=lambda url,key,*a,**kw: [conference] if key=='conferenceRecords' else [{'state':'ENDED'}]), \
             patch.object(recordings, '_complete') as complete:
            recordings.sync_one(self.key)
            complete.assert_not_called()
            self.assertEqual(frappe.get_doc(recordings.DT, self.key).status, 'Recording processing')
            self.assertTrue(recordings.summary(self.doc)['meeting_ended'])
            self.assertEqual(recordings.summary(self.doc)['recordings'], [])

    def test_completion_waits_for_saved_latest_recording(self):
        self.prepare()
        now = datetime.now(timezone.utc)
        old = {'name': 'conferenceRecords/old', 'startTime': (now-timedelta(hours=2)).isoformat(), 'endTime': (now-timedelta(hours=1)).isoformat()}
        latest = {'name': 'conferenceRecords/latest', 'startTime': (now-timedelta(minutes=30)).isoformat(), 'endTime': (now-timedelta(minutes=5)).isoformat()}
        for case in ['no recording', 'processing', 'move pending', 'previous call only', 'ready']:
            with self.subTest(case=case):
                frappe.db.set_value(recordings.DT, self.key, {'next_sync_at': None, 'recordings': '[]'})
                def pages(url, key, *args, **kwargs):
                    if key == 'conferenceRecords':
                        return [old, latest]
                    if key == 'participants':
                        return [{'name':latest['name']+'/participants/one'}, {'name':latest['name']+'/participants/two'}]
                    resource = old['name'] if '/old/' in url else latest['name']
                    if case == 'no recording' or (case == 'previous call only' and resource == latest['name']):
                        return []
                    return [{'name': resource+'/recordings/one', 'state': 'ENDED' if case == 'processing' else 'FILE_GENERATED', 'driveDestination': {'file':'file'}}]
                def preserve(video, *args, **kwargs):
                    return {'resource':video['name'], 'url':'https://drive.google.com/file/d/file/view', 'filename':kwargs['filename'], 'preservation_pending':case == 'move pending'}
                with patch.object(recordings, '_pages', side_effect=pages), patch.object(recordings, '_preserve', side_effect=preserve), patch.object(recordings, 'participants_overlapped', return_value=True), patch.object(recordings, '_complete') as complete:
                    recordings.sync_one(self.key)
                    self.assertEqual(complete.call_count, 1 if case == 'ready' else 0)

    def test_saved_consultation_completes_after_solo_and_empty_reopenings(self):
        self.prepare()
        now = datetime.now(timezone.utc)
        calls = [{'name':'conferenceRecords/'+name,
            'startTime':(now-timedelta(minutes=start)).isoformat(),
            'endTime':(now-timedelta(minutes=end)).isoformat()}
            for name,start,end in [('recorded',30,20),('empty',15,14),('solo',10,9)]]
        video = {'name':calls[0]['name']+'/recordings/one','state':'FILE_GENERATED'}
        def pages(url, key, *args, **kwargs):
            if key=='conferenceRecords':return calls
            if key=='recordings':return [video] if '/recorded/' in url else []
            if key=='participants':return [{'name':calls[2]['name']+'/participants/one'}] if '/solo/' in url else []
            self.fail('Unexpected request: '+key)
        with patch.object(recordings, '_pages', side_effect=pages), \
             patch.object(recordings, '_preserve', return_value={'resource':video['name'],'url':'https://drive.google.com/file/d/file/view'}), \
             patch.object(recordings, 'participants_overlapped', return_value=True) as overlap:
            recordings.sync_one(self.key)
        overlap.assert_called_once_with(calls[0]['name'], 'token')
        self.assertEqual(calendar._workflow(self.doc.doctype,self.name).workflow_status, 'Completed')
        self.assertTrue(recordings.summary(self.doc)['auto_completed'])
        self.assertEqual(recordings.summary(self.doc)['status'], 'Recording saved')

    def test_saved_consultation_selection_does_not_skip_real_or_active_calls(self):
        now = datetime.now(timezone.utc)
        old = {'name':'conferenceRecords/old','startTime':(now-timedelta(minutes=30)).isoformat(),'endTime':(now-timedelta(minutes=20)).isoformat()}
        later = {'name':'conferenceRecords/later','startTime':(now-timedelta(minutes=10)).isoformat(),'endTime':(now-timedelta(minutes=5)).isoformat()}
        for case in ['two people','active','pending recording','invalid participant']:
            with self.subTest(case=case):
                call=dict(later)
                if case=='active':call.pop('endTime')
                people=[{'name':later['name']+'/participants/one'},{'name':later['name']+'/participants/two'}]
                if case=='invalid participant':people=[{'name':'wrong'}]
                with patch.object(recordings, '_pages', return_value=people):
                    if case=='invalid participant':
                        with self.assertRaises(recordings.GoogleCalendarAPIError):
                            recordings._saved_consultation([old,call],{old['name']},{},'token')
                    else:
                        result=recordings._saved_consultation([old,call],{old['name']},
                            {later['name']:[{'state':'ENDED'}]} if case=='pending recording' else {},'token')
                        self.assertIsNone(result)

    def test_confirmed_missing_recording_completes_with_reason_and_can_recover(self):
        self.prepare()
        now = datetime.now(timezone.utc)
        conference = {'name': 'conferenceRecords/test', 'startTime': (now-timedelta(minutes=20)).isoformat(),
                      'endTime': (now-timedelta(minutes=5)).isoformat()}
        reason = 'No recording: verified co-host did not join.'
        with patch.object(recordings, '_pages', side_effect=lambda url,key,*a,**kw: [conference] if key=='conferenceRecords' else []), \
             patch.object(recordings, '_missing_cohost_reason', return_value=reason), \
             patch.object(recordings, 'participants_overlapped', return_value=True):
            for _ in range(2):
                frappe.db.set_value(recordings.DT, self.key, 'next_sync_at', None)
                recordings.sync_one(self.key)
            result = recordings.summary(self.doc)
            self.assertEqual(result['status'], 'Recording missing')
            self.assertEqual(result['last_error'], reason)
            self.assertTrue(result['meeting_ended'])
            self.assertTrue(result['auto_completed'])
            self.assertEqual(calendar._workflow(self.doc.doctype, self.name).workflow_status, 'Completed')
            self.assertEqual(frappe.db.count('Comment', {'reference_doctype': calendar.WORKFLOW,
                'reference_name': self.key, 'comment_type': 'Comment'}), 1)
        # A late Google artifact must still be imported and replace the missing error.
        frappe.db.set_value(recordings.DT, self.key, 'next_sync_at', None)
        video = {'name':'conferenceRecords/test/recordings/one','state':'FILE_GENERATED'}
        with patch.object(recordings, '_pages', side_effect=lambda url,key,*a,**kw: [conference] if key=='conferenceRecords' else [video]), \
             patch.object(recordings, '_preserve', return_value={'resource': video['name'], 'url':'https://drive.google.com/file/d/file/view'}):
            recordings.sync_one(self.key)
        self.assertEqual(recordings.summary(self.doc)['status'], 'Recording saved')
        self.assertFalse(recordings.summary(self.doc)['last_error'])

    def test_missing_recording_completion_guards(self):
        self.prepare()
        now = datetime.now(timezone.utc)
        for case in ['unknown reason', 'no overlap', 'rejoined', 'setting disabled', 'meeting disabled', 'cancelled', 'grace period']:
            with self.subTest(case=case):
                self.settings.recording_auto_complete = int(case != 'setting disabled')
                frappe.db.set_value(recordings.DT, self.key, {'next_sync_at':None, 'auto_complete':int(case != 'meeting disabled')})
                frappe.db.set_value(calendar.WORKFLOW, self.key, 'workflow_status', 'Cancelled' if case == 'cancelled' else 'Approved')
                conference = {'name':'conferenceRecords/test', 'startTime':(now-timedelta(minutes=20)).isoformat(),
                    'endTime':(now-timedelta(seconds=10 if case == 'grace period' else 300)).isoformat()}
                spaces = [{'name':'spaces/test'}, {'name':'spaces/test', 'activeConference':{'conferenceRecord':'conferenceRecords/new'}}]
                with patch.object(recordings, '_pages', side_effect=lambda url,key,*a,**kw: [conference] if key=='conferenceRecords' else []), \
                     patch.object(recordings, '_missing_cohost_reason', return_value='' if case=='unknown reason' else 'Co-host absent'), \
                     patch.object(recordings, 'participants_overlapped', return_value=case!='no overlap'), \
                     patch.object(recordings, '_space', side_effect=spaces if case=='rejoined' else None, return_value={'name':'spaces/test'}):
                    recordings.sync_one(self.key)
                self.assertFalse(frappe.get_doc(recordings.DT, self.key).auto_completed)
                self.assertNotEqual(calendar._workflow(self.doc.doctype, self.name).workflow_status, 'Completed')

    def test_missing_cohost_diagnosis_requires_verified_absent_accounts(self):
        meeting = self.prepare()
        meeting.doctor_google_email = 'doctor@example.com'
        meeting.doctor_google_subject = '123'
        meeting.doctor_confirmed_at = frappe.utils.now_datetime()-timedelta(days=1)
        conference = {'name':'conferenceRecords/test', 'startTime':datetime.now(timezone.utc).isoformat()}
        space = {'config':{'artifactConfig':{'recordingConfig':{'autoRecordingGeneration':'ON'}}}}
        members = [{'name':'spaces/test/members/123','role':'COHOST','email':'doctor@example.com'}]
        for case in ['absent', 'doctor joined', 'unknown participant', 'not assigned']:
            with self.subTest(case=case):
                identities = ['456','789']
                if case=='doctor joined': identities[0]='123'
                people = [{'signedinUser':{'user':'users/'+value}} for value in identities]
                if case=='unknown participant':people[0]={'anonymousUser':{'displayName':'Doctor'}}
                with patch.object(recordings, '_pages', side_effect=lambda url,key,*a,**kw: ([] if case=='not assigned' else members) if key=='members' else people):
                    reason = recordings._missing_cohost_reason(meeting, self.doc, conference, space, 'token')
                self.assertEqual(bool(reason), case=='absent')

    def test_cancelled_appointment_cannot_auto_complete(self):
        meeting = self.prepare()
        frappe.db.set_value(calendar.WORKFLOW, self.key, 'workflow_status', 'Cancelled')
        recordings._complete(meeting, self.doc)
        self.assertFalse(meeting.auto_completed)
        self.assertEqual(calendar._workflow(self.doc.doctype, self.name).workflow_status, 'Cancelled')

    def test_partial_google_failure_is_saved_for_retry(self):
        self.prepare()
        with patch.object(recordings, '_pages', side_effect=recordings.GoogleCalendarAPIError('Retry Google')):
            recordings.sync_one(self.key)
        meeting = frappe.get_doc(recordings.DT, self.key)
        self.assertEqual(meeting.last_error, 'Retry Google')
        self.assertGreater(meeting.next_sync_at, frappe.utils.now_datetime())


    def test_folder_move_failure_does_not_hide_video_and_is_retried(self):
        self.prepare()
        frappe.db.set_value(recordings.DT, self.key, {'folder_id': 'destination', 'auto_complete': 0})
        conference = {'name': 'conferenceRecords/test', 'startTime': '2026-01-01T10:00:00Z', 'endTime': '2026-01-01T10:10:00Z'}
        video = {'name': 'conferenceRecords/test/recordings/one', 'state': 'FILE_GENERATED', 'driveDestination': {'file': 'file'}}
        filename = recordings._recording_filename(self.doc, video)
        def pages(url, key, *args, **kwargs):
            return [conference] if key == 'conferenceRecords' else [video]
        with patch.object(recordings, '_pages', side_effect=pages), patch.object(recordings, '_folder'), patch.object(recordings, '_request', side_effect=[{'name': filename, 'parents': ['old']}, recordings.GoogleCalendarAPIError('Move denied')]):
            recordings.sync_one(self.key)
        first = recordings.summary(self.doc)
        self.assertEqual(first['status'], 'Recording saved')
        self.assertIn('Move denied', first['last_error'])
        self.assertTrue(first['recordings'][0]['preservation_pending'])
        frappe.db.set_value(recordings.DT, self.key, 'next_sync_at', None)
        with patch.object(recordings, '_pages', side_effect=pages), patch.object(recordings, '_folder'), patch.object(recordings, '_request', side_effect=[{'name': filename, 'parents': ['old']}, {'name': filename, 'parents': ['destination']}]) as request:
            recordings.sync_one(self.key)
            self.assertEqual(request.call_args.args[0], 'PATCH')
        final = recordings.summary(self.doc)
        self.assertEqual(final['status'], 'Recording saved')
        self.assertFalse(final['last_error'])
        self.assertEqual(len(final['recordings']), 1)
        self.assertFalse(final['recordings'][0].get('preservation_pending'))


class TestRecordingHelpers(unittest.TestCase):
    def test_trashed_folder_explains_actual_problem(self):
        with patch.object(recordings, '_request', return_value={'trashed': True,
                'mimeType': 'application/vnd.google-apps.folder', 'capabilities': {'canAddChildren': True}}):
            with self.assertRaisesRegex(recordings.GoogleCalendarAPIError, 'Trash'):
                recordings._folder('folder', 'token')

    def test_filename_uses_encounter_name_and_patient_with_local_recording_time(self):
        doc = frappe._dict(doctype='Patient Encounter', name='HLC-ENC-2026-00056', patient_name='Yash Sharma')
        with patch.object(recordings, 'get_system_timezone', return_value='Asia/Kolkata'):
            name = recordings._recording_filename(doc, {'startTime': '2026-12-10T12:00:00Z'})
        self.assertEqual(name, 'Yash Sharma - HLC-ENC-2026-00056 - 2026-12-10 17-30-00.mp4')

    def test_linked_booking_uses_encounter_patient_and_id(self):
        booking = frappe._dict(doctype='Mobile App Appointment', name='BOOKING-1', patient_encounter='ENC-1', patient_name='Stale name')
        encounter = frappe._dict(doctype='Patient Encounter', name='ENC-1', patient_name='Correct patient')
        with patch.object(calendar, '_source', return_value=encounter):
            self.assertEqual(recordings._recording_filename(booking, {}), 'Correct patient - ENC-1.mp4')

    def test_filename_falls_back_to_patient_record_and_cleans_path_characters(self):
        doc = frappe._dict(doctype='Patient Encounter', name='ENC/1', patient='PAT-1')
        with patch.object(frappe.db, 'get_value', return_value='  A/B\\C\n Sharma  '):
            self.assertEqual(recordings._recording_filename(doc, {}), 'A B C Sharma - ENC 1.mp4')

    def test_rename_and_move_are_one_metadata_update(self):
        video = {'name': 'recording', 'driveDestination': {'file': 'private_file'}}
        filename = 'Patient - ENC-1.mp4'
        with patch.object(recordings, '_folder'), patch.object(recordings, '_request',
                side_effect=[{'name': 'meet-code.mp4', 'parents': ['old']}, {'name': filename}]) as request:
            result = recordings._preserve(video, 'destination', 'token', filename=filename)
        self.assertEqual(result['filename'], filename)
        self.assertEqual(request.call_args.kwargs['json'], {'name': filename})
        self.assertEqual(request.call_args.kwargs['params']['addParents'], 'destination')
        self.assertEqual(request.call_args.kwargs['params']['removeParents'], 'old')

    def test_renaming_also_works_without_custom_folder_and_is_idempotent(self):
        video = {'name': 'recording', 'driveDestination': {'file': 'private_file'}}
        filename = 'Patient - ENC-1.mp4'
        with patch.object(recordings, '_request', return_value={'name': filename}) as request:
            recordings._preserve(video, '', 'token', filename=filename)
        self.assertEqual(request.call_count, 1)
        with patch.object(recordings, '_request', side_effect=[{'name': 'old'}, {'name': filename}]) as request:
            recordings._preserve(video, '', 'token', filename=filename)
        self.assertNotIn('addParents', request.call_args.kwargs['params'])

    def test_failed_rename_keeps_video_link_and_retries_organization(self):
        with patch.object(recordings, '_request', return_value={'name': 'old'}):
            result = recordings._preserve({'name': 'recording', 'driveDestination': {'file': 'file'}}, '', 'token', filename='Patient - ENC.mp4')
        self.assertEqual(result['filename'], 'old')
        self.assertTrue(result['preservation_pending'])
        self.assertIn('not confirmed', result['preservation_error'])
        self.assertEqual(result['url'], 'https://drive.google.com/file/d/file/view')

    def test_trashed_recording_is_not_exposed_as_saved(self):
        with patch.object(recordings, '_request', return_value={'trashed': True}):
            with self.assertRaisesRegex(recordings.GoogleCalendarAPIError, 'Trash'):
                recordings._preserve({'name': 'recording', 'driveDestination': {'file': 'file'}}, '', 'token')

    def test_drive_move_scope_requested_only_for_custom_folder(self):
        full_drive = 'https://www.googleapis.com/auth/drive'
        self.assertNotIn(full_drive, recordings.authorization_scopes({}))
        self.assertIn(full_drive, recordings.authorization_scopes({'recording_folder_id': 'folder'}))
        self.assertNotIn(full_drive, recordings.required_scopes({'recording_folder_id': 'folder'}))

    def test_capability_creates_no_invitations_and_always_cleans_up(self):
        config = frappe._dict(google_account='owner@example.com')
        with patch.object(settings, '_admin'), patch.object(settings, 'current', return_value=config), \
             patch.object(recordings, '_token', return_value='token'), \
             patch.object(recordings, '_request', return_value={'hangoutLink':'https://meet.google.com/abc-defg-hij'}) as request, \
             patch.object(recordings, '_space', return_value={'name':'spaces/test'}), \
             patch.object(recordings, '_pages', return_value=[]), \
             patch.object(recordings, '_enable', side_effect=recordings.GoogleCalendarAPIError('Unavailable')), \
             patch.object(recordings.requests, 'delete', return_value=Mock(status_code=204)) as delete:
            with self.assertRaisesRegex(frappe.ValidationError, 'Unavailable'):
                recordings.test_capability()
            self.assertNotIn('attendees', request.call_args.kwargs['json'])
            self.assertEqual(request.call_args.kwargs['params']['sendUpdates'], 'none')
            delete.assert_called_once()

    def test_scope_and_account_mismatch_require_reconnection(self):
        config = frappe._dict(google_account='owner@example.com', authorized_scopes='')
        with patch.object(settings, 'connected', return_value=True), \
             patch.object(recordings, '_get_access_token', return_value='token') as token, \
             patch.object(recordings, '_request', return_value={'id':'other@example.com'}):
            with self.assertRaisesRegex(recordings.GoogleCalendarAPIError, 'reconnect'):
                recordings._token(config)
            token.assert_not_called()
            config.authorized_scopes = ' '.join(recordings.required_scopes(config))
            with self.assertRaisesRegex(recordings.GoogleCalendarAPIError, 'primary email changed'):
                recordings._token(config)

    def test_pagination(self):
        with patch.object(recordings, '_request', side_effect=[{'recordings':[1], 'nextPageToken':'next'}, {'recordings':[2]}]) as request:
            self.assertEqual(recordings._pages('url','recordings','token'), [1,2])
            self.assertEqual(request.call_args.kwargs['params']['pageToken'], 'next')

    def test_two_people_must_overlap_not_just_attend(self):
        people = [{'name':'conferenceRecords/test/participants/a'}, {'name':'conferenceRecords/test/participants/b'}]
        sessions = [[{'startTime':'2026-12-01T10:00:00Z','endTime':'2026-12-01T10:10:00Z'}],
                    [{'startTime':'2026-12-01T10:11:00Z','endTime':'2026-12-01T10:20:00Z'}]]
        with patch.object(recordings, '_pages', side_effect=[people,*sessions]):
            self.assertFalse(recordings.participants_overlapped('conferenceRecords/test','token'))
        sessions[1][0]['startTime']='2026-12-01T10:05:00Z'
        with patch.object(recordings, '_pages', side_effect=[people,*sessions]):
            self.assertTrue(recordings.participants_overlapped('conferenceRecords/test','token'))

    def test_folder_move_is_idempotent_and_does_not_share_files(self):
        video={'name':'recording','driveDestination':{'file':'private_file'}}
        with patch.object(recordings, '_folder'), patch.object(recordings, '_request', return_value={'parents':['destination']}) as request:
            result=recordings._preserve(video,'destination','token')
            self.assertEqual(result['url'],'https://drive.google.com/file/d/private_file/view')
            self.assertEqual(request.call_count,1)
        with patch.object(recordings, '_folder'), patch.object(recordings, '_request', side_effect=[{'parents':['old']},{}]) as request:
            recordings._preserve(video,'destination','token')
            self.assertEqual(request.call_args.args[:2],('PATCH',recordings.DRIVE+'/private_file'))
            self.assertEqual(request.call_args.kwargs['params']['removeParents'],'old')

    def test_missing_file_is_not_saved(self):
        with self.assertRaises(recordings.GoogleCalendarAPIError):
            recordings._preserve({'name':'recording'},'', 'token')

    def test_recording_requires_explicit_on_confirmation(self):
        with patch.object(recordings, '_request',return_value={'config':{}}):
            with self.assertRaises(recordings.GoogleCalendarAPIError):
                recordings._enable('spaces/test','token')
