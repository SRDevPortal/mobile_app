"""Confirm the assigned doctor's Google identity for one consultation only."""
import base64
import hashlib
import secrets
from functools import partial
from html import escape
from urllib.parse import urlencode, urlsplit

import frappe
import requests
from frappe.utils import cint, now_datetime
from google.auth.transport.requests import Request as GoogleRequest
from google.auth.exceptions import GoogleAuthError
from google.oauth2 import id_token

from mobile_app import consultation_settings as settings_api
from mobile_app import google_consultation_oauth as oauth
from mobile_app import meeting_recordings as recordings

MEMBER_SCOPE = 'https://www.googleapis.com/auth/meetings.space.created'
PREFIX = 'doctor_'
# Allow minor clock drift without accepting substantially future/expired tokens.
IDENTITY_CLOCK_SKEW_SECONDS = 30


def _settings():
    settings = settings_api.current()
    if not settings or not settings.enabled or not cint(settings.get('recording_enabled')) or not cint(settings.get('doctor_google_join')):
        frappe.throw('Enable recording and doctor Google account confirmation in this site\'s settings.')
    if not settings_api.connected(settings):
        frappe.throw('Ask an administrator to reconnect this site to Google.')
    if MEMBER_SCOPE not in (settings.authorized_scopes or '').split():
        frappe.throw('Save and reconnect Google in Settings to allow consultation co-hosts.')
    return settings


def _session_key():
    sid = frappe.session.get('sid')
    if not sid or sid == 'Guest' or frappe.session.user == 'Guest':
        frappe.throw('Sign in to the clinic app before starting a meeting.', frappe.PermissionError)
    return hashlib.sha256(sid.encode()).hexdigest()


def _same_browser_origin(callback_url):
    """Compare the browser's origin, not an internal reverse-proxy Host header.

    Origin/Referer never select the callback: that URL remains fixed in settings.
    OAuth state is still bound to the authenticated clinic session and PKCE.
    Do not trust arbitrary Forwarded/X-Forwarded-Host headers here.
    """
    request = getattr(frappe.local, 'request', None)
    if request is None:
        return True

    def origin(value, allow_path=False):
        if not isinstance(value, str) or not value or value != value.strip():
            return None
        try:
            parsed = urlsplit(value)
            if (parsed.scheme not in ('http', 'https') or not parsed.hostname
                    or parsed.username is not None or parsed.password is not None
                    or (not allow_path and (parsed.path not in ('', '/') or parsed.query or parsed.fragment))):
                return None
            return (parsed.scheme.lower(), parsed.hostname.lower(),
                    parsed.port or (443 if parsed.scheme.lower() == 'https' else 80))
        except ValueError:
            return None

    expected = origin(callback_url, allow_path=True)
    if not expected:
        return False
    headers = getattr(request, 'headers', {})
    browser_origin = headers.get('Origin')
    if browser_origin is not None:
        return origin(browser_origin) == expected
    referer = headers.get('Referer')
    if referer is not None:
        return origin(referer, allow_path=True) == expected
    # Direct requests without browser headers retain the existing host check.
    return origin(expected[0] + '://' + request.host) == expected


def _appointment(doctype, name, lock=False):
    from mobile_app.api import appointment_calendar as calendar
    context = calendar._context()
    source = calendar._source(doctype, name, lock=lock)
    target = recordings._canonical(source)
    if lock and target is not source:
        target = calendar._source(target.doctype, target.name, lock=True)
    for doc in (source, target):
        if not calendar._can_read(doc, calendar._workflow(doc.doctype, doc.name), context):
            frappe.throw('You cannot start this consultation.', frappe.PermissionError)
    # Permission to browse or approve bookings does not grant host privileges.
    assigned_user = calendar._doctor(target)[2]
    if context[0] != assigned_user and context[0] != 'Administrator' and 'System Manager' not in context[1]:
        frappe.throw('Only the assigned doctor can start this consultation.', frappe.PermissionError)
    state = calendar._workflow(target.doctype, target.name)
    if not calendar._is_online(target) or calendar._status(target, state) not in ('Approved', 'Checked In'):
        frappe.throw('Approve this online consultation before starting it.')
    if calendar._is_future_appointment(target):
        frappe.throw('Start this consultation on its appointment date.')
    from mobile_app.online_meet import _valid_link
    if not _valid_link(target.get('google_meet_link')):
        frappe.throw('This consultation does not have a Google Meet link.')
    return target


