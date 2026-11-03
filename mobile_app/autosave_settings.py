"""Patient Encounter autosave configuration owned by MobileApp."""
import re

import frappe
from frappe import _
from frappe.utils import cint

SETTINGS = "Healthcare Settings"
ENABLED = "custom_encounter_autosave_enabled"
DELAY = "custom_encounter_autosave_delay_seconds"
DEFAULT_DELAY = 30
MAX_DELAY = 3600


def _stored_values():
    return dict(frappe.db.sql(
        "SELECT field, value FROM `tabSingles` WHERE doctype=%s AND field IN (%s, %s)",
        (SETTINGS, ENABLED, DELAY),
    ))


def _temporary_scripts():
    """Only the temporary SRIAAS autosave override supplied for this feature."""
    for script in frappe.get_all("Client Script", filters={"dt": "Patient Encounter", "enabled": 1, "view": "Form"},
                                 fields=["name", "script"], order_by="modified desc"):
        code = script.script or ""
        if all(marker in code for marker in (
            "const AUTOSAVE_SECONDS =", "state.sriaas_delay_installed",
            "frm.$wrapper.off('.appointment_autosave')",
            "window.location.hostname !== 'sriaas.butest.tech'",
        )):
            yield script


def after_migrate():
    if not frappe.db.exists("DocType", SETTINGS):
        return
    from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

    create_custom_fields({SETTINGS: [
        {"fieldname": "custom_encounter_autosave_section", "label": "Patient Encounter Autosave",
         "fieldtype": "Section Break", "insert_after": "do_not_bill_inpatient_encounters", "module": "MobileApp"},
        {"fieldname": ENABLED, "label": "Enable Autosave", "fieldtype": "Check", "default": "1",
         "insert_after": "custom_encounter_autosave_section", "module": "MobileApp",
         "description": "Automatically save existing draft Appointment encounters after editing stops. Manual Save remains available."},
        {"fieldname": DELAY, "label": "Autosave Delay (seconds)", "fieldtype": "Int", "default": str(DEFAULT_DELAY),
         "insert_after": ENABLED, "module": "MobileApp", "depends_on": ENABLED,
         "mandatory_depends_on": "eval:doc." + ENABLED,
         "description": "Seconds after the last edit (1–3600). Reload open encounter pages after changing these settings."},
    ]}, update=True)

    temporary = list(_temporary_scripts())
    default_delay = DEFAULT_DELAY
    if temporary:
        match = re.search(r"const AUTOSAVE_SECONDS\s*=\s*(\d+)\s*;", temporary[0].script)
        if match and 1 <= int(match[1]) <= MAX_DELAY:
            default_delay = int(match[1])
    # Read raw Singles rows so an explicitly disabled checkbox (0) is preserved.
    current = _stored_values()
    for field, value in ((ENABLED, 1), (DELAY, default_delay)):
        if field not in current:
            frappe.db.set_single_value(SETTINGS, field, value)
    # Keep the old text for rollback, but let the app own the timer again.
    for script in temporary:
        frappe.db.set_value("Client Script", script.name, "enabled", 0)
    if temporary:
        frappe.clear_cache(doctype="Patient Encounter")


def validate(doc, method=None):
    if not cint(doc.get(ENABLED)):
        return
    value = doc.get(DELAY)
    try:
        delay = float(value)
        valid = delay.is_integer() and 1 <= delay <= MAX_DELAY
    except (TypeError, ValueError, OverflowError):
        valid = False
    if not valid:
        frappe.throw(_("Autosave Delay must be a whole number between 1 and 3600 seconds."))


@frappe.whitelist()
def get_settings():
    # Encounter users need only these two values, not access to all settings.
    if frappe.session.user == "Guest" or not frappe.has_permission("Patient Encounter", "read"):
        frappe.throw(_("Patient Encounter access is required."), frappe.PermissionError)
    values = _stored_values()
    delay = cint(values.get(DELAY, DEFAULT_DELAY))
    return {"enabled": bool(cint(values.get(ENABLED, 1))),
            "delay_seconds": delay if 1 <= delay <= MAX_DELAY else DEFAULT_DELAY}
