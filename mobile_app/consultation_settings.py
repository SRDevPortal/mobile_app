"""Per-site settings; credentials are revealed only through an explicit admin action."""
import hashlib

import frappe

DT = 'Online Consultation Settings'
FIELDS = ('enabled','public_url','google_account','client_id','access_type','duration_minutes',
          'recording_enabled','doctor_google_join','recording_folder_id','recording_auto_complete','recording_grace_seconds',
          'whatsapp_enabled','whatsapp_channel','whatsapp_template','whatsapp_language','whatsapp_include_datetime')
CALLBACK = '/api/method/mobile_app.google_consultation_oauth.callback'


def current():
    if not frappe.db.exists('DocType', DT):
        return None
    return frappe.get_doc(DT)


def _admin():
    from mobile_app.clinical_access import require_settings
    require_settings()


def revision(doc):
    return hashlib.sha256(frappe.as_json({**{k:doc.get(k) for k in FIELDS},
        'modified':str(doc.modified),'account':doc.authorized_account}).encode()).hexdigest()


def connected(doc):
    return bool(doc.enabled and doc.authorized_account == doc.google_account
        and doc.authorized_client_id == doc.client_id
        and doc.get_password('refresh_token', raise_exception=False))


@frappe.whitelist()
def get_settings():
    _admin()
    doc = frappe.get_doc(DT)
    return {**{k:doc.get(k) for k in FIELDS}, 'revision':revision(doc),
        'connected':connected(doc), 'authorized_account':doc.authorized_account or '',
        'has_client_secret':bool(doc.get_password('client_secret',raise_exception=False)),
        'callback_url':(doc.public_url or '').rstrip('/') + CALLBACK if doc.public_url else '',
        'site':frappe.local.site,
        'recording_sync_last_run':frappe.cache.get_value('mobile_app_recording_sync_last_run'),
        'scheduler_enabled':bool(frappe.db.get_single_value('System Settings','enable_scheduler')),
        'channels':frappe.get_all('Chat Channel Account',filters={'channel_type':'Interakt','is_active':1},pluck='name')
            if frappe.db.exists('DocType','Chat Channel Account') else []}


@frappe.whitelist(methods=['POST'])
def reveal_client_secret(expected_revision):
    _admin()
    from werkzeug.wrappers import Response
    doc = frappe.get_doc(DT)
    if revision(doc) != expected_revision:
        frappe.throw('Settings changed. Reopen them before viewing the secret.',frappe.TimestampMismatchError)
    return Response(frappe.as_json({'message':{
        'client_secret':doc.get_password('client_secret',raise_exception=False) or ''}}),
        mimetype='application/json',headers={'Cache-Control':'no-store, private'})


@frappe.whitelist(methods=['POST'])
def save_settings(values, expected_revision):
    _admin()
    data = frappe.parse_json(values) if isinstance(values,str) else values
    if not isinstance(data,dict) or set(data) - set(FIELDS) - {'client_secret'}:
        frappe.throw('Invalid consultation settings fields.')
    doc = frappe.get_doc(DT)
    if revision(doc) != expected_revision:
        frappe.throw('Settings changed. Reopen them before saving.',frappe.TimestampMismatchError)
    for field in FIELDS:
        # Accept old browser payloads, but the selected template now owns its format.
        if field in data and field != 'whatsapp_include_datetime':
            doc.set(field,data[field])
    if data.get('client_secret') and data['client_secret'] != '********':
        doc.client_secret = data['client_secret']
    doc.save(ignore_permissions=True)
    return get_settings()


@frappe.whitelist(methods=['POST'])
def connect():
    _admin()
    from mobile_app.google_consultation_oauth import authorize_access
    return authorize_access()


@frappe.whitelist(methods=['POST'])
def check_connection():
    _admin()
    from mobile_app.google_meet import (
        _get_access_token, GoogleCalendarAPIError, GoogleCalendarConfigError,
    )
    import requests
    doc = frappe.get_doc(DT)
    if not connected(doc):
        frappe.throw('Save the settings and connect the selected Google account first.')
    try:
        response = requests.get('https://www.googleapis.com/calendar/v3/calendars/primary',
            headers={'Authorization':'Bearer ' + _get_access_token()},timeout=15)
        if not response.ok or response.json().get('id','').lower() != doc.google_account:
            frappe.throw('The Google connection does not match the selected account. Reconnect Google.')
    except requests.RequestException:
        frappe.throw('Google could not be reached. Try again shortly.')
    except (GoogleCalendarAPIError, GoogleCalendarConfigError):
        frappe.throw('Google authorization is no longer valid. Check the saved credentials and reconnect Google.')
    return {'connected':True,'account':doc.google_account}


@frappe.whitelist()
def templates(channel):
    _admin()
    from wa_chat_hub.interakt.template_selection import get_chat_templates
    rows = get_chat_templates(channel)
    return [{'name':r.get('template_name') or r.get('name'),
             'language':r.get('language_code') or 'en','variable_count':r.get('body_variable_count')} for r in rows
            if r.get('body_variable_count') in (3,5) and not r.get('header_variable_count')]


@frappe.whitelist(methods=['POST'])
def disconnect(expected_revision):
    _admin()
    doc = frappe.get_doc(DT)
    if revision(doc) != expected_revision:
        frappe.throw('Settings changed. Reopen them before disconnecting.',frappe.TimestampMismatchError)
    doc.clear_authorization()
    doc.whatsapp_enabled = 0
    doc.save(ignore_permissions=True)
    return get_settings()


def migrate():
    """Initialize this site without importing account details or credentials."""
    setup_meeting_fields()
    doc = frappe.get_doc(DT)
    if doc.configured:
        return
    # Installation never imports Google Settings, calendar connections or site_config.
    # Account details must be entered explicitly in this site's settings screen.
    doc.save(ignore_permissions=True)


def setup_meeting_fields():
    """Supply encounter storage without requiring the Clinic App's setup code."""
    if not frappe.db.exists('DocType', 'Patient Encounter'):
        return
    meta = frappe.get_meta('Patient Encounter')
    fields = [
        {'fieldname': 'google_meet_link', 'label': 'Google Meet Link', 'fieldtype': 'Data',
         'options': 'URL', 'read_only': 1, 'no_copy': 1, 'allow_on_submit': 1},
        {'fieldname': 'google_calendar_event_id', 'label': 'Google Calendar Event ID',
         'fieldtype': 'Data', 'read_only': 1, 'no_copy': 1, 'allow_on_submit': 1},
    ]
    missing = [field for field in fields if not meta.has_field(field['fieldname'])]
    if missing:
        from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
        create_custom_fields({'Patient Encounter': missing})
