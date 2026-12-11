import unittest
from unittest.mock import patch, Mock
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import frappe
from mobile_app import consultation_join as join
from mobile_app import consultation_settings as settings
from mobile_app import google_consultation_oauth as oauth
from mobile_app import meeting_recordings as recordings
from mobile_app.api import appointment_calendar as calendar
from mobile_app.tests import test_meeting_recordings as fixtures


class TestConsultationJoin(unittest.TestCase):
    def setUp(self):
        fixtures.TestMeetingRecordings.setUp(self)
        self.settings.doctor_google_join = 1
        self.settings.public_url = 'https://clinic.example.com'
        self.settings.authorized_scopes += ' ' + join.MEMBER_SCOPE
        self.settings.get_password = lambda *a, **kw: 'private-test-secret'
        self.states = []
        self.extra = [patch.object(join, '_session_key', return_value='test-session'),
            # Legacy callback security tests; the profile-gated flow has its own suite.
            patch('mobile_app.doctor_google_account.required', return_value=False),
            patch.object(oauth, 'current', return_value=self.settings),
            patch.object(calendar, '_accepts_online', return_value=True),
            patch.object(frappe.db, 'commit')]
        for p in self.extra:
            p.start()
        frappe.set_user(self.doctor)

    def tearDown(self):
        for state in self.states:
            frappe.cache.delete_value('consultation_doctor_oauth:' + state)
        for p in reversed(self.extra):
            p.stop()
        fixtures.TestMeetingRecordings.tearDown(self)

    def begin(self):
        url = join.start(self.doc.doctype, self.name)['url']
        params = parse_qs(urlsplit(url).query)
        state = params['state'][0]
        self.states.append(state)
        return state, params

    def finish(self, state):
        with patch.object(join, '_identity', return_value=('doctor@gmail.com', 'verified-google-sub')), \
             patch.object(join, '_cohost', return_value='spaces/test/members/doctor') as member:
            result = join.finish(state=state, code='one-time-code')
        return result, member

    def test_start_requests_identity_only_and_binds_session_with_pkce(self):
        state, params = self.begin()
        self.assertEqual(set(params['scope'][0].split()), {'openid', 'email'})
        self.assertEqual(params['prompt'], ['select_account'])
        self.assertEqual(params['code_challenge_method'], ['S256'])
        self.assertEqual(params['redirect_uri'], [self.settings.public_url + settings.CALLBACK])
        self.assertNotIn('login_hint', params)
        self.assertNotIn('access_type', params)
        pending = frappe.cache.get_value('consultation_doctor_oauth:' + state)
        self.assertEqual(pending['user'], self.doctor)
        self.assertEqual(pending['session'], 'test-session')
        self.assertEqual(pending['meet_link'], self.link)
        self.assertNotIn(pending['verifier'], params['code_challenge'])

    def test_agent_with_read_access_cannot_gain_cohost(self):
        frappe.set_user(self.agent)
        self.assertTrue(calendar._can_read(self.doc, calendar._workflow(self.doc.doctype, self.name), calendar._context()))
        with self.assertRaises(frappe.PermissionError):
            join.start(self.doc.doctype, self.name)

    def test_doctor_without_online_availability_is_denied(self):
        with patch.object(calendar, '_accepts_online', return_value=False):
            with self.assertRaises(frappe.PermissionError):
                self.begin()

    def test_other_doctor_and_guest_denied(self):
        for user in (self.other, 'Guest'):
            frappe.set_user(user)
            with self.assertRaises(frappe.PermissionError):
                join.start(self.doc.doctype, self.name)

    def test_pending_completed_and_cancelled_do_not_start(self):
        for status in ('Pending', 'Completed', 'Cancelled'):
            frappe.db.set_value(calendar.WORKFLOW, self.key, 'workflow_status', status)
            with self.assertRaises(frappe.ValidationError):
                join.start(self.doc.doctype, self.name)

    def test_future_cannot_start(self):
        frappe.db.set_value(self.doc.doctype, self.name, 'appointment_date', '2099-01-01')
        with self.assertRaises(frappe.ValidationError):
            join.start(self.doc.doctype, self.name)

    def test_disabled_join_and_missing_scope_fail_before_google(self):
        self.settings.doctor_google_join = 0
        with self.assertRaises(frappe.ValidationError):
            self.begin()
        self.settings.doctor_google_join = 1
        self.settings.authorized_scopes = ''
        with self.assertRaisesRegex(frappe.ValidationError, 'reconnect'):
            self.begin()

    def test_recording_off_uses_normal_join(self):
        self.settings.recording_enabled = 0
        self.assertFalse(join.can_start(self.doc, calendar._context()))
        with self.assertRaises(frappe.ValidationError):
            self.begin()

    def test_browser_origin_supports_proxy_without_trusting_forwarded_headers(self):
        callback = 'https://clinic.example.com/api/method/callback'
        cases = [
            ('backend:8000', {'Origin':'https://clinic.example.com'}, True),
            ('backend:8000', {'Referer':'https://clinic.example.com/app/doctor-clinical/doctors'}, True),
            ('backend:8000', {'Origin':'https://CLINIC.example.com:443'}, True),
            ('clinic.example.com:443', {}, True),
            ('clinic.example.com', {}, True),
            ('backend:8000', {}, False),
            ('backend:8000', {'X-Forwarded-Host':'clinic.example.com'}, False),
            ('clinic.example.com', {'Origin':'https://other.example.com','Referer':'https://clinic.example.com/app'}, False),
            ('backend:8000', {'Origin':'null','Referer':'https://clinic.example.com/app'}, False),
            ('backend:8000', {'Origin':'http://clinic.example.com'}, False),
            ('backend:8000', {'Origin':'https://clinic.example.com:8443'}, False),
            ('backend:8000', {'Origin':'https://clinic.example.com.attacker.example'}, False),
            ('backend:8000', {'Origin':'https://user@clinic.example.com'}, False),
            ('backend:8000', {'Origin':'https://clinic.example.com/path'}, False),
            ('backend:8000', {'Origin':'https://clinic.example.com:invalid'}, False),
        ]
        for host, headers, expected in cases:
            with self.subTest(host=host,headers=headers), patch.object(frappe.local, 'request', SimpleNamespace(host=host,headers=headers), create=True):
                self.assertEqual(join._same_browser_origin(callback), expected)

    def test_start_behind_proxy_keeps_public_callback_and_session(self):
        with patch.object(frappe.local, 'request', SimpleNamespace(host='backend:8000',headers={'Origin':'https://clinic.example.com'}), create=True):
            state, params = self.begin()
        self.assertEqual(params['redirect_uri'], ['https://clinic.example.com'+settings.CALLBACK])
        pending=frappe.cache.get_value('consultation_doctor_oauth:'+state)
        self.assertEqual(pending['session'], 'test-session')

    def test_start_from_different_host_gives_public_site_instruction(self):
        with patch.object(frappe.local, 'request', Mock(host='localhost:8000'), create=True):
            with self.assertRaisesRegex(frappe.ValidationError, 'same clinic browser session'):
                self.begin()

    def test_callback_assigns_only_this_space_and_keeps_only_verified_identity(self):
        state, _ = self.begin()
        response, member = self.finish(state)
        member.assert_called_once_with('spaces/test', 'doctor@gmail.com', 'token')
        meeting = frappe.get_doc(recordings.DT, self.key)
        self.assertEqual(meeting.doctor_join_user, self.doctor)
        self.assertEqual(meeting.doctor_google_email, 'doctor@gmail.com')
        self.assertEqual(meeting.doctor_google_subject, 'verified-google-sub')
        self.assertIn('doctor@gmail.com', response.get_data(as_text=True))
        self.assertIn('no-store', response.headers['Cache-Control'])
        self.assertEqual(response.headers['Referrer-Policy'], 'no-referrer')
        self.assertNotIn('one-time-code', response.get_data(as_text=True))
        self.assertFalse(frappe.cache.get_value('consultation_doctor_oauth:' + state))
        with self.assertRaises(frappe.PermissionError):
            self.finish(state)

    def test_session_switch_rejected_without_consuming_legitimate_state(self):
        state, _ = self.begin()
        with patch.object(join, '_session_key', return_value='different-session'):
            with self.assertRaises(frappe.PermissionError):
                self.finish(state)
        self.assertTrue(frappe.cache.get_value('consultation_doctor_oauth:' + state))

    def test_changed_settings_rejected(self):
        state, _ = self.begin()
        self.settings.client_id = 'another-client'
        with self.assertRaisesRegex(frappe.ValidationError, 'settings changed'):
            self.finish(state)

    def test_reassigned_appointment_is_rechecked_at_callback(self):
        state, _ = self.begin()
        with patch.object(calendar, '_doctor', return_value=('Doctor B','Doctor B',self.other)):
            with self.assertRaises(frappe.PermissionError):
                self.finish(state)

    def test_changed_meeting_link_rejected(self):
        state, _ = self.begin()
        frappe.db.set_value(self.doc.doctype, self.name, 'google_meet_link', 'https://meet.google.com/xyz-abcd-efg')
        with self.assertRaisesRegex(frappe.ValidationError, 'link changed'):
            self.finish(state)

    def test_cancelled_consent_does_not_call_google(self):
        state, _ = self.begin()
        with patch.object(join, '_identity') as identity:
            with self.assertRaisesRegex(frappe.ValidationError, 'cancelled'):
                join.finish(state=state, error='access_denied')
            identity.assert_not_called()

    def test_google_failure_does_not_save_confirmed_doctor(self):
        state, _ = self.begin()
        with patch.object(join, '_identity', return_value=('doctor@gmail.com','sub')), \
             patch.object(join, '_cohost', side_effect=recordings.GoogleCalendarAPIError('Google denied co-host access')):
            with self.assertRaisesRegex(frappe.ValidationError, 'Google denied'):
                join.finish(state=state, code='code')
        self.assertFalse(frappe.db.get_value(recordings.DT, self.key, 'doctor_google_email'))

    def test_identity_requires_verified_signed_token_and_nonce(self):
        pending = {'nonce':'nonce', 'verifier':'verifier', 'redirect_uri':'https://clinic.example.com/callback'}
        valid = {'email':'Doctor@Gmail.com', 'email_verified':True, 'sub':'sub', 'nonce':'nonce', 'azp':'client'}
        with patch.object(join.requests, 'post', return_value=Mock(ok=True, json=lambda:{'id_token':'signed-token'})) as exchange, \
             patch.object(join.id_token, 'verify_oauth2_token', return_value=valid) as verify:
            self.assertEqual(join._identity('code',pending,self.settings),('doctor@gmail.com','sub'))
            self.assertEqual(verify.call_args.args[0], 'signed-token')
            self.assertEqual(verify.call_args.args[2], 'client')
            self.assertEqual(verify.call_args.kwargs['clock_skew_in_seconds'], 30)
            self.assertEqual(exchange.call_args.kwargs['data']['code_verifier'], 'verifier')
            for overrides in ({'email_verified':False},{'nonce':'another'},{'sub':''},{'azp':'other-client'}):
                verify.return_value = dict(valid, **overrides)
                with self.assertRaises(frappe.PermissionError):
                    join._identity('code',pending,self.settings)
            verify.side_effect = ValueError('bad signature')
            with self.assertRaises(frappe.ValidationError):
                join._identity('code',pending,self.settings)

    def test_callback_renders_safe_retry_page_and_rolls_back(self):
        for exception in (frappe.ValidationError, frappe.PermissionError):
            with patch.object(join, 'finish', side_effect=exception('private-provider-error')), \
                 patch.object(frappe.db, 'rollback') as rollback:
                response = oauth.callback(state='doctor_test', code='private-code')
            rollback.assert_called_once()
            self.assertEqual(response.status_code, 400)
            body = response.get_data(as_text=True)
            self.assertIn('Start meeting', body)
            self.assertIn('/app/doctor-clinical/online', body)
            for sensitive in ('private-provider-error', 'private-code', 'Traceback', 'doctor_test'):
                self.assertNotIn(sensitive, body)
            self.assertIn('no-store', response.headers['Cache-Control'])
            self.assertEqual(response.headers['Referrer-Policy'], 'no-referrer')

    def test_callback_dispatches_success_response(self):
        state, _ = self.begin()
        with patch.object(join, '_identity', return_value=('doctor@gmail.com', 'sub')), \
             patch.object(join, '_cohost'):
            response = oauth.callback(state=state, code='code')
        self.assertEqual(response.status_code, 200)
        self.assertIn('Your consultation is ready', response.get_data(as_text=True))

    def test_real_signed_identity_accepts_small_clock_drift_only(self):
        import datetime
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.hazmat.primitives import serialization
        from google.auth import crypt, jwt

        private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public_key = private_key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
        signer = crypt.RSASigner(private_key, key_id='test-key')
        now = datetime.datetime(2026, 12, 10, 10, 0, 0)
        epoch = int(now.replace(tzinfo=datetime.timezone.utc).timestamp())
        claims = {'iss': 'https://accounts.google.com', 'aud': 'client', 'azp': 'client',
            'sub': 'verified-sub', 'email': 'doctor@gmail.com', 'email_verified': True,
            'nonce': 'nonce', 'iat': epoch + 6, 'exp': epoch + 3606}
        pending = {'nonce': 'nonce', 'verifier': 'verifier', 'redirect_uri': 'https://clinic.example.com/callback'}
        response = Mock(ok=True)
        with patch.object(join.requests, 'post', return_value=response), \
             patch.object(join.id_token, '_fetch_certs', return_value={'test-key': public_key}), \
             patch('google.auth._helpers.utcnow', return_value=now):
            response.json.return_value = {'id_token': jwt.encode(signer, claims).decode()}
            self.assertEqual(join._identity('code', pending, self.settings), ('doctor@gmail.com', 'verified-sub'))
            for overrides in ({'iat': epoch + 31}, {'iat': epoch - 3600, 'exp': epoch - 31},
                              {'aud': 'wrong-client'}, {'iss': 'https://untrusted.example'}):
                response.json.return_value = {'id_token': jwt.encode(signer, dict(claims, **overrides)).decode()}
                with self.assertRaises(frappe.ValidationError):
                    join._identity('code', pending, self.settings)
            wrong_signer = crypt.RSASigner(rsa.generate_private_key(public_exponent=65537, key_size=2048), key_id='test-key')
            response.json.return_value = {'id_token': jwt.encode(wrong_signer, claims).decode()}
            with self.assertRaises(frappe.ValidationError):
                join._identity('code', pending, self.settings)

    def test_cohost_retries_reuse_member_and_never_send_invitations(self):
        member = {'name':'spaces/test/members/user', 'email':'doctor@gmail.com', 'role':'COHOST'}
        with patch.object(recordings, '_pages', return_value=[member]), \
             patch.object(recordings, '_request', return_value={'config': {'moderation': 'ON'}}) as request:
            self.assertEqual(join._cohost('spaces/test','doctor@gmail.com','token'), member['name'])
            request.assert_called_once_with('PATCH', recordings.MEET + 'spaces/test', 'token',
                params={'updateMask': 'config.moderation'}, json={'config': {'moderation': 'ON'}})
        with patch.object(recordings, '_pages', return_value=[]), \
             patch.object(recordings, '_request', side_effect=[{'config': {'moderation': 'ON'}}, member]) as request:
            join._cohost('spaces/test','doctor@gmail.com','token')
            self.assertEqual(request.call_args.args[:2], ('POST', recordings.MEET+'spaces/test/members'))
            self.assertEqual(request.call_args.kwargs['json'], {'email':'doctor@gmail.com','role':'COHOST'})

    def test_cohost_requires_confirmed_host_management(self):
        with patch.object(recordings, '_request', return_value={'config': {'moderation': 'OFF'}}), \
             patch.object(recordings, '_pages') as members:
            with self.assertRaisesRegex(recordings.GoogleCalendarAPIError, 'host management'):
                join._cohost('spaces/test', 'doctor@gmail.com', 'token')
            members.assert_not_called()
