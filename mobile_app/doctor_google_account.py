"""Site-local doctor identity and recording readiness; never store doctor tokens."""
import base64
import hashlib
import secrets
import uuid
from datetime import datetime, timezone
from html import escape
from urllib.parse import urlencode, urlsplit

import frappe
from frappe.utils import cint, now_datetime, validate_email_address

from mobile_app import consultation_settings as settings_api
from mobile_app import consultation_join as join
from mobile_app import meeting_recordings as recordings
from mobile_app.google_meet import ensure_meet_event

DT = 'Online Consultation Doctor Account'
PREFIX = 'doctor_profile_'


def required(settings=None):
    settings = settings if settings is not None else settings_api.current()
    return bool(settings and settings.enabled and cint(settings.get('doctor_google_join')))


def binding(settings):
    return hashlib.sha256(frappe.as_json({key: settings.get(key) for key in
        ('google_account', 'client_id', 'public_url')}).encode()).hexdigest()


def _doctor(practitioner, online=False, write=False, lock=False):
    from mobile_app.api.doctor_directory import _practitioner
    doc = _practitioner(practitioner)
    if lock:
        frappe.db.sql('SELECT name FROM `tabHealthcare Practitioner` WHERE name=%s FOR UPDATE', (doc.name,))
        doc.reload()
    if write:
        doc.check_permission('write')
    if online and (doc.status != 'Active' or not cint(doc.get('custom_accept_online_appointments'))):
        frappe.throw('Enable online appointments for this active doctor first.')
    return doc


def _row(practitioner):
    if not frappe.db.table_exists(DT):
        return None
    return frappe.db.get_value(DT, practitioner, '*', as_dict=True)


def _revision(row):
    return str(row.modified) if row else ''


def status(practitioner, settings=None):
    """Internal serializer; callers enforce appointment/profile read access."""
    settings = settings if settings is not None else settings_api.current()
    row = _row(practitioner)
    profile = frappe.db.get_value('Healthcare Practitioner', practitioner,
        ['user_id', 'status', 'custom_accept_online_appointments', 'custom_accept_opd_appointments',
         'op_consulting_charge', 'custom_online_consulting_charge', 'modified'], as_dict=True) or {}
    verified = bool(row and row.verified_subject
                    and settings and row.connection_binding == binding(settings))
    needed = required(settings)
    connected = bool(needed and settings_api.connected(settings))
    available = bool(profile.get('status') == 'Active' and cint(profile.get('custom_accept_online_appointments')))
    ready = bool(verified and connected and cint(settings.get('recording_enabled')) and available)
    if not needed:
        message = 'Doctor co-host verification is not enabled in this site’s consultation settings.'
    elif not connected or not cint(settings.get('recording_enabled')):
        message = 'Configure and connect Google recording in Settings before verifying doctor co-hosts.'
    elif not available:
        message = 'Enable online appointments for this active doctor before approving consultations.'
    elif not verified:
        message = 'Verify this doctor’s Google co-host email before approving online appointments.'
    else:
        message = 'Google email verified. Online appointments can be approved. Join Meet using this Google account; automatic recording is configured on approval.'
    return {'required': needed, 'email': row.google_email if row else '',
            'verified': verified, 'ready': ready,
            'state': 'Ready for approval' if ready else 'Google email verified' if verified else 'Email verification needed',
            'message': message, 'revision': _revision(row),
            'appointment_settings': {'modified': str(profile.get('modified') or ''),
                'accepts_online_appointments': bool(cint(profile.get('custom_accept_online_appointments'))),
                'accepts_opd_appointments': bool(cint(profile.get('custom_accept_opd_appointments'))),
                'op_consulting_charge': profile.get('op_consulting_charge'),
                'online_consulting_charge': profile.get('custom_online_consulting_charge')},
            'can_verify': bool(profile and frappe.has_permission(
                doc=frappe.get_doc('Healthcare Practitioner', practitioner), ptype='write')),
            'tested_at': row.recording_test_passed_at if verified else None,
            'test_link': row.test_meet_link if verified and row else '',
            'test_message': row.test_message if row else ''}


@frappe.whitelist()
def get_status(practitioner):
    return status(_doctor(practitioner).name)


