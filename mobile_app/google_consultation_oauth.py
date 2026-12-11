"""Shared-calendar OAuth with session-bound state and a public callback URL."""
import secrets
from urllib.parse import urlencode, urlsplit, quote

import frappe
import requests
from mobile_app.consultation_settings import current, revision, DT

MEET_SCOPE = 'https://www.googleapis.com/auth/meetings.space.settings'
CALENDAR_SCOPE = 'https://www.googleapis.com/auth/calendar.events'
CALENDAR_METADATA_SCOPE = 'https://www.googleapis.com/auth/calendar.calendars.readonly'
TOKEN_URL = 'https://oauth2.googleapis.com/token'


def redirect_uri():
    # Frappe get_url adds the development server port, which is not public via ngrok.
    settings = current()
    public = ((settings.public_url if settings else frappe.conf.get('host_name')) or '').rstrip('/')
    parsed = urlsplit(public)
    if parsed.scheme != 'https' or not parsed.netloc or parsed.query or parsed.fragment:
        frappe.throw('Configure the public HTTPS host_name before connecting Google.')
    return public + '/api/method/mobile_app.google_consultation_oauth.callback'


@frappe.whitelist()
def authorize_access(g_calendar: str = None, reauthorize: bool = False):
    site_settings = current()
    use_site = site_settings and (not g_calendar or g_calendar in (DT,frappe.conf.get('google_calendar_connection')))
    if not use_site and g_calendar != frappe.conf.get('google_calendar_connection'):
        from frappe.integrations.doctype.google_calendar.google_calendar import authorize_access as original
        return original(g_calendar, reauthorize)
    from mobile_app.clinical_access import require_settings
    require_settings()
    calendar = site_settings if use_site else frappe.get_doc('Google Calendar', g_calendar)
    if use_site:
        calendar.flags.ignore_permissions = True  # require_settings already checked all three roles
    else:
        calendar.check_permission('write')
    settings = site_settings if use_site else calendar.validate()
    if not (calendar.enabled if use_site else calendar.enable):
        frappe.throw('Enable the consultation calendar first.')
    if not settings.client_id or not settings.get_password('client_secret',raise_exception=False):
        frappe.throw('Save the Google OAuth Client ID and Client Secret first.')
    callback_url = redirect_uri()
    state = secrets.token_urlsafe(32)
    scopes = [CALENDAR_SCOPE, CALENDAR_METADATA_SCOPE]
    if use_site or frappe.conf.get('google_meet_access_type') == 'OPEN':
        scopes.append(MEET_SCOPE)
    if use_site and site_settings.get('recording_enabled'):
        from mobile_app.meeting_recordings import authorization_scopes
        scopes = sorted(set(scopes) | authorization_scopes(site_settings))
    owner = site_settings.google_account if use_site else frappe.conf.get('google_calendar_id')
    frappe.cache.set_value('consultation_google_oauth:' + state, {
        'user': frappe.session.user, 'calendar': calendar.name, 'redirect_uri': callback_url,
        'scopes': scopes, 'owner': owner,
        'settings_doctype':DT if use_site else 'Google Calendar',
        'revision':revision(site_settings) if use_site else None,
    }, expires_in_sec=600)
    return {'url': 'https://accounts.google.com/o/oauth2/v2/auth?' + urlencode({
        'client_id': settings.client_id, 'redirect_uri': callback_url,
        'response_type': 'code', 'access_type': 'offline', 'prompt': 'consent',
        'include_granted_scopes': 'true', 'scope': ' '.join(scopes),
        'state': state, 'login_hint': owner or '',
    })}


@frappe.whitelist()
def callback(state=None, code=None, error=None, **kwargs):
    if isinstance(state, str) and state.startswith('doctor_profile_'):
        from mobile_app.doctor_google_account import callback_response
        return callback_response(state, code=code, error=error)
    if isinstance(state, str) and state.startswith('doctor_'):
        from mobile_app.consultation_join import callback_response
        return callback_response(state, code=code, error=error)
    from mobile_app.clinical_access import require_settings
    require_settings()
    key = 'consultation_google_oauth:' + (state or '')
    pending = frappe.cache.get_value(key)
    if not pending or pending['user'] != frappe.session.user:
        frappe.throw('Google authorization expired or belongs to another session. Start again.', frappe.PermissionError)
    frappe.cache.delete_value(key)
    if error or not code:
        frappe.throw('Google authorization was not completed. Start again from the consultation calendar.')
    use_site = pending.get('settings_doctype') == DT
    calendar = frappe.get_doc(DT) if use_site else frappe.get_doc('Google Calendar', pending['calendar'])
    if use_site:
        calendar.flags.ignore_permissions = True  # require_settings already checked all three roles
    else:
        calendar.check_permission('write')
    if use_site and revision(calendar) != pending['revision']:
        frappe.throw('Consultation settings changed during authorization. Connect Google again.')
    settings = calendar if use_site else calendar.validate()
    response = requests.post(TOKEN_URL, data={
        'code': code, 'client_id': settings.client_id,
        'client_secret': settings.get_password('client_secret'),
        'redirect_uri': pending['redirect_uri'], 'grant_type': 'authorization_code',
    }, timeout=30)
    if not response.ok:
        frappe.throw('Google could not complete authorization. Start again from the consultation calendar.')
    tokens = response.json()
    if not tokens.get('refresh_token') or not tokens.get('access_token'):
        frappe.throw('Google did not grant offline access. Reconnect and grant the requested permissions.')
    if not set(pending['scopes']).issubset(set(tokens.get('scope', '').split())):
        frappe.throw('Allow all requested Calendar and Meet permissions, then reconnect.')
    # The login hint is not an identity check. Confirm the selected Google owner.
    owner = requests.get('https://www.googleapis.com/calendar/v3/calendars/primary',
        headers={'Authorization': 'Bearer ' + tokens['access_token']}, timeout=15)
    if not owner.ok or owner.json().get('id', '').lower() != (pending['owner'] or '').lower():
        frappe.throw('Connect the configured shared Google account: ' + (pending['owner'] or ''))
    calendar.refresh_token = tokens['refresh_token']
    if use_site:
        calendar.authorized_account = pending['owner']
        calendar.authorized_client_id = settings.client_id
        calendar.authorized_scopes = tokens.get('scope', '')
        calendar.flags.saving_google_authorization = True
    else:
        calendar.google_calendar_id = pending['owner']
    calendar.save()
    # Google redirects with GET; Frappe otherwise rolls this transaction back.
    frappe.db.commit()
    frappe.local.response['type'] = 'redirect'
    frappe.local.response['location'] = '/app/doctor-clinical/settings' if use_site else '/app/google-calendar/' + quote(calendar.name, safe='')