def can_start(doc, context):
    """UI hint only; both OAuth endpoints repeat all authorization checks."""
    from mobile_app.api import appointment_calendar as calendar
    settings = settings_api.current()
    if not settings or not settings.enabled or not cint(settings.get('recording_enabled')) or not cint(settings.get('doctor_google_join')):
        return False
    target = recordings._canonical(doc)
    return bool(calendar._is_online(target)
        and calendar._can_read(target, calendar._workflow(target.doctype, target.name), context)
        and calendar._status(target, calendar._workflow(target.doctype, target.name)) in ('Approved', 'Checked In')
        and not calendar._is_future_appointment(target)
        and target.get('google_meet_link')
        and (context[0] == calendar._doctor(target)[2] or context[0] == 'Administrator' or 'System Manager' in context[1]))


@frappe.whitelist(methods=['POST'])
def start(doctype, name):
    from mobile_app import doctor_google_account
    if doctor_google_account.required():
        return doctor_google_account.start_meeting(doctype, name)
    doc = _appointment(doctype, name)
    settings = _settings()
    callback_url = oauth.redirect_uri()
    if not _same_browser_origin(callback_url):
        frappe.throw('Open ' + settings.public_url + '/app/doctor-clinical and sign in as the doctor before starting. Google must return to the same clinic browser session.')
    state = PREFIX + secrets.token_urlsafe(32)
    nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
    frappe.cache.set_value('consultation_doctor_oauth:' + state, {
        'user': frappe.session.user, 'session': _session_key(), 'revision': settings_api.revision(settings),
        'doctype': doc.doctype, 'name': doc.name, 'meet_link': doc.google_meet_link,
        'nonce': nonce, 'verifier': verifier, 'redirect_uri': callback_url,
    }, expires_in_sec=600)
    # No Calendar/Drive access or offline token is requested from the doctor.
    return {'url': 'https://accounts.google.com/o/oauth2/v2/auth?' + urlencode({
        'client_id': settings.client_id, 'redirect_uri': callback_url,
        'response_type': 'code', 'scope': 'openid email', 'prompt': 'select_account',
        'state': state, 'nonce': nonce, 'code_challenge': challenge, 'code_challenge_method': 'S256',
    })}


def _identity(code, pending, settings):
    try:
        response = requests.post(oauth.TOKEN_URL, data={
            'code': code, 'client_id': settings.client_id,
            'client_secret': settings.get_password('client_secret'),
            'redirect_uri': pending['redirect_uri'], 'grant_type': 'authorization_code',
            'code_verifier': pending['verifier'],
        }, timeout=25)
        if not response.ok:
            frappe.throw('Google account confirmation failed. Start the meeting again.')
        credential = response.json().get('id_token')
        if not credential:
            frappe.throw('Google did not return a confirmed identity. Start the meeting again.')
        claims = id_token.verify_oauth2_token(
            credential, partial(GoogleRequest(), timeout=15), settings.client_id,
            clock_skew_in_seconds=IDENTITY_CLOCK_SKEW_SECONDS)
    except (requests.RequestException, GoogleAuthError, ValueError):
        frappe.throw('Google account verification failed. Start the meeting again.')
    if (claims.get('nonce') != pending['nonce'] or not claims.get('sub')
            or claims.get('email_verified') is not True or not claims.get('email')
            or claims.get('azp', settings.client_id) != settings.client_id):
        frappe.throw('Google identity did not match this confirmation. Start the meeting again.', frappe.PermissionError)
    # Store only the confirmed identity on this consultation, never doctor tokens.
    return claims['email'].strip().lower(), claims['sub']


def _enable_host_management(space, token):
    # A saved COHOST member alone does not enable host controls in the call.
    data = recordings._request('PATCH', recordings.MEET + space, token,
        params={'updateMask': 'config.moderation'}, json={'config': {'moderation': 'ON'}})
    if data.get('config', {}).get('moderation') != 'ON':
        raise recordings.GoogleCalendarAPIError('Google did not enable host management. Start the meeting again.')


def _cohost(space, email, token):
    import re
    _enable_host_management(space, token)
    members = recordings._pages(recordings.MEET + space + '/members', 'members', token)
    member = next((m for m in members if m.get('email', '').lower() == email), None)
    if member and member.get('role') == 'COHOST':
        return member['name']
    if member:
        name = member.get('name', '')
        if not re.fullmatch(re.escape(space) + r'/members/[A-Za-z0-9_-]+', name):
            raise recordings.GoogleCalendarAPIError('Google returned an invalid meeting member.')
        data = recordings._request('PATCH', recordings.MEET + name, token,
            params={'updateMask': 'role'}, json={'role': 'COHOST'})
    else:
        data = recordings._request('POST', recordings.MEET + space + '/members', token,
            json={'email': email, 'role': 'COHOST'})
    if data.get('role') != 'COHOST':
        raise recordings.GoogleCalendarAPIError('Google did not confirm co-host access. Start the meeting again.')
    return data.get('name', '')