@frappe.whitelist(methods=['POST'])
def save_email(practitioner, email, expected_revision):
    doc = _doctor(practitioner, write=True, lock=True)
    row = _row(doc.name)
    if str(expected_revision or '') != _revision(row):
        frappe.throw('Google setup changed. Refresh this doctor profile.', frappe.TimestampMismatchError)
    email = (email or '').strip().lower()
    if not email or validate_email_address(email, throw=True) != email:
        frappe.throw('Enter one valid Google account email.')
    if row and row.google_email == email:
        return status(doc.name)
    account = frappe.get_doc(DT, doc.name) if row else frappe.new_doc(DT)
    account.practitioner = doc.name
    account.google_email = email
    for field in ('verified_subject', 'verified_user', 'verified_at', 'connection_binding',
                  'recording_test_passed_at', 'test_event_id', 'test_space', 'test_meet_link',
                  'test_started_at', 'test_message'):
        account.set(field, None)
    account.save(ignore_permissions=True)
    return status(doc.name)


@frappe.whitelist(methods=['POST'])
def verify(practitioner, expected_revision, appointment_settings=None):
    draft = frappe.parse_json(appointment_settings) if isinstance(appointment_settings, str) else appointment_settings
    if draft is not None:
        allowed = {'doctor_modified', 'opd_enabled', 'online_enabled', 'op_consulting_charge',
                   'online_consulting_charge', 'metrics_modified'}
        if (not isinstance(draft, dict) or set(draft) - allowed
                or not {'doctor_modified', 'opd_enabled', 'online_enabled'}.issubset(draft)
                or str(draft.get('online_enabled')) != '1' or str(draft.get('opd_enabled')) not in {'0', '1'}):
            frappe.throw('Enable Online and enter valid appointment settings before verification.')
    doc = _doctor(practitioner, online=draft is None, write=True)
    if doc.status != 'Active':
        frappe.throw('Activate this doctor before verifying online appointments.')
    if draft is not None:
        from mobile_app.api.doctor_directory import _check_modified
        _check_modified(doc, draft.get('doctor_modified'))
    settings = join._settings()
    row = _row(doc.name)
    if not row or _revision(row) != str(expected_revision):
        frappe.throw('Save the Google email and refresh the doctor profile first.')
    callback = join.oauth.redirect_uri()
    request = getattr(frappe.local, 'request', None)
    if request and request.host.lower() != urlsplit(callback).netloc.lower():
        frappe.throw('Open ' + settings.public_url + '/app/doctor-clinical/doctors to verify in the same browser session.')
    state, nonce, verifier = PREFIX + secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
    frappe.cache.set_value('consultation_profile_oauth:' + state, {
        'user': frappe.session.user, 'session': join._session_key(), 'practitioner': doc.name,
        'email': row.google_email, 'account_revision': _revision(row),
        'revision': settings_api.revision(settings), 'nonce': nonce,
        'verifier': verifier, 'redirect_uri': callback, 'appointment_settings': draft,
    }, expires_in_sec=600)
    return {'url': 'https://accounts.google.com/o/oauth2/v2/auth?' + urlencode({
        'client_id': settings.client_id, 'redirect_uri': callback, 'response_type': 'code',
        'scope': 'openid email', 'prompt': 'select_account', 'login_hint': row.google_email,
        'state': state, 'nonce': nonce, 'code_challenge': challenge, 'code_challenge_method': 'S256'})}


