"""Keep standard list/document APIs within the new online roles' scope.

These hooks restrict existing DocType grants; they do not grant clinical access.
The calendar's own APIs authorize reads and workflow changes separately.
"""
import frappe

from mobile_app.api import appointment_calendar as calendar


def _scope(user=None):
    user = user or frappe.session.user
    roles = set(frappe.get_roles(user))
    manager = user == "Administrator" or bool(roles & calendar.MANAGER_ROLES)
    return user, roles, manager


def doctor_profile_scope(user=None):
    """Return all/own for calendar roles, or None for ordinary DocType access."""
    user, roles, manager = _scope(user)
    if manager or calendar.ONLINE_MANAGER_ROLE in roles or "Appointment Receptionist" in roles:
        return "all"
    if roles & (calendar.DOCTOR_ROLES | {calendar.ONLINE_DOCTOR_ROLE}):
        return "own"
    return None


def practitioner_query(user=None):
    user = user or frappe.session.user
    if doctor_profile_scope(user) == "own":
        return f"`tabHealthcare Practitioner`.user_id={frappe.db.escape(user)}"
    return ""


def practitioner_has_permission(doc, user=None, permission_type=None):
    user = user or frappe.session.user
    if doctor_profile_scope(user) == "own":
        stored_user = frappe.db.get_value("Healthcare Practitioner", doc.name, "user_id") if doc.name else None
        if doc.get("user_id") != user or (not doc.is_new() and stored_user != user):
            return False
    return None


def schedule_query(user=None):
    user = user or frappe.session.user
    if doctor_profile_scope(user) != "own":
        return ""
    escaped = frappe.db.escape(user)
    linked = "SELECT 1 FROM `tabPractitioner Service Unit Schedule` link WHERE link.parenttype='Healthcare Practitioner' AND link.schedule=`tabPractitioner Schedule`.name"
    return f"(EXISTS ({linked} AND EXISTS (SELECT 1 FROM `tabHealthcare Practitioner` doctor WHERE doctor.name=link.parent AND doctor.user_id={escaped})) OR (NOT EXISTS ({linked}) AND `tabPractitioner Schedule`.owner={escaped}))"


def schedule_has_permission(doc, user=None, ptype=None):
    user = user or frappe.session.user
    if doctor_profile_scope(user) != "own":
        return None
    doctors = frappe.db.sql("""SELECT doctor.user_id FROM `tabPractitioner Service Unit Schedule` link
        JOIN `tabHealthcare Practitioner` doctor ON doctor.name=link.parent
        WHERE link.parenttype='Healthcare Practitioner' AND link.schedule=%s""", (doc.name,)) if doc.name else []
    if not doctors:
        owner = frappe.db.get_value("Practitioner Schedule", doc.name, "owner") if doc.name else None
        return None if (ptype == "create" or (owner or doc.owner) == user) else False
    if ptype in ("read", "select", "print", "export"):
        return None if any(row[0] == user for row in doctors) else False
    # Shared schedules must be copied by the directory endpoint before editing.
    return None if all(row[0] == user for row in doctors) else False


def exception_query(user=None):
    user = user or frappe.session.user
    if doctor_profile_scope(user) != "own":
        return ""
    return f"EXISTS (SELECT 1 FROM `tabHealthcare Practitioner` doctor WHERE doctor.name=`tabDoctor Availability Exception`.practitioner AND doctor.user_id={frappe.db.escape(user)})"


def exception_has_permission(doc, user=None, ptype=None):
    user = user or frappe.session.user
    if doctor_profile_scope(user) != "own":
        return None
    if frappe.db.get_value("Healthcare Practitioner", doc.get("practitioner"), "user_id") != user:
        return False
    stored = frappe.db.get_value("Doctor Availability Exception", doc.name, "practitioner") if doc.name else None
    if stored and stored != doc.practitioner:
        return False
    return None


def has_permission(doc, user=None, permission_type=None):
    context = _scope(user)
    if context[1] & {"Appointment Agent", "Appointment Receptionist"}:
        return None
    if "Appointment Manager" in context[1] and not context[2] and calendar.ONLINE_MANAGER_ROLE not in context[1]:
        if calendar._is_online(doc):
            return None if calendar._doctor(doc)[2] == context[0] and calendar._accepts_online(doc) else False
        return None
    if (calendar._is_online(doc) and not context[2] and calendar.ONLINE_MANAGER_ROLE not in context[1]
            and context[1] & (calendar.DOCTOR_ROLES | {calendar.ONLINE_DOCTOR_ROLE})
            and not calendar._accepts_online(doc)):
        return False
    if context[2] or not context[1] & calendar.ONLINE_ROLES:
        return None
    is_appointment = doc.doctype != "Patient Encounter" or doc.get("sr_encounter_type") == "Appointment"
    if not is_appointment or not calendar._is_online(doc):
        return False if calendar._online_only(context) else None
    if calendar.ONLINE_MANAGER_ROLE not in context[1] and calendar._doctor(doc)[2] != context[0]:
        return False
    return None


