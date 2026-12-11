"""Permission-checked doctor directory and calendar schedule editing."""
from datetime import timedelta
from html import unescape
from math import isfinite
from urllib.parse import quote

import frappe
from frappe.utils import flt, getdate, get_system_timezone, now_datetime
from mobile_app.api.practitioners import _practitioner as _standard_practitioner, _bookings
from mobile_app.online_permissions import doctor_profile_scope
from mobile_app.mobileapp.doctor_schedule import validate_slots, build_weekly_slots, calendar_days

EXCEPTION = "Doctor Availability Exception"


def _practitioner(practitioner_id):
    scope = doctor_profile_scope()
    if scope is None:
        return _standard_practitioner(practitioner_id)
    doc = frappe.get_doc("Healthcare Practitioner", practitioner_id)
    if scope == "own" and doc.user_id != frappe.session.user:
        frappe.throw("You can only access your own doctor profile.", frappe.PermissionError)
    # Scope grants this API's profile read only. Mutations still check write rights.
    return doc


@frappe.whitelist()
def preview_weekly(practitioner_id, weekdays, from_time, to_time, slot_minutes=30):
    doc = _practitioner(practitioner_id)
    doc.check_permission("write")
    try:
        days = frappe.parse_json(weekdays) if isinstance(weekdays, str) else weekdays
        return {"slots": build_weekly_slots(days, from_time, to_time, slot_minutes)}
    except (ValueError, TypeError) as error:
        frappe.throw(str(error))


def _directory_values(doc):
    return frappe.db.get_value("Doctor Directory Settings", doc.name, "*", as_dict=True) or {}


def _save_directory_values(doc, values, expected):
    # The caller locks the practitioner and checks its write permission first.
    existing = _directory_values(doc)
    if str(existing.get("modified") or "") != str(expected or ""):
        frappe.throw("Doctor screen settings changed. Refresh before saving again.", frappe.TimestampMismatchError)
    if existing:
        frappe.db.set_value("Doctor Directory Settings", doc.name, values)
    else:
        frappe.get_doc({"doctype": "Doctor Directory Settings", "practitioner": doc.name,
                        **values}).insert(ignore_permissions=True)


def _details(doc):
    from mobile_app.doctor_google_account import status as google_status
    settings = _directory_values(doc)
    diseases = list(dict.fromkeys(unescape(row.disease).strip()
        for row in doc.get("sr_diseases") or [] if row.get("disease") and unescape(row.disease).strip()))
    image = doc.get("image") or ""
    if doctor_profile_scope() and image.startswith("/private/files/"):
        image = "/api/method/mobile_app.api.appointment_calendar.get_doctor_image?practitioner=" + quote(doc.name, safe="")
    return {"id": doc.name, "name": doc.practitioner_name or doc.name,
            "google_setup": google_status(doc.name),
            "image": image,
            "metrics_modified": str(settings.get("modified") or ""),
            "diseases": diseases, "about_doctor": doc.get("custom_about_doctor") or "",
            "op_consulting_charge": flt(doc.get("op_consulting_charge")),
            "online_consulting_charge": flt(doc.get("custom_online_consulting_charge")),
            "experience_years": flt(settings.get("custom_experience_years")),
            "doctor_rating": flt(settings.get("custom_doctor_rating")),
            "inpatient_visit_charge": flt(doc.get("inpatient_visit_charge")),
            "accepts_online_appointments": bool(frappe.utils.cint(doc.get("custom_accept_online_appointments"))),
            "accepts_opd_appointments": bool(frappe.utils.cint(doc.get("custom_accept_opd_appointments", 1))),
            "department": doc.get("department") or "", "qualification": doc.get("sr_qualification") or "",
            "status": doc.status, "phone": doc.get("mobile_phone") or doc.get("mobile_no") or "",
            "email": doc.get("email_id") or "", "hospital": doc.get("hospital") or "",
            "can_open_profile": bool(frappe.has_permission(doc=doc, ptype="read")),
            "can_edit": bool(frappe.has_permission(doc=doc, ptype="write")), "modified": str(doc.modified)}