def callback_response(state, code=None, error=None):
    """Render expected OAuth failures safely when Google navigates the browser."""
    try:
        return finish(state, code=code, error=error)
    except (frappe.ValidationError, frappe.PermissionError):
        frappe.db.rollback()
        from werkzeug.wrappers import Response
        # Do not include provider errors, codes, tokens or the callback URL.
        html = '''<!doctype html><html><head>
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Start consultation again</title></head>
<body style="font:16px system-ui;max-width:640px;margin:60px auto;padding:24px">
<h1>Google account confirmation could not finish</h1>
<p>The confirmation may have expired, been cancelled, or your access may have changed.</p>
<p>Return to your appointment and click <strong>Start meeting</strong> again.
Use the same clinic browser session. Refreshing this page will not restart confirmation.</p>
<p><a href="/app/doctor-clinical/online" rel="noreferrer">Return to online appointments</a></p>
</body></html>'''
        return Response(html, status=400, mimetype='text/html', headers={
            'Cache-Control': 'no-store, private', 'Referrer-Policy': 'no-referrer',
            'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
        })


def finish(state, code=None, error=None):
    """Called only by the existing, authenticated OAuth callback."""
    key = 'consultation_doctor_oauth:' + state
    # Consume state once, including concurrent callback requests.
    with frappe.cache.lock(key + ':lock', timeout=90, blocking_timeout=2):
        pending = frappe.cache.get_value(key)
        if (not pending or pending['user'] != frappe.session.user
                or pending['session'] != _session_key()):
            frappe.throw('Account confirmation expired or belongs to another session. Start the meeting again from the same clinic site.', frappe.PermissionError)
        frappe.cache.delete_value(key)
        if error or not code:
            frappe.throw('Google account confirmation was cancelled. You can start the meeting again.')
        settings = _settings()
        if settings_api.revision(settings) != pending['revision']:
            frappe.throw('Google settings changed. Start the meeting again.')
        doc = _appointment(pending['doctype'], pending['name'], lock=True)
        from mobile_app import doctor_google_account
        if doctor_google_account.required():
            # Old per-meeting OAuth tabs must not bypass the profile verification gate.
            frappe.throw('Use the verified Google account in your doctor profile, then start the meeting again.')
        if doc.google_meet_link != pending['meet_link']:
            frappe.throw('The consultation link changed. Start the meeting again.')
        email, subject = _identity(code, pending, settings)
        try:
            token = recordings._token(settings)
            space = recordings._space(doc.google_meet_link, token)['name']
            # This also validates an existing tracking record's owner and space.
            recordings.prepare_recording(doc, doc.google_meet_link)
            if email != settings.google_account:
                _cohost(space, email, token)
        except (recordings.GoogleCalendarAPIError, recordings.GoogleCalendarConfigError) as exc:
            frappe.throw(str(exc))
        from mobile_app.api import appointment_calendar as calendar
        key_name = calendar._key(doc.doctype, doc.name)
        if frappe.db.exists(recordings.DT, key_name):
            frappe.db.set_value(recordings.DT, key_name, {
                'doctor_join_user': frappe.session.user, 'doctor_google_email': email,
                'doctor_google_subject': subject, 'doctor_confirmed_at': now_datetime(),
            })
        # Callback is GET: explicitly persist the verified appointment identity.
        frappe.db.commit()
    from werkzeug.wrappers import Response
    # Google may have multiple accounts open. Show the verified identity before
    # entering Meet rather than claiming to control the account selected in Meet.
    message = ('Automatic recording is enabled. Google starts it when you join as host/co-host.'
               if settings.recording_enabled else 'Meeting recording is disabled in this site\'s settings.')
    html = '<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>Join consultation</title></head><body style="font:16px system-ui;max-width:640px;margin:60px auto;padding:24px">' \
        + '<h1>Your consultation is ready</h1><p>Join Google Meet using <strong>' + escape(email) + '</strong>.</p>' \
        + '<p>Your Google account is confirmed for this consultation. If Meet shows a different account, switch to the email above before joining.</p><p>' + escape(message) + '</p>' \
        + '<p><a style="display:inline-block;background:#0f766e;color:white;padding:14px 20px;border-radius:8px;text-decoration:none" rel="noreferrer" href="' + escape(doc.google_meet_link, quote=True) + '">Join consultation</a></p></body></html>'
    return Response(html, mimetype='text/html', headers={
        'Cache-Control': 'no-store, private', 'Referrer-Policy': 'no-referrer',
        'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
    })