def _conditions(doctype, user=None):
    context = _scope(user)
    if context[1] & {"Appointment Agent", "Appointment Receptionist"}:
        return ""
    if "Appointment Manager" in context[1] and not context[2] and calendar.ONLINE_MANAGER_ROLE not in context[1]:
        table = f"`tab{doctype}`"
        online = f"{table}.sr_encounter_place='Online'" if doctype == 'Patient Encounter' else f"COALESCE({table}.is_online,0)=1"
        practitioner = f"COALESCE(NULLIF({table}.pe_practitioner,''),{table}.practitioner)" if doctype == 'Patient Encounter' else f"{table}.practitioner_id"
        own = f"EXISTS (SELECT 1 FROM `tabHealthcare Practitioner` p WHERE p.name={practitioner} AND p.user_id={frappe.db.escape(context[0])} AND p.status='Active' AND p.custom_accept_online_appointments=1)"
        if doctype != 'Patient Encounter':
            own = f"({own} OR (COALESCE({practitioner},'')='' AND {table}.doctor_user={frappe.db.escape(context[0])} AND EXISTS (SELECT 1 FROM `tabHealthcare Practitioner` p WHERE p.user_id={table}.doctor_user AND p.status='Active' AND p.custom_accept_online_appointments=1)))"
        return f"(NOT COALESCE(({online}),0) OR {own})"
    if (not context[2] and calendar.ONLINE_MANAGER_ROLE not in context[1]
            and context[1] & (calendar.DOCTOR_ROLES | {calendar.ONLINE_DOCTOR_ROLE})):
        table = f'`tab{doctype}`'
        online = (f"({table}.sr_encounter_type='Appointment' AND {table}.sr_encounter_place='Online')"
                  if doctype == 'Patient Encounter' else f'COALESCE({table}.is_online, 0)=1')
        practitioner = (f"COALESCE(NULLIF({table}.pe_practitioner, ''), {table}.practitioner)"
                        if doctype == 'Patient Encounter' else f'{table}.practitioner_id')
        enabled = f"EXISTS (SELECT 1 FROM `tabHealthcare Practitioner` doctor WHERE doctor.name={practitioner} AND doctor.status='Active' AND doctor.custom_accept_online_appointments=1)"
        if doctype != 'Patient Encounter':
            enabled = f"({enabled} OR (COALESCE({practitioner}, '')='' AND EXISTS (SELECT 1 FROM `tabHealthcare Practitioner` doctor WHERE doctor.user_id={table}.doctor_user AND doctor.status='Active' AND doctor.custom_accept_online_appointments=1)))"
        availability = f'(NOT COALESCE(({online}), 0) OR {enabled})'
    else:
        availability = '1=1'
    if context[2] or not context[1] & calendar.ONLINE_ROLES:
        return '' if availability == '1=1' else availability
    table = f"`tab{doctype}`"
    if doctype == "Patient Encounter":
        online = f"({table}.sr_encounter_type='Appointment' AND {table}.sr_encounter_place='Online')"
        practitioner = f"COALESCE(NULLIF({table}.pe_practitioner, ''), {table}.practitioner)"
        legacy = "0=1"
    else:
        online = f"COALESCE({table}.is_online, 0)=1"
        practitioner = f"{table}.practitioner_id"
        legacy = f"(COALESCE({practitioner}, '')='' AND {table}.doctor_user={frappe.db.escape(context[0])})"
    if calendar.ONLINE_MANAGER_ROLE in context[1]:
        return online if calendar._online_only(context) else ""
    own = f"(EXISTS (SELECT 1 FROM `tabHealthcare Practitioner` online_doctor WHERE online_doctor.name={practitioner} AND online_doctor.user_id={frappe.db.escape(context[0])}) OR {legacy})"
    if calendar._online_only(context):
        return f"({online} AND {own} AND {availability})"
    return f"((NOT COALESCE(({online}), 0) OR {own}) AND {availability})"


def encounter_query(user=None):
    return _conditions("Patient Encounter", user)


def appointment_query(user=None):
    context = _scope(user)
    if context[1] & (calendar.ONLINE_ROLES | {"Appointment Agent", "Appointment Manager", "Appointment Receptionist"}):
        return _conditions("Mobile App Appointment", user)
    from mobile_app.mobileapp.doctype.mobile_app_appointment.mobile_app_appointment import get_permission_query_conditions
    existing = get_permission_query_conditions(user)
    availability = _conditions('Mobile App Appointment', user)
    return ' AND '.join(f'({condition})' for condition in (existing, availability) if condition)
