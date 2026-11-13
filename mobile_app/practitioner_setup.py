"""Healthcare Practitioner profile fields owned and deployed by MobileApp."""

import json

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def ensure_online_appointments_field():
    """Repair fresh installs and sites whose one-time patch was already logged."""
    if not frappe.db.exists("DocType", "Healthcare Practitioner"):
        return
    if frappe.get_meta("Healthcare Practitioner", cached=False).has_field(
        "custom_accept_online_appointments"
    ):
        return
    create_custom_fields({"Healthcare Practitioner": [{
        "fieldname": "custom_accept_online_appointments",
        "label": "Accept Online Appointments",
        "fieldtype": "Check",
        "insert_after": "status",
        "default": "0",
        "hidden": 1,
        "module": "MobileApp",
        "description": "Show this practitioner for online consultations in the mobile app.",
    }]}, update=False)
    frappe.clear_cache(doctype="Healthcare Practitioner")


def ensure_online_charge_field():
    # Existing practitioner prices win. Only bootstrap from directory settings
    # on sites that have never had the shared online-price field.
    if frappe.get_meta("Healthcare Practitioner").has_field("custom_online_consulting_charge"):
        return
    create_custom_fields({"Healthcare Practitioner": [{
        "fieldname": "custom_online_consulting_charge",
        "label": "Online Consulting Charge",
        "fieldtype": "Currency",
        "insert_after": "op_consulting_charge",
        "non_negative": 1,
        "module": "MobileApp",
    }]}, update=False)
    if frappe.db.exists("DocType", "Doctor Directory Settings"):
        frappe.db.sql("""UPDATE `tabHealthcare Practitioner` p
            INNER JOIN `tabDoctor Directory Settings` d ON d.practitioner = p.name
            SET p.custom_online_consulting_charge = d.custom_online_consulting_charge""")
    frappe.clear_cache(doctype="Healthcare Practitioner")


def setup_practitioner_diseases():
    if not frappe.db.exists("DocType", "Healthcare Practitioner"):
        return

    # This setup runs after installation and every migration. A completed Patch
    # Log entry does not guarantee that the online switch exists on this site.
    ensure_online_appointments_field()

    # Keep the existing child table and field names when moving from the old app.
    # Reloading the metadata transfers ownership without deleting selected rows.
    setup_disease_list()
    frappe.reload_doc("mobileapp", "doctype", "sr_practitioner_disease")
    create_custom_fields({
        "Healthcare Practitioner": [{
            "fieldname": "sr_diseases",
            "label": "Diseases",
            "fieldtype": "Table",
            "options": "SR Practitioner Disease",
            "hidden": 1,
            "insert_after": "gender",
            "description": "Select the diseases this practitioner treats.",
            "module": "MobileApp",
        }, {
            "fieldname": "custom_about_doctor",
            "label": "About Doctor",
            "fieldtype": "Small Text",
            "insert_after": "sr_diseases",
            "description": "Introduce the doctor, their experience, and areas of expertise.",
            "module": "MobileApp",
        }, {
            "fieldname": "custom_accept_opd_appointments",
            "label": "Accept OPD Appointments",
            "fieldtype": "Check",
            "insert_after": "custom_accept_online_appointments",
            "default": "1",
            "hidden": 1,
            "description": "Allow in-person outpatient consultations in mobile bookings.",
            "module": "MobileApp",
        }]
    }, ignore_validate=True)

    ensure_online_charge_field()
    frappe.reload_doc("mobileapp", "doctype", "doctor_directory_settings")
    for name in frappe.get_all("Healthcare Practitioner", pluck="name"):
        if not frappe.db.exists("Doctor Directory Settings", name):
            doctor = frappe.get_doc("Healthcare Practitioner", name)
            values = {field: doctor.get(field) or 0 for field in (
                "op_consulting_charge", "custom_online_consulting_charge",
                "custom_experience_years", "custom_doctor_rating")}
            frappe.get_doc({"doctype": "Doctor Directory Settings", "practitioner": name,
                            **values}).insert(ignore_permissions=True)

    # Retain existing layout customizations while grouping these profile fields.
    profile_fields = ["sr_diseases", "custom_about_doctor"]
    fields = [field.fieldname for field in frappe.get_meta("Healthcare Practitioner").fields
              if field.fieldname not in profile_fields]
    position = fields.index("gender") + 1
    fields[position:position] = profile_fields
    filters = {
        "doc_type": "Healthcare Practitioner",
        "doctype_or_field": "DocType",
        "property": "field_order",
    }
    name = frappe.db.get_value("Property Setter", filters, "name")
    setter = frappe.get_doc("Property Setter", name) if name else frappe.get_doc({
        "doctype": "Property Setter", **filters,
    })
    value = json.dumps(fields)
    if setter.is_new() or setter.value != value or setter.module != "MobileApp":
        setter.update({"value": value, "property_type": "Text", "module": "MobileApp"})
        setter.save(ignore_permissions=True)

    frappe.clear_cache(doctype="SR Practitioner Disease")
    frappe.clear_cache(doctype="Healthcare Practitioner")


def setup_disease_list():
    from mobile_app.disease_settings import migrate
    migrate()