@frappe.whitelist()
def list_doctors():
    scope = doctor_profile_scope()
    filters = {"status": "Active"}
    if scope == "own":
        filters["user_id"] = frappe.session.user
    query = frappe.get_all if scope else frappe.get_list
    return {"doctors": [_details(_practitioner(row.name)) for row in query(
        "Healthcare Practitioner", filters=filters, fields=["name"],
        order_by="practitioner_name asc", limit_page_length=0)],
        "timezone": get_system_timezone(), "user": frappe.session.user, "own_profile_only": scope == "own"}


@frappe.whitelist(methods=["POST"])
def set_profile_metrics(practitioner_id, doctor_modified, op_consulting_charge,
                        online_consulting_charge, experience_years, doctor_rating, metrics_modified=None):
    values = {}
    for field, label, value in (
        ("op_consulting_charge", "OPD price", op_consulting_charge),
        ("custom_online_consulting_charge", "Online price", online_consulting_charge),
        ("custom_experience_years", "Experience", experience_years),
        ("custom_doctor_rating", "Rating", doctor_rating),
    ):
        try:
            number = float(value)
        except (ValueError, TypeError):
            frappe.throw(f"{label} must be a valid number.")
        if not isfinite(number) or number < 0:
            frappe.throw(f"{label} must be a finite, non-negative number.")
        if field == "custom_doctor_rating" and number > 5:
            frappe.throw("Rating must be between 0 and 5.")
        values[field] = number
    doc = _lock_doctor(practitioner_id, doctor_modified)
    prices = {field: values.pop(field) for field in (
        "op_consulting_charge", "custom_online_consulting_charge")}
    if any(not doc.meta.has_field(field) for field in prices):
        frappe.throw("Appointment settings require the mobile_app migration.")
    _save_directory_values(doc, values, metrics_modified)
    # Prices share the practitioner record with the standard form. Preserve
    # unrelated imported links, but update its revision and notify open forms.
    frappe.db.set_value(doc.doctype, doc.name, prices)
    frappe.clear_document_cache(doc.doctype, doc.name)
    doc.reload()
    doc.notify_update()
    return _details(doc)


@frappe.whitelist()
def get_doctor(practitioner_id, date, range_start=None, range_end=None):
    doc = _practitioner(practitioner_id)
    # Capability probes must be silent: read-only viewers are allowed here even
    # though they cannot edit the underlying practitioner or schedule documents.
    can_write = bool(frappe.has_permission(doc=doc, ptype="write"))
    day = getdate(date)
    schedules, seen = [], set()
    for link in doc.get("practitioner_schedules") or []:
        if link.schedule in seen or not frappe.db.exists("Practitioner Schedule", link.schedule):
            continue
        seen.add(link.schedule)
        schedule = frappe.get_doc("Practitioner Schedule", link.schedule)
        if not doctor_profile_scope() and not frappe.has_permission(doc=schedule, ptype="read"):
            continue
        shared = bool(frappe.db.exists("Practitioner Service Unit Schedule", {
            "schedule": schedule.name, "parenttype": "Healthcare Practitioner", "parent": ["!=", doc.name]}))
        schedules.append({"id": schedule.name, "modified": str(schedule.modified),
            "disabled": schedule.disabled, "shared": shared,
            "can_edit": bool(can_write and (
                (shared and doctor_profile_scope() == "own" and frappe.has_permission("Practitioner Schedule", "create")) or
                (frappe.has_permission(doc=schedule, ptype="write") and
                 (not shared or frappe.has_permission("Practitioner Schedule", "create"))))),
            "slots": [{k: str(row.get(k)) if k in ("from_time", "to_time") else row.get(k)
                       for k in ("day", "from_time", "to_time", "maximum_appointments")} for row in schedule.time_slots]})
    exception = None
    name = frappe.db.get_value(EXCEPTION, {"practitioner": doc.name, "date": day}, "name")
    if name:
        override = frappe.get_doc(EXCEPTION, name)
        exception = {"id": name, "modified": str(override.modified), "unavailable": override.unavailable,
            "slots": [{"day": row.day, "from_time": str(row.from_time), "to_time": str(row.to_time),
                       "maximum_appointments": row.maximum_appointments} for row in override.time_slots]}
    week_start = day - timedelta(days=day.weekday())
    calendar_start = getdate(range_start) if range_start else week_start
    calendar_end = getdate(range_end) if range_end else week_start + timedelta(days=6)
    if not 0 <= (calendar_end - calendar_start).days <= 62:
        frappe.throw("Choose a calendar range of no more than 63 days.")
    week_exceptions = []
    for row in frappe.get_all(EXCEPTION, filters={"practitioner": doc.name,
            "date": ["between", [calendar_start, calendar_end]]}, pluck="name"):
        item = frappe.get_doc(EXCEPTION, row)
        week_exceptions.append({"date": str(item.date), "unavailable": item.unavailable,
            "slots": [{"from_time": str(slot.from_time), "to_time": str(slot.to_time),
                       "maximum_appointments": slot.maximum_appointments} for slot in item.time_slots]})
    return {"doctor": _details(doc), "user": frappe.session.user, "date": str(day), "schedules": schedules, "exception": exception,
            "week_exceptions": week_exceptions,
            "calendar_days": calendar_days(calendar_start, calendar_end, schedules, week_exceptions, doc.status == "Active"),
            "can_create_schedule": bool(can_write and frappe.has_permission("Practitioner Schedule", "create")),
            "can_manage_leave": bool(can_write and frappe.has_permission(EXCEPTION, "create")),
            "can_edit_exception": bool(can_write and
                (frappe.has_permission(doc=override, ptype="write") if name else frappe.has_permission(EXCEPTION, "create"))),
            "can_delete_exception": bool(name and can_write and frappe.has_permission(doc=override, ptype="delete")),
            "booked_count": sum(str(row.status or "").lower() not in {"cancelled", "canceled"}
                                for row in _bookings(doc, day)), "timezone": get_system_timezone()}


