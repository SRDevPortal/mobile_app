import unittest
import builtins
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import frappe
from mobile_app import consultation_settings as api
from mobile_app import google_consultation_oauth as oauth
from mobile_app import consultation_notifications as notifications
from mobile_app import google_meet as google


class TestConsultationSettings(unittest.TestCase):
    def setUp(self):
        self.original_user=frappe.session.user
        frappe.set_user('Administrator')
        doc=frappe.get_doc(api.DT)
        doc.update({'enabled':1,'public_url':'https://test-clinic.example.com',
            'google_account':'clinic@example.com','client_id':'test-client','client_secret':'test-secret',
            'recording_enabled':0,'recording_auto_complete':0,
            'whatsapp_enabled':0,'access_type':'OPEN','duration_minutes':30})
        doc.save()
        doc.flags.saving_google_authorization=True
        doc.refresh_token='test-refresh'
        doc.authorized_account=doc.google_account
        doc.authorized_client_id=doc.client_id
        doc.save()

    def tearDown(self):
        frappe.db.rollback()
        frappe.clear_document_cache(api.DT,api.DT)
        frappe.set_user(self.original_user)

    def test_response_does_not_expose_secrets(self):
        result=api.get_settings()
        self.assertTrue(result['connected'])
        self.assertTrue(result['has_client_secret'])
        self.assertNotIn('test-secret',frappe.as_json(result))
        self.assertNotIn('test-refresh',frappe.as_json(result))
        self.assertEqual(result['callback_url'],'https://test-clinic.example.com'+api.CALLBACK)

    def test_settings_and_oauth_only_include_current_workflow(self):
        retired = {'auto_complete', 'recording_storage',
                   'max_recording_mb', 'completion_grace_seconds',
                   'recording_notice', 'doctor_accounts'}
        self.assertFalse(retired.intersection(api.get_settings()))
        self.assertTrue(all(not frappe.get_meta(api.DT).has_field(field) for field in retired))
        url = oauth.authorize_access()['url']
        scopes = set(parse_qs(urlsplit(url).query)['scope'][0].split())
        self.assertEqual(scopes, {oauth.CALENDAR_SCOPE, oauth.CALENDAR_METADATA_SCOPE, oauth.MEET_SCOPE})

    def test_saving_does_not_verify_dummy_template_variables(self):
        doc=frappe.get_doc(api.DT)
        doc.whatsapp_enabled=1
        doc.whatsapp_channel='Test WhatsApp'
        doc.whatsapp_template='online_consultation_approved'
        doc.whatsapp_language='en'
        doc.whatsapp_include_datetime=1
        with patch('wa_chat_hub.interakt.template_selection.resolve_chat_template') as resolve:
            doc.validate()
        resolve.assert_not_called()

    def test_recording_scopes_are_requested_only_when_enabled(self):
        from mobile_app.meeting_recordings import required_scopes
        api.save_settings({'recording_enabled':1},api.get_settings()['revision'])
        scopes=set(parse_qs(urlsplit(oauth.authorize_access()['url']).query)['scope'][0].split())
        self.assertTrue(required_scopes({}).issubset(scopes))
        api.save_settings({'recording_enabled':0},api.get_settings()['revision'])
        scopes=set(parse_qs(urlsplit(oauth.authorize_access()['url']).query)['scope'][0].split())
        self.assertNotIn('https://www.googleapis.com/auth/drive.metadata',scopes)

    def test_recording_settings_reject_invalid_folder_and_wait(self):
        for values in ({'recording_folder_id':'https://drive.google.com/folders/folder'},
                       {'recording_grace_seconds':-1}, {'recording_grace_seconds':7200}):
            with self.assertRaises(frappe.ValidationError):
                api.save_settings(values,api.get_settings()['revision'])

    def test_recording_controls_are_settings_admin_only(self):
        from mobile_app import meeting_recordings as recording
        frappe.set_user('Guest')
        for call in (recording.test_capability, lambda:recording.create_recording_folder('revision')):
            with self.assertRaises(frappe.PermissionError):
                call()

    def test_admin_can_explicitly_reveal_only_client_secret(self):
        response=api.reveal_client_secret(api.get_settings()['revision'])
        self.assertEqual(response.get_json(),{'message':{'client_secret':'test-secret'}})
        self.assertIn('no-store',response.headers['Cache-Control'])
        self.assertNotIn('test-refresh',response.get_data(as_text=True))

    def test_masked_secret_keeps_existing_authorization(self):
        result=api.save_settings({'client_secret':'********'},api.get_settings()['revision'])
        self.assertTrue(result['connected'])
        self.assertEqual(frappe.get_doc(api.DT).get_password('client_secret'),'test-secret')

    def test_stale_reveal_rejected(self):
        with self.assertRaises(frappe.TimestampMismatchError):api.reveal_client_secret('stale')

    def test_save_preserves_secret_and_connection(self):
        result=api.save_settings({'duration_minutes':45,'client_secret':''},api.get_settings()['revision'])
        self.assertTrue(result['connected'])
        self.assertEqual(frappe.get_doc(api.DT).get_password('client_secret'),'test-secret')
        self.assertEqual(google._get_conf_value('google_calendar_meet_duration_minutes'),45)

    def test_changed_account_invalidates_authorization(self):
        result=api.save_settings({'google_account':'second@example.com'},api.get_settings()['revision'])
        self.assertFalse(result['connected'])
        self.assertFalse(frappe.get_doc(api.DT).get_password('refresh_token',raise_exception=False))
        with self.assertRaises(google.GoogleCalendarConfigError): google._get_access_token()

    def test_changed_secret_invalidates_authorization(self):
        result=api.save_settings({'client_secret':'replacement-secret'},api.get_settings()['revision'])
        self.assertFalse(result['connected'])
        self.assertEqual(frappe.get_doc(api.DT).get_password('client_secret'),'replacement-secret')

    def test_stale_update_rejected(self):
        revision=api.get_settings()['revision']
        api.save_settings({'duration_minutes':40},revision)
        with self.assertRaises(frappe.TimestampMismatchError): api.save_settings({'duration_minutes':50},revision)

    def test_doctor_cannot_read_change_or_connect_site_settings(self):
        frappe.set_user('Guest')
        for call in (api.get_settings,api.connect,api.check_connection,
                     lambda:api.save_settings({'enabled':0},'none'),lambda:api.disconnect('none'),
                     lambda:api.reveal_client_secret('none')):
            with self.assertRaises(frappe.PermissionError):call()

    def test_invalid_url_and_unknown_fields_rejected(self):
        for values in ({'public_url':'https://example.com/other-site'}, {'public_url':'http://example.com'},
                       {'refresh_token':'injected'}, {'google_account':'not-an-email'}):
            with self.assertRaises(frappe.ValidationError):api.save_settings(values,api.get_settings()['revision'])

    def test_disabled_site_never_falls_back_to_legacy_credentials(self):
        api.save_settings({'enabled':0},api.get_settings()['revision'])
        with patch.dict(frappe.conf,google_calendar_client_id='legacy',google_calendar_client_secret='legacy',google_calendar_refresh_token='legacy'):
            with patch.object(google.requests,'post') as post:
                with self.assertRaises(google.GoogleCalendarConfigError):google._get_access_token()
                post.assert_not_called()

    def test_provider_uses_only_site_settings(self):
        with patch.dict(frappe.conf,google_calendar_id='wrong@example.com'):
            self.assertEqual(google._get_conf_value('google_calendar_id'),'clinic@example.com')
            with patch.object(google.requests,'post',return_value=Mock(ok=True,json=lambda:{'access_token':'test'})) as post:
                self.assertEqual(google._get_access_token(),'test')
                self.assertEqual(post.call_args.kwargs['data']['client_id'],'test-client')
                self.assertEqual(post.call_args.kwargs['data']['refresh_token'],'test-refresh')

    def test_connection_check_without_clinic_app(self):
        original_import = builtins.__import__
        def without_clinic(name, *args, **kwargs):
            if name.startswith('clinic_appointments'):
                raise ModuleNotFoundError(name)
            return original_import(name, *args, **kwargs)
        with patch('builtins.__import__', side_effect=without_clinic), \
             patch.object(google.requests, 'post', return_value=Mock(ok=True, json=lambda: {'access_token': 'test'})), \
             patch.object(google.requests, 'get', return_value=Mock(ok=True, json=lambda: {'id': 'clinic@example.com'})):
            self.assertEqual(api.check_connection(), {'connected': True, 'account': 'clinic@example.com'})

    def test_missing_settings_never_uses_legacy_credentials(self):
        with patch.object(api, 'current', return_value=None), \
             patch.dict(frappe.conf, google_calendar_client_id='legacy'), \
             patch.object(google.requests, 'post') as post:
            with self.assertRaises(google.GoogleCalendarConfigError):
                google._get_access_token()
            post.assert_not_called()

    def test_oauth_uses_site_account_and_callback(self):
        with patch.object(frappe.cache,'set_value') as cache:
            result=oauth.authorize_access()
        query=parse_qs(urlsplit(result['url']).query)
        self.assertEqual(query['login_hint'],['clinic@example.com'])
        self.assertEqual(query['redirect_uri'],['https://test-clinic.example.com'+api.CALLBACK])
        self.assertEqual(cache.call_args.args[1]['settings_doctype'],api.DT)

    def test_oauth_rejects_settings_changed_during_consent(self):
        pending={'user':frappe.session.user,'settings_doctype':api.DT,'calendar':api.DT,'revision':'old'}
        with patch.object(frappe.cache,'get_value',return_value=pending),patch.object(frappe.cache,'delete_value'),patch.object(oauth.requests,'post') as post:
            with self.assertRaisesRegex(frappe.ValidationError,'settings changed'):oauth.callback(state='test',code='test')
            post.assert_not_called()

    def test_whatsapp_uses_site_configuration(self):
        with patch.dict(frappe.conf,online_consultation_whatsapp={'enabled':1,'channel':'Other site'}):
            self.assertEqual(notifications._config()['enabled'],0)
            self.assertNotEqual(notifications._config()['channel'],'Other site')

    def test_disconnect_removes_saved_token(self):
        result=api.disconnect(api.get_settings()['revision'])
        self.assertFalse(result['connected'])
        self.assertFalse(frappe.get_doc(api.DT).get_password('refresh_token',raise_exception=False))

    def test_migration_is_idempotent(self):
        api.migrate()
        self.assertEqual(api.get_settings()['google_account'],'clinic@example.com')
        self.assertTrue(api.get_settings()['connected'])

    def test_fresh_site_has_no_account_or_credentials(self):
        from frappe.utils.password import remove_encrypted_password
        frappe.db.delete('Singles', {'doctype':api.DT})
        remove_encrypted_password(api.DT,api.DT)
        with patch.dict(frappe.conf,host_name='https://old.example.com',
                google_calendar_id='old@example.com',google_calendar_client_id='old-client',
                google_calendar_client_secret='old-secret',google_calendar_refresh_token='old-refresh',
                online_consultation_whatsapp={'enabled':1,'channel':'Old WhatsApp','template_name':'old_template'}):
            api.migrate()
        result=api.get_settings()
        self.assertFalse(result['enabled'])
        self.assertFalse(result['google_account'])
        self.assertFalse(result['has_client_secret'])
        self.assertFalse(result['connected'])
        self.assertFalse(result['whatsapp_enabled'])
        for field in ('public_url','client_id','whatsapp_channel','whatsapp_template'):
            self.assertFalse(result[field],field)

    def test_uninitialized_settings_never_use_legacy_accounts(self):
        from frappe.utils.password import remove_encrypted_password
        frappe.db.delete('Singles', {'doctype':api.DT})
        remove_encrypted_password(api.DT,api.DT)
        with patch.dict(frappe.conf,google_calendar_id='old@example.com',
                google_calendar_client_id='old-client',google_calendar_client_secret='old-secret',
                google_calendar_refresh_token='old-refresh',
                online_consultation_whatsapp={'enabled':1,'channel':'Old WhatsApp'}), \
                patch.object(google.requests,'post') as post:
            self.assertIsNotNone(api.current())
            self.assertFalse(google._get_conf_value('google_calendar_id'))
            self.assertFalse(notifications._config()['enabled'])
            self.assertFalse(notifications._config()['channel'])
            with self.assertRaises(google.GoogleCalendarConfigError):google._get_access_token()
            post.assert_not_called()

    def test_oauth_saves_site_token_and_commits_redirect(self):
        scopes=[oauth.CALENDAR_SCOPE,oauth.CALENDAR_METADATA_SCOPE,oauth.MEET_SCOPE]
        pending={'user':frappe.session.user,'settings_doctype':api.DT,'calendar':api.DT,
            'revision':api.get_settings()['revision'],'owner':'clinic@example.com',
            'scopes':scopes,'redirect_uri':oauth.redirect_uri()}
        token=Mock(ok=True,json=lambda:{'access_token':'new-access','refresh_token':'new-refresh','scope':' '.join(scopes)})
        owner=Mock(ok=True,json=lambda:{'id':'clinic@example.com'})
        original_get=frappe.cache.get_value
        def cached(key,*args,**kwargs):
            return pending if key == 'consultation_google_oauth:test' else original_get(key,*args,**kwargs)
        with patch.object(frappe.cache,'get_value',side_effect=cached),patch.object(frappe.cache,'delete_value'), \
                patch.object(oauth.requests,'post',return_value=token),patch.object(oauth.requests,'get',return_value=owner), \
                patch.object(frappe.db,'commit') as commit:
            oauth.callback(state='test',code='test')
            commit.assert_called_once()
        self.assertEqual(frappe.get_doc(api.DT).get_password('refresh_token'),'new-refresh')
        self.assertTrue(api.get_settings()['connected'])
        self.assertEqual(frappe.local.response['location'],'/app/doctor-clinical/settings')

    def test_whatsapp_requires_connected_google(self):
        api.disconnect(api.get_settings()['revision'])
        with self.assertRaisesRegex(frappe.ValidationError,'connect Google'):
            api.save_settings({'whatsapp_enabled':1},api.get_settings()['revision'])

    def test_revoked_google_authorization_has_clear_error(self):
        with patch.object(google,'_get_access_token',side_effect=google.GoogleCalendarAPIError('revoked')):
            with self.assertRaisesRegex(frappe.ValidationError,'reconnect Google'):
                api.check_connection()
