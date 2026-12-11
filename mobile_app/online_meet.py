"""Google Meet generation inside an authorized online appointment approval."""
from urllib.parse import urlparse

import frappe
import requests
from mobile_app.google_meet import (
    GoogleCalendarAPIError, GoogleCalendarConfigError, ensure_meet_event, configure_meeting_access,
    update_meet_event,
)


def _valid_link(value):
    url = urlparse(value or '')
    return url.scheme == 'https' and url.netloc == 'meet.google.com' and len(url.path.strip('/')) > 0


def reschedule_meeting(doc):
    """Move an approved meeting without creating a new link or sending invitations."""
    from mobile_app.api import appointment_calendar as calendar
    if not calendar._is_online(doc) or not _valid_link(doc.get('google_meet_link')):
        return
    event_id = doc.get('google_calendar_event_id')
    if not event_id:
        # Older Mobile App bookings used this deterministic ID before storing it.
        if doc.doctype != 'Mobile App Appointment':
            frappe.throw('This meeting has no saved Google event ID. Reconnect its event before rescheduling.')
        from mobile_app.google_meet import _event_id
        event_id = _event_id(doc)
    event = frappe._dict(doc.as_dict())
    event.pe_appointment_date = doc.get('pe_appointment_date') or doc.get('appointment_date') or doc.get('encounter_date')
    event.pe_appointment_time = doc.get('pe_appointment_time') or doc.get('appointment_time') or doc.get('encounter_time')
    try:
        update_meet_event(event, event_id)
    except (GoogleCalendarConfigError, GoogleCalendarAPIError, requests.RequestException):
        frappe.throw('Google Meet could not be rescheduled. Check the Google connection and try again.')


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
    from mobile_app import doctor_google_account
    account = doctor_google_account.require_approval(target)
    event_id = target.get('google_calendar_event_id')
    if not _valid_link(link):
        event = frappe._dict(target.as_dict())
        event.pe_appointment_date = target.get('pe_appointment_date') or target.get('appointment_date') or target.get('encounter_date')
        event.pe_appointment_time = target.get('pe_appointment_time') or target.get('appointment_time') or target.get('encounter_time')
        event.pe_practitioner = target.get('pe_practitioner') or target.get('practitioner') or target.get('practitioner_id')
        try:
            result = (ensure_meet_event(event, managed_recording=True)
                      if account else ensure_meet_event(event))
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
    from mobile_app.meeting_recordings import prepare_recording
    prepare_recording(target, link)
    try:
        doctor_google_account.configure_appointment(target, link, account)
    except (GoogleCalendarConfigError, GoogleCalendarAPIError, requests.RequestException):
        frappe.throw('Google could not confirm this doctor’s co-host setup. Approval remains pending and no patient message was queued. Retry after checking the doctor’s Google setup.')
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
        _sync_linked_appointment(target)


def _sync_linked_appointment(encounter):
    """Mirror links only when the optional scheduling record exists and matches."""
    name = encounter.get('encounter_reference')
    if not name or not frappe.db.exists('DocType', 'Clinic Appointment'):
        return
    if frappe.db.get_value('Clinic Appointment', name, 'encounter_reference') != encounter.name:
        frappe.throw('The linked Clinic Appointment belongs to another encounter.')
    meta = frappe.get_meta('Clinic Appointment')
    updates = {field: encounter.get(field) for field in ('google_meet_link', 'google_calendar_event_id')
               if meta.has_field(field) and encounter.get(field)}
    if updates:
        frappe.db.set_value('Clinic Appointment', name, updates, update_modified=False)