def _lock_doctor(practitioner_id, expected_modified):
    doc = _practitioner(practitioner_id)
    doc.check_permission("write")
    frappe.db.sql("SELECT name FROM `tabHealthcare Practitioner` WHERE name=%s FOR UPDATE", (doc.name,))
    doc.reload()
    _check_modified(doc, expected_modified)
    return doc


def _check_modified(doc, expected):
    if not expected or str(doc.modified) != str(expected):
        frappe.throw("The doctor details or schedule changed. Refresh before saving again.", frappe.TimestampMismatchError)


@frappe.whitelist(methods=["POST"])
def save_weekly(practitioner_id, doctor_modified, slots, schedule_id=None, schedule_modified=None, disabled=0):
    doc = _lock_doctor(practitioner_id, doctor_modified)
    try:
        rows = validate_slots(frappe.parse_json(slots) if isinstance(slots, str) else slots)
    except (ValueError, TypeError) as error:
        frappe.throw(str(error))
    copy_required = False
    if schedule_id:
        links = [link for link in doc.practitioner_schedules if link.schedule == schedule_id]
        if not links:
            frappe.throw("This schedule does not belong to the doctor.", frappe.PermissionError)
        frappe.db.sql("SELECT name FROM `tabPractitioner Schedule` WHERE name=%s FOR UPDATE", (schedule_id,))
        schedule = frappe.get_doc("Practitioner Schedule", schedule_id)
        _check_modified(schedule, schedule_modified)
        copy_required = bool(frappe.db.exists("Practitioner Service Unit Schedule", {
            "schedule": schedule_id, "parenttype": "Healthcare Practitioner", "parent": ["!=", doc.name]}))
        if copy_required and doctor_profile_scope() == "own":
            schedule.check_permission("read")
        else:
            schedule.check_permission("write")
        if copy_required:
            schedule = frappe.copy_doc(schedule)
    else:
        schedule = frappe.new_doc("Practitioner Schedule")
    schedule.set("time_slots", rows)
    schedule.disabled = int(bool(frappe.utils.cint(disabled)))
    updated_links = []
    new_link = None
    if schedule.is_new():
        schedule.schedule_name = f"{doc.name[:100]} - {frappe.generate_hash(length=10)}"
        schedule.insert()
        if copy_required:
            for link in links:
                link.schedule = schedule.name
                updated_links.append(link)
        else:
            new_link = doc.append("practitioner_schedules", {"schedule": schedule.name})
    else:
        schedule.save()
    # This operation edits availability, not the full practitioner profile.
    # Old imported links (department, pathy, service unit, etc.) may be missing
    # locally. Preserve them; do not bypass validation of new schedules/links.
    # _lock_doctor already checks write access, freshness and locks the parent.
    doc.validate_practitioner_schedules()
    if new_link:
        new_link._action = "save"
        new_link._validate_links()
        new_link.db_insert()
    for link in updated_links:
        frappe.db.set_value(link.doctype, link.name, "schedule", schedule.name)
    frappe.db.set_value(doc.doctype, doc.name, {"modified": now_datetime(), "modified_by": frappe.session.user})
    frappe.clear_document_cache(doc.doctype, doc.name)
    doc.reload()
    doc.notify_update()
    return {"schedule_id": schedule.name}


