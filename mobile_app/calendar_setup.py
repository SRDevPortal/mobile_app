"""Idempotent setup for the appointment calendar."""

import frappe


def after_migrate():
    setup_online_roles()
    setup_doctor_profile_permissions()
    for role in ("Appointment Agent", "Appointment Manager", "Appointment Receptionist"):
        if not frappe.db.exists("Role", role):
            frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert(ignore_permissions=True)
    setup_clinical_role_permissions()
    setup_calendar_indexes()
    setup_encounter_status()
    frappe.clear_cache()


def setup_online_roles():
    """Grant access to the scoped page, without granting broad clinical DocType rights."""
    from mobile_app.api.appointment_calendar import ONLINE_ROLES

    for role in sorted(ONLINE_ROLES):
        if not frappe.db.exists("Role", role):
            frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert(ignore_permissions=True)
    if frappe.db.exists("Page", "doctor-clinical"):
        page = frappe.get_doc("Page", "doctor-clinical")
        existing = {row.role for row in page.roles}
        for role in sorted(ONLINE_ROLES - existing):
            page.append("roles", {"role": role})
        if ONLINE_ROLES - existing:
            # Do not export a standard page while applying site permissions.
            page.flags.ignore_mandatory = True
            page.db_update()
            page.update_children()
    frappe.clear_cache()


def setup_doctor_profile_permissions():
    """Enable own-profile editing; query/document hooks enforce doctor ownership."""
    from frappe.permissions import add_permission, update_permission_property
    from mobile_app.api.appointment_calendar import ONLINE_DOCTOR_ROLE

    for doctype, rights in {
        "Healthcare Practitioner": ("read", "write"),
        "Practitioner Schedule": ("read", "write", "create"),
        "Doctor Availability Exception": ("read", "write", "create", "delete"),
    }.items():
        if not frappe.db.exists("DocType", doctype):
            continue
        if not frappe.db.exists("Custom DocPerm", {"parent": doctype, "role": ONLINE_DOCTOR_ROLE,
                "permlevel": 0, "if_owner": 0}):
            add_permission(doctype, ONLINE_DOCTOR_ROLE)
        for right in rights:
            update_permission_property(doctype, ONLINE_DOCTOR_ROLE, 0, right, 1)
        frappe.clear_cache(doctype=doctype)
    frappe.clear_cache()


def setup_encounter_status():
    if not frappe.db.exists("DocType", "Patient Encounter"):
        return
    # The appointment encounter integration is optional on standard Healthcare sites.
    # Do not query a clinic app's custom field until that app has created it.
    if not frappe.get_meta("Patient Encounter").has_field("sr_encounter_type"):
        return
    from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
    from mobile_app.api.appointment_calendar import (
        APPOINTMENT_STATUS_FIELD, RESCHEDULE_DATE_FIELD, WORKFLOW,
    )

    create_custom_fields({"Patient Encounter": [{
        "fieldname": APPOINTMENT_STATUS_FIELD, "label": "Appointment Status",
        "fieldtype": "Select", "options": "\nPending\nApproved\nCancelled\nChecked In\nCompleted",
        "insert_after": "sr_encounter_type", "read_only": 1, "allow_on_submit": 1,
        "no_copy": 1, "in_standard_filter": 1,
        "depends_on": "eval:doc.sr_encounter_type == 'Appointment'",
        "description": "Independent Mobile App appointment workflow. Updated by authorized staff.",
    }, {
        "fieldname": RESCHEDULE_DATE_FIELD, "label": "Reschedule Date",
        "fieldtype": "Date", "insert_after": "pe_appointment_date",
        "read_only": 1, "allow_on_submit": 1, "no_copy": 1,
        "depends_on": "eval:doc.sr_encounter_type == 'Appointment'",
        "description": "Last date selected using Reschedule in the Mobile App Appointment Calendar.",
    }]})
    if not frappe.db.exists("DocType", WORKFLOW):
        return
    # Existing clinical-derived values require review, not a migration-time rewrite.
    # New saves mirror only the independent workflow into the read-only display field.


def setup_calendar_indexes():
    """Bound date lookups to the visible period instead of scanning encounter history."""
    if frappe.db.exists("DocType", "Patient Encounter"):
        meta = frappe.get_meta("Patient Encounter")
        fields = ["sr_encounter_type", "pe_appointment_date", "encounter_date"]
        if all(meta.has_field(field) for field in fields):
            frappe.db.add_index("Patient Encounter", fields, "appointment_calendar_dates")
    if frappe.db.exists("DocType", "Mobile App Appointment"):
        frappe.db.add_index("Mobile App Appointment", ["appointment_date"], "appointment_calendar_date")


def setup_clinical_role_permissions():
    """Install grants for the three operational roles; hooks enforce row scope."""
    from frappe.permissions import add_permission, update_permission_property
    from mobile_app.clinical_access import ROLES
    grants = {
        # Appointment access must not grant clinical submission rights.
        "Patient Encounter": ("read", "write", "create", "print"),
        "Patient": ("read", "select"),
        "Healthcare Practitioner": ("read", "write", "select"),
        "Practitioner Schedule": ("read", "write", "create", "select"),
        "Doctor Availability Exception": ("read", "write", "create", "delete"),
    }
    # Configuration is exposed only through APIs that require all three roles.
    # A per-role Single DocType grant would also expose generic get_single_value.
    frappe.db.delete("Custom DocPerm", {"parent": "Online Consultation Settings", "role": ["in", list(ROLES)]})
    frappe.clear_cache(doctype="Online Consultation Settings")
    for role in sorted(ROLES):
        if not frappe.db.exists("Role", role):
            frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert(ignore_permissions=True)
        for doctype, rights in grants.items():
            if not frappe.db.exists("DocType", doctype):
                continue
            if not frappe.db.exists("Custom DocPerm", {"parent": doctype, "role": role, "permlevel": 0, "if_owner": 0}):
                add_permission(doctype, role)
            for right in rights:
                update_permission_property(doctype, role, 0, right, 1)
            frappe.clear_cache(doctype=doctype)
    for name in ("doctor-clinical", "opd-display"):
        if not frappe.db.exists("Page", name):
            continue
        page = frappe.get_doc("Page", name)
        existing = {row.role for row in page.roles}
        for role in sorted(ROLES - existing):
            page.append("roles", {"role": role})
        page.db_update()
        page.update_children()
    frappe.clear_cache()