def _finish(state, code=None, error=None):
    key = 'consultation_profile_oauth:' + state
    with frappe.cache.lock(key + ':lock', timeout=90, blocking_timeout=2):
        pending = frappe.cache.get_value(key)
        if not pending or pending['user'] != frappe.session.user or pending['session'] != join._session_key():
            frappe.throw('Verification expired or belongs to another session.', frappe.PermissionError)
        frappe.cache.delete_value(key)
        if error or not code:
            frappe.throw('Google verification was cancelled. Try again from the doctor profile.')
        draft = pending.get('appointment_settings')
        doc = _doctor(pending['practitioner'], online=draft is None, write=True, lock=True)
        if doc.status != 'Active':
            frappe.throw('This doctor is no longer active. Review the profile and retry.')
        settings = join._settings()
        row = _row(doc.name)
        if (not row or _revision(row) != pending['account_revision']
                or settings_api.revision(settings) != pending['revision']):
            frappe.throw('Doctor email or Google settings changed. Start verification again.')
        email, subject = join._identity(code, pending, settings)
        if email != row.google_email:
            frappe.throw('The selected Google account does not match the saved doctor email.')
        if draft is not None:
            # Apply only the user's captured choices, after verified identity.
            # The normal setter rechecks write access, prices and profile revision.
            from mobile_app.api.doctor_directory import set_appointment_modes
            set_appointment_modes(practitioner_id=doc.name, **draft)
        # Audit who performed setup; this is not a mapping to the doctor's clinic login.
        frappe.db.set_value(DT, doc.name, {'verified_subject': subject, 'verified_user': frappe.session.user,
            'verified_at': now_datetime(), 'connection_binding': binding(settings),
            'recording_test_passed_at': None, 'test_event_id': None, 'test_space': None,
            'test_meet_link': None, 'test_started_at': None, 'test_message': ''})
        frappe.db.commit()
    return 'Google email verified. ' + ('Appointment settings saved automatically. ' if draft is not None else '') + 'You can now approve online appointments. Join consultations using this verified Google account.'