@frappe.whitelist(methods=["POST"])
def save_exception(practitioner_id, doctor_modified, date, slots=None, unavailable=0,
                   expected_modified=None, remove=0):
    doc = _lock_doctor(practitioner_id, doctor_modified)
    day = getdate(date)
    name = frappe.db.get_value(EXCEPTION, {"practitioner": doc.name, "date": day}, "name")
    if name:
        override = frappe.get_doc(EXCEPTION, name)
        _check_modified(override, expected_modified)
    else:
        if expected_modified:
            frappe.throw("This exception was removed. Refresh before saving.", frappe.TimestampMismatchError)
        override = frappe.new_doc(EXCEPTION)
    if frappe.utils.cint(remove):
        if name:
            frappe.delete_doc(EXCEPTION, name)
    else:
        override.update({"practitioner": doc.name, "date": day, "unavailable": frappe.utils.cint(unavailable)})
        parsed = frappe.parse_json(slots) if isinstance(slots, str) else slots
        if not isinstance(parsed or [], list):
            frappe.throw("Time slots must be a list.")
        override.set("time_slots", parsed or [])
        override.save() if name else override.insert()
    return {"date": str(day)}


def _leave_dates(start_date, end_date):
    if not start_date or not end_date:
        frappe.throw("Choose a start and end date.")
    start, end = getdate(start_date), getdate(end_date)
    if start < getdate():
        frappe.throw("Leave can only be changed for today or upcoming dates.")
    if not 0 <= (end - start).days < 366:
        frappe.throw("End date must be on or after start date, within 366 days.")
    return [start + timedelta(days=offset) for offset in range((end - start).days + 1)]


def _leave_versions(practitioner_id, dates):
    return {str(row.date): str(row.modified) for row in frappe.get_all(EXCEPTION,
        filters={"practitioner": practitioner_id, "date": ["between", [dates[0], dates[-1]]]},
        fields=["date", "modified"])}


@frappe.whitelist()
def get_leave_range(practitioner_id, start_date, end_date):
    doc = _practitioner(practitioner_id)
    doc.check_permission("write")
    dates = _leave_dates(start_date, end_date)
    return {"versions": _leave_versions(doc.name, dates), "doctor_modified": str(doc.modified),
            "days": len(dates)}


@frappe.whitelist(methods=["POST"])
def save_leave_range(practitioner_id, doctor_modified, start_date, end_date, expected_versions, remove=0):
    """Apply one inclusive leave range atomically; never partially save a range."""
    doc = _lock_doctor(practitioner_id, doctor_modified)
    dates = _leave_dates(start_date, end_date)
    expected = frappe.parse_json(expected_versions) if isinstance(expected_versions, str) else expected_versions
    if not isinstance(expected, dict) or expected != _leave_versions(doc.name, dates):
        frappe.throw("Leave dates changed. Review the dates and try again.", frappe.TimestampMismatchError)
    remove = bool(frappe.utils.cint(remove))
    changes = []
    for day in dates:
        name = frappe.db.get_value(EXCEPTION, {"practitioner": doc.name, "date": day}, "name")
        override = frappe.get_doc(EXCEPTION, name) if name else frappe.new_doc(EXCEPTION)
        if remove:
            # Removing leave must not delete a custom working-hours exception.
            if name and override.unavailable:
                override.check_permission("delete")
                changes.append(override)
        else:
            override.update({"practitioner": doc.name, "date": day, "unavailable": 1})
            override.check_permission("write" if name else "create")
            override.set("time_slots", [])
            changes.append(override)
    savepoint = "doctor_leave_range"
    frappe.db.savepoint(savepoint)
    try:
        for override in changes:
            if remove:
                frappe.delete_doc(EXCEPTION, override.name)
            else:
                override.save() if not override.is_new() else override.insert()
    except Exception:
        frappe.db.rollback(save_point=savepoint)
        raise
    return {"start_date": str(dates[0]), "end_date": str(dates[-1]), "changed_days": len(changes)}


