"""Google Meet generation inside an authorized online appointment approval."""
from urllib.parse import urlparse

import frappe
import requests
from clinic_appointments.integrations.google_calendar import (
    GoogleCalendarAPIError, GoogleCalendarConfigError, ensure_meet_event, configure_meeting_access,
)


def _valid_link(value):
    url = urlparse(value or '')
    return url.scheme == 'https' and url.netloc == 'meet.google.com' and len(url.path.strip('/')) > 0


def ensure_approval_meeting(doc, context):
    from mobile_app.api import appointment_calendar as calendar
    if not calendar._is_online(doc):
        return
    target = doc
    if doc.doctype == 'Mobile App Appointment' and doc.get('patient_encounter'):
        target = calendar._source('Patient Encounter', doc.patient_encounter, lock=True)
        if not calendar._is_online(target) or not calendar._can_read(target, calendar._workflow(target.doctype,target.name), context):
            frappe.throw('You cannot create a meeting for the linked encounter.', frappe.PermissionError)
    link = target.get('google_meet_link') or doc.get('google_meet_link')
    event_id = target.get('google_calendar_event_id')
    if not _valid_link(link):
        event = frappe._dict(target.as_dict())
        event.pe_appointment_date = target.get('pe_appointment_date') or target.get('appointment_date') or target.get('encounter_date')
        event.pe_appointment_time = target.get('pe_appointment_time') or target.get('appointment_time') or target.get('encounter_time')
        event.pe_practitioner = target.get('pe_practitioner') or target.get('practitioner') or target.get('practitioner_id')
        try:
            result = ensure_meet_event(event)
        except GoogleCalendarConfigError:
            frappe.throw('Google Calendar is not connected. Ask an administrator to connect the consultation calendar, then approve again. The appointment is still pending.')
        except (GoogleCalendarAPIError, requests.RequestException):
            frappe.throw('Google Meet could not be generated yet. Please retry approval shortly. If this continues, ask an administrator to check the Google Calendar connection. The appointment is still pending.')
        link, event_id = result.get('meet_link'), result.get('event_id')
        if not _valid_link(link):
            frappe.throw('Google did not return a valid Meet link. The appointment is still pending; please retry approval.')
    try:
        configure_meeting_access(link)
    except (GoogleCalendarConfigError, GoogleCalendarAPIError, requests.RequestException):
        frappe.throw('Google Meet direct entry could not be enabled. Ask an administrator to authorize Google Meet settings access. The appointment is still pending.')
    updates = {'google_meet_link': link}
    if event_id and target.meta.has_field('google_calendar_event_id'):
        updates['google_calendar_event_id'] = event_id
    if target.doctype == 'Mobile App Appointment':
        updates['consultation_type'] = link
    frappe.db.set_value(target.doctype, target.name, updates, update_modified=False)
    target.update(updates)
    if target is not doc:
        frappe.db.set_value(doc.doctype,doc.name,{'google_meet_link':link,'consultation_type':link},update_modified=False)
        doc.update({'google_meet_link':link,'consultation_type':link})
    if target.doctype == 'Patient Encounter':
        from clinic_appointments.api.encounter_sync import _sync_google_fields_back_to_appointment
        _sync_google_fields_back_to_appointment(target)