def callback_response(state, code=None, error=None):
    from werkzeug.wrappers import Response
    try:
        message, code_status = _finish(state, code, error), 200
    except (frappe.ValidationError, frappe.PermissionError):
        frappe.db.rollback()
        message, code_status = 'Google verification could not finish. Use the saved Google email and start verification again from your doctor profile.', 400
    return Response('<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>Doctor Google verification</title></head>'
        '<body style="font:16px system-ui;max-width:640px;margin:60px auto;padding:24px"><h1>Doctor Google verification</h1><p>'
        + escape(message) + '</p><a href="/app/doctor-clinical/doctors">Return to Doctors</a></body></html>',
        status=code_status, mimetype='text/html', headers={'Cache-Control': 'no-store, private',
        'Referrer-Policy': 'no-referrer', 'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"})


def _verified(practitioner, ready=False):
    settings = join._settings()
    current = status(practitioner, settings)
    if not current['verified'] or (ready and not current['ready']):
        frappe.throw(current['message'])
    return settings, _row(practitioner)


@frappe.whitelist(methods=['POST'])
@recordings._google_action
def start_test(practitioner):
    doc = _doctor(practitioner, online=True, write=True, lock=True)
    settings, row = _verified(doc.name)
    token = recordings._token(settings)
    if row.test_space and row.test_meet_link:
        return {'url': row.test_meet_link, 'email': row.google_email}
    if settings.recording_folder_id:
        recordings._folder(settings.recording_folder_id, token)
    event_id = uuid.uuid4().hex
    now = datetime.now(timezone.utc)
    # Save the deterministic retry target before calling Google.
    event_id = row.test_event_id or event_id
    frappe.db.set_value(DT, doc.name, {'test_event_id': event_id})
    frappe.db.commit()
    local_now = now_datetime()
    data = ensure_meet_event(frappe._dict(doctype=DT, name=event_id,
        google_calendar_event_id=event_id, patient_name='Doctor recording verification (no patients)',
        pe_practitioner=doc.name, pe_appointment_date=local_now.date(),
        pe_appointment_time=local_now.time()), managed_recording=True)
    link = data.get('meet_link')
    if not link:
        raise recordings.GoogleCalendarAPIError('Google is preparing the test meeting. Click Run recording test again shortly.')
    space = recordings._space(link, token)['name']
    join._enable_host_management(space, token)
    if row.google_email != settings.google_account:
        join._cohost(space, row.google_email, token)
    recordings._enable(space, token)
    # Recheck after the external request; an email change must not inherit this test.
    _doctor(practitioner, online=True, write=True, lock=True)
    latest = _row(practitioner)
    if (latest.google_email != row.google_email or latest.verified_subject != row.verified_subject
            or latest.verified_at != row.verified_at
            or latest.connection_binding != binding(join._settings())):
        frappe.throw('Doctor Google identity changed. Start a new test.')
    frappe.db.set_value(DT, doc.name, {'test_space': space, 'test_meet_link': link,
        'test_started_at': now.isoformat(), 'test_message': 'Join alone as the verified Google account in desktop Chrome. Do not start recording manually. Leave after recording starts, then check the test result.'})
    return {'url': link, 'email': row.google_email}


@frappe.whitelist(methods=['POST'])
@recordings._google_action
def check_test(practitioner):
    doc = _doctor(practitioner, online=True, write=True, lock=True)
    settings, row = _verified(doc.name)
    if not row.test_space:
        frappe.throw('Run the doctor recording test first.')
    token = recordings._token(settings)
    space = recordings._space(row.test_meet_link, token)
    if space['name'] != row.test_space:
        frappe.throw('The test meeting changed. Verify the doctor account again.')
    config = space.get('config', {})
    auto_on = config.get('artifactConfig', {}).get('recordingConfig', {}).get('autoRecordingGeneration') == 'ON'
    members = recordings._pages(recordings.MEET + row.test_space + '/members', 'members', token)
    cohost = row.google_email == settings.google_account or any(
        m.get('email', '').lower() == row.google_email and m.get('role') == 'COHOST' for m in members)
    passed = False
    message = 'No successful doctor-only recording found. This optional test does not block approval. Join the test using the verified email in desktop Chrome and check the recording indicator.'
    if auto_on and cohost and config.get('moderation') == 'ON':
        conferences = recordings._pages(recordings.MEET + 'conferenceRecords', 'conferenceRecords', token,
            {'filter': f'space.name = "{row.test_space}" AND start_time >= "{row.test_started_at}"'})
        for conference in conferences:
            people = recordings._pages(recordings.MEET + conference['name'] + '/participants', 'participants', token)
            if not people or any(p.get('signedinUser', {}).get('user') != 'users/' + row.verified_subject for p in people):
                continue  # An organizer joining must never make an external doctor's test pass.
            videos = recordings._pages(recordings.MEET + conference['name'] + '/recordings', 'recordings', token)
            for video in videos:
                if video.get('state') in ('STARTED', 'ENDED'):
                    message = 'Google detected a recording. Leave the test and wait for Google to generate its video, then check again.'
                if video.get('state') == 'FILE_GENERATED':
                    recordings._preserve(video, settings.recording_folder_id, token)
                    passed = True
    if passed:
        frappe.db.set_value(DT, doc.name, 'recording_test_passed_at', now_datetime())
        message = 'Recording test passed: Google generated the doctor-only video and its Drive destination was checked.'
    elif not auto_on or not cohost or config.get('moderation') != 'ON':
        frappe.db.set_value(DT, doc.name, 'recording_test_passed_at', None)
    frappe.db.set_value(DT, doc.name, 'test_message', message)
    return status(doc.name)


def require_approval(doc):
    if not required():
        return None
    from mobile_app.api.appointment_calendar import _doctor as appointment_doctor
    practitioner = appointment_doctor(doc)[0]
    # Serialize email changes with approval so we never approve with stale identity.
    frappe.db.sql('SELECT name FROM `tabHealthcare Practitioner` WHERE name=%s FOR UPDATE', (practitioner,))
    _, row = _verified(practitioner, ready=True)
    if (not frappe.db.get_value('Healthcare Practitioner', practitioner, 'custom_accept_online_appointments')
            or frappe.db.get_value('Healthcare Practitioner', practitioner, 'status') != 'Active'):
        frappe.throw('This doctor is not accepting online appointments.')
    return row


def configure_appointment(doc, link, account):
    if not account:
        return
    settings = join._settings()
    token = recordings._token(settings)
    space = recordings._space(link, token)['name']
    join._enable_host_management(space, token)
    if account.google_email != settings.google_account:
        join._cohost(space, account.google_email, token)
    recordings._enable(space, token)
    # The clinic owner remains the organizer; no doctor refresh token is used.


def start_meeting(doctype, name):
    doc = join._appointment(doctype, name, lock=True)
    account = require_approval(doc)
    try:
        configure_appointment(doc, doc.google_meet_link, account)
    except (recordings.GoogleCalendarAPIError, recordings.GoogleCalendarConfigError) as exc:
        frappe.throw(str(exc))
    return {'url': doc.google_meet_link, 'email': account.google_email}
