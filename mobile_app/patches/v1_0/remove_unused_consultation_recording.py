"""Retire unused recording schema without deleting historical patient artifacts."""
import frappe


def execute():
    retired = ('Online Consultation Session', 'Online Consultation Recording',
               'Online Consultation Doctor Account')
    # Never discard recordings if this app is migrated on another, previously active site.
    for doctype in retired:
        if frappe.db.table_exists(doctype) and frappe.db.count(doctype):
            frappe.throw(f'Archive existing {doctype} records before removing the retired recording feature.')
    if frappe.db.count('File', {'attached_to_doctype': ['in', list(retired)]}):
        frappe.throw('Archive existing consultation recording attachments before removing this feature.')

    for name in frappe.get_all('Scheduled Job Type',
            filters={'method': 'mobile_app.consultation_recordings.process_pending'}, pluck='name'):
        frappe.delete_doc('Scheduled Job Type', name, force=True, ignore_permissions=True)
    frappe.reload_doc('mobileapp', 'doctype', 'online_consultation_settings')
    frappe.db.delete('Singles', {'doctype': 'Online Consultation Settings', 'field': ['in', [
        'recording_enabled', 'auto_complete', 'recording_storage', 'recording_folder_id',
        'max_recording_mb', 'completion_grace_seconds', 'recording_notice', 'doctor_accounts']]})
    for doctype in retired:
        if frappe.db.exists('DocType', doctype):
            frappe.delete_doc('DocType', doctype, force=True, ignore_permissions=True)
    frappe.clear_cache()
