"""One durable WhatsApp notification per approved online appointment.

Dispatch starts after commit. Uncertain provider outcomes are never auto-retried.
"""
from functools import partial
import re

import frappe
from frappe.utils import cint, formatdate, get_time, now_datetime

DT = 'Online Consultation Notification'


def _template_includes_datetime(settings):
    """Read the chosen template's format, never a manually selected variable count."""
    channel = settings.whatsapp_channel
    if channel and frappe.db.exists('Chat Channel Account', channel):
        account = frappe.get_doc('Chat Channel Account', channel)
        for row in account.get('interakt_template_catalog') or []:
            if (row.template_name == settings.whatsapp_template
                    and row.language_code == (settings.whatsapp_language or 'en')):
                return cint(row.body_variable_count) == 5
    return False


def _config():
    from mobile_app.consultation_settings import current
    settings = current()
    if settings:
        return {'enabled':int(bool(settings.enabled and settings.whatsapp_enabled)),
            'channel':settings.whatsapp_channel, 'template_name':settings.whatsapp_template,
            'language':settings.whatsapp_language, 'include_datetime':_template_includes_datetime(settings)}
    return frappe.conf.get('online_consultation_whatsapp') or {}


def queue_approval(doc, workflow):
    from mobile_app.api.appointment_calendar import _is_online
    if not _is_online(doc) or frappe.db.exists(DT, workflow.name):
        return
    data = _notification_data(doc, workflow)
    frappe.get_doc(data).insert(ignore_permissions=True)
    if data['status'] == 'Queued':
        frappe.db.after_commit.add(partial(dispatch, workflow.name))


def _notification_data(doc, workflow):
    from mobile_app.api.appointment_calendar import _doctor
    config = _config()
    phone = doc.get('sr_pe_mobile') or doc.get('mobile_number')
    if not phone and doc.get('patient'):
        phone = frappe.db.get_value('Patient', doc.patient, 'mobile')
    doctor = re.sub(r'^dr\.?\s+', '', _doctor(doc)[1] or '', flags=re.I)
    date = doc.get('pe_appointment_date') or doc.get('appointment_date') or doc.get('encounter_date')
    time = doc.get('pe_appointment_time') or doc.get('appointment_time') or doc.get('encounter_time')
    values = [doc.get('patient_name') or 'Patient', doctor]
    if cint(config.get('include_datetime',1)):
        values += [formatdate(date, 'dd MMM yyyy'), get_time(time).strftime('%I:%M %p')]
    values.append(doc.google_meet_link)
    reason = ''
    if not cint(config.get('enabled')) or not all(config.get(k) for k in ('channel', 'template_name')):
        reason = 'Consultation WhatsApp template is not enabled.'
    elif not phone:
        reason = 'Patient mobile number is missing.'
    return {'doctype': DT, 'appointment_key': workflow.name,
        'reference_doctype': doc.doctype, 'reference_name': doc.name,
        'status': 'Skipped' if reason else 'Queued', 'last_error': reason,
        'channel': config.get('channel'), 'template_name': config.get('template_name'),
        'language': config.get('language') or 'en', 'attempts': 0,
        'payload': frappe.as_json({'phone': phone, 'values': values})}


def requeue(doc, workflow, expected_attempts):
    """Caller holds notification and appointment locks and has checked access."""
    record = frappe.get_doc(DT, workflow.name)
    if record.status in ('Queued', 'Sending'):
        frappe.throw('This WhatsApp message is already queued or sending.')
    if record.status == 'Unknown':
        frappe.throw('Check WhatsApp Hub to confirm the previous delivery before resending.')
    if cint(expected_attempts) != cint(record.attempts):
        frappe.throw('The WhatsApp message changed. Reopen the appointment and try again.', frappe.TimestampMismatchError)
    if not doc.get('google_meet_link'):
        frappe.throw('This appointment does not have a consultation link.')
    data = _notification_data(doc, workflow)
    if data['status'] != 'Queued':
        frappe.throw(data['last_error'])
    # Preserve cumulative attempts and the previous Chat Message in the audit trail.
    record.add_comment('Comment', text='WhatsApp resend requested by ' + frappe.utils.escape_html(frappe.session.user)
                       + '. Previous message: ' + frappe.utils.escape_html(record.chat_message or 'none'))
    for key in ('status', 'last_error', 'channel', 'template_name', 'language', 'payload'):
        record.set(key, data[key])
    record.chat_message = None
    record.provider_message_id = None
    record.save(ignore_permissions=True)
    frappe.db.after_commit.add(partial(dispatch, workflow.name))


def dispatch(name):
    try:
        frappe.enqueue('mobile_app.consultation_notifications.deliver', name=name, queue='short')
    except Exception:
        frappe.log_error(frappe.get_traceback(), 'Consultation notification dispatch failed')