@frappe.whitelist(methods=["POST"])
def set_appointment_modes(practitioner_id, doctor_modified, opd_enabled, online_enabled,
                          op_consulting_charge=None, online_consulting_charge=None, metrics_modified=None):
    if any(str(value) not in {"0", "1"} for value in (opd_enabled, online_enabled)):
        frappe.throw("Choose enabled or disabled for OPD and online appointments.")
    doc = _lock_doctor(practitioner_id, doctor_modified)
    values = {
        "custom_accept_opd_appointments": int(opd_enabled),
        "custom_accept_online_appointments": int(online_enabled),
    }
    for field, label, value, enabled in (
        ("op_consulting_charge", "OPD price", op_consulting_charge, int(opd_enabled)),
        ("custom_online_consulting_charge", "Online price", online_consulting_charge, int(online_enabled)),
    ):
        # Older callers omit prices: validate the saved price before enabling.
        effective = doc.get(field) if value is None else value
        if effective is None or (isinstance(effective, str) and not effective.strip()):
            if enabled:
                frappe.throw(f"{label} is required when consultation is enabled.")
            continue
        try:
            number = float(effective)
        except (TypeError, ValueError):
            frappe.throw(f"{label} must be a valid number.")
        if not isfinite(number) or number < 0:
            frappe.throw(f"{label} must be a finite, non-negative number.")
        if value is not None:
            values[field] = number
    if any(not doc.meta.has_field(field) for field in values):
        frappe.throw("Appointment settings require the mobile_app migration.")
    # Save both choices together without revalidating unrelated imported links.
    frappe.db.set_value(doc.doctype, doc.name, values)
    frappe.clear_document_cache(doc.doctype, doc.name)
    doc.reload()
    doc.notify_update()
    return {"accepts_opd_appointments": bool(int(opd_enabled)),
            "accepts_online_appointments": bool(int(online_enabled)), "modified": str(doc.modified)}


@frappe.whitelist(methods=["POST"])
def set_online_appointments(practitioner_id, doctor_modified, enabled):
    if str(enabled) not in {"0", "1"}:
        frappe.throw("Choose enabled or disabled.")
    doc = _lock_doctor(practitioner_id, doctor_modified)
    if not doc.meta.has_field("custom_accept_online_appointments"):
        frappe.throw("Online appointment settings require the mobile_app migration.")
    result = set_appointment_modes(practitioner_id, doctor_modified,
        int(doc.get("custom_accept_opd_appointments", 1)), enabled)
    return {"enabled": result["accepts_online_appointments"], "modified": result["modified"]}



@frappe.whitelist(methods=["POST"])
def set_about_doctor(practitioner_id, doctor_modified, about_doctor):
    doc = _lock_doctor(practitioner_id, doctor_modified)
    if not isinstance(about_doctor, str):
        frappe.throw("About Doctor must be text.")
    if not doc.meta.has_field("custom_about_doctor"):
        frappe.throw("About Doctor requires the mobile_app migration.")
    # Preserve unrelated imported profile links, as with online availability.
    frappe.db.set_value(doc.doctype, doc.name, "custom_about_doctor", about_doctor.strip())
    frappe.clear_document_cache(doc.doctype, doc.name)
    doc.reload()
    doc.notify_update()
    return {"about_doctor": doc.custom_about_doctor or "", "modified": str(doc.modified)}


@frappe.whitelist(methods=["POST"])
def set_diseases(practitioner_id, doctor_modified, diseases):
    doc = _lock_doctor(practitioner_id, doctor_modified)
    diseases = frappe.parse_json(diseases) if isinstance(diseases, str) else diseases
    if not isinstance(diseases, list) or any(not isinstance(value, str) for value in diseases):
        frappe.throw("Select diseases from the Mobile App disease list.")
    names = list(dict.fromkeys(diseases))
    from mobile_app.disease_settings import _read
    available = _read()
    for name in names:
        if name not in available:
            frappe.throw("Select diseases from the Mobile App disease list.")
    doc.set("sr_diseases", [{"disease": name} for name in names])
    doc.save()
    return _details(doc)
