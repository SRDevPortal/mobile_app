"""Restore the doctor account DocType required by Google co-host verification."""
import frappe


DOCTYPE = "Online Consultation Doctor Account"


def execute():
    """Recreate the active doctor-account schema on sites where an old cleanup patch removed it."""
    if not frappe.db.exists("DocType", DOCTYPE):
        frappe.reload_doc("mobileapp", "doctype", "online_consultation_doctor_account", force=True)
    frappe.clear_cache(doctype=DOCTYPE)