def process_pending():
    for row in frappe.get_all(DT, filters={'status': ['in', ['Queued', 'Sending', 'Sent', 'Delivered']]},
                             fields=['name', 'status', 'modified'], order_by='modified asc', limit_page_length=100):
        if row.status == 'Queued':
            frappe.enqueue('mobile_app.consultation_notifications.deliver', name=row.name,
                           queue='short', enqueue_after_commit=True)
        elif row.status == 'Sending' and (now_datetime() - row.modified).total_seconds() > 300:
            # Lock and recheck so an in-flight completion cannot be overwritten.
            status = frappe.db.get_value(DT, row.name, 'status', for_update=True)
            if status == 'Sending':
                frappe.db.set_value(DT, row.name, {'status': 'Unknown',
                    'last_error': 'Delivery interrupted; check WhatsApp Hub before resending.'})
        elif row.status in ('Sent', 'Delivered'):
            message = frappe.db.get_value(DT, row.name, 'chat_message')
            status = frappe.db.get_value('Chat Message', message, 'delivery_status') if message else None
            updates = {'modified': now_datetime()}
            if status in ('Delivered', 'Read', 'Failed'):
                updates['status'] = status
            frappe.db.set_value(DT, row.name, updates)


def deliver(name):
    from mobile_app.api.appointment_calendar import _source, _workflow, _status, _is_online
    from wa_chat_hub.token_notifications import prepare, send
    from wa_chat_hub.delivery_outcomes import PatientTemplateNotSentError
    frappe.db.get_value(DT, name, 'name', for_update=True)
    record = frappe.get_doc(DT, name)
    if record.status != 'Queued':
        return
    config = _config()
    data = frappe.parse_json(record.payload)
    doc = _source(record.reference_doctype, record.reference_name, lock=True)
    reason = ''
    if (not cint(config.get('enabled')) or config.get('channel') != record.channel
            or config.get('template_name') != record.template_name
            or (config.get('language') or 'en') != record.language
            or len(data.get('values') or []) != (5 if cint(config.get('include_datetime',1)) else 3)):
        reason = 'Consultation WhatsApp configuration changed.'
    elif (not _is_online(doc) or _status(doc, _workflow(doc.doctype, doc.name)) not in ('Approved', 'Checked In')
          or doc.get('google_meet_link') != data['values'][-1]):
        reason = 'Appointment or meeting changed before the notification was sent.'
    if reason:
        frappe.db.set_value(DT, name, {'status': 'Skipped', 'last_error': reason})
        frappe.db.commit()
        return
    attempted = False
    try:
        prepared = prepare(record.channel, data['phone'], data['values'][0], record.template_name,
                           record.language, data['values'], name)
        frappe.db.set_value(DT, name, {'status': 'Sending', 'attempts': record.attempts + 1})
        frappe.db.commit()  # Fence duplicate workers before any message is sent.
        attempted = True
        result = send(prepared, record.channel, 'Online consultation confirmed: ' + data['values'][-1])
        frappe.db.set_value(DT, name, {'status': 'Sent', 'chat_message': result['message'],
            'provider_message_id': result['provider_message_id'], 'last_error': ''})
    except PatientTemplateNotSentError:
        frappe.db.set_value(DT, name, {'status': 'Failed',
            'last_error': 'WhatsApp did not accept the message. Check the template and patient number in WhatsApp Hub.'})
        frappe.log_error(frappe.get_traceback(), 'Consultation notification not sent')
    except Exception:
        frappe.db.set_value(DT, name, {'status': 'Unknown' if attempted else 'Failed',
            'last_error': 'Check WhatsApp Hub before resending.' if attempted else 'Check the WhatsApp template configuration.'})
        frappe.log_error(frappe.get_traceback(), 'Consultation notification delivery failed')
    frappe.db.commit()


def summary(workflow):
    if not workflow.get('name'):
        return None
    record = frappe.db.get_value(DT, workflow.name, ['status', 'last_error', 'chat_message', 'attempts'], as_dict=True)
    if not record:
        return None
    # Read provider receipts directly, including when the periodic scheduler is off.
    if record.status in ('Sent', 'Delivered') and record.chat_message:
        delivery = frappe.db.get_value('Chat Message', record.chat_message, 'delivery_status')
        if delivery in ('Delivered', 'Read', 'Failed'):
            record.status = delivery
            if delivery == 'Failed':
                record.last_error = 'WhatsApp could not deliver the message. Check WhatsApp Hub.'
    sent_at = (frappe.db.get_value('Chat Message', record.chat_message, 'creation')
               if record.chat_message and record.status in ('Sent', 'Delivered', 'Read') else None)
    return {'status': record.status, 'last_error': record.last_error,
            'attempts': cint(record.attempts), 'sent_at': sent_at}
