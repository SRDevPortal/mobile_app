# Server Script type: API
# API Method: mobile_app.api.opd_queue.checkout_list
# Allow Guest: unchecked
# Read-only override; disable after deploying the app fix.

clinic = frappe.form_dict.get("clinic")
if not clinic:
    frappe.throw("Select a clinic.")

user = frappe.session.user
roles = frappe.call("frappe.core.doctype.user.user.get_roles", uid=user)
allowed_roles = ["System Manager", "Appointment Manager", "Appointment Receptionist", "OPD Staff"]
if user == "Guest" or (user != "Administrator" and not any(role in roles for role in allowed_roles)):
    frappe.throw("Reception access is required for Check Out.", frappe.PermissionError)

# This existing method enforces clinic membership and enabled-clinic checks.
setup = frappe.call("mobile_app.api.opd_queue.get_setup", clinic=clinic)
selected_date = str(frappe.utils.getdate(frappe.form_dict.get("date") or frappe.utils.today()))

records = frappe.get_all(
    "Mobile Appointment Workflow",
    filters={"opd_clinic": clinic, "opd_status": "Completed", "opd_visit_date": selected_date,
             "opd_payload": ["is", "set"]},
    fields=["opd_payload"],
    order_by="creation, name",
    limit_page_length=0,
)

visits = []
for record in records:
    visit = json.loads(record.get("opd_payload") or "{}")
    stages = visit.get("stages") or []
    if visit.get("clinic") != clinic or visit.get("status") != "Completed":
        continue
    if str(visit.get("visit_date") or "") != selected_date:
        continue
    if visit.get("checkout_completed_at") or not stages:
        continue
    if any(stage.get("state") != "Completed" for stage in stages):
        continue

    encounter = visit.get("encounter")
    if not encounter and visit.get("source_doctype") == "Patient Encounter":
        encounter = visit.get("source_name")
    if not encounter and visit.get("source_doctype") == "Mobile App Appointment" and visit.get("source_name"):
        encounter = frappe.db.get_value("Mobile App Appointment", visit.get("source_name"), "patient_encounter")

    if encounter and frappe.db.get_value("Patient Encounter", encounter, "docstatus") == 1:
        continue

    # Keep the existing response format and appointment completion checks.
    row = frappe.call("mobile_app.api.opd_queue.get_visit", clinic=clinic, visit=visit.get("name"))
    if row.get("appointment_status") == "Completed" or row.get("checkout_status") == "Checked out":
        continue
    visits.append(row)

frappe.response["message"] = {
    "date": selected_date,
    "visits": sorted(visits, key=lambda row: (str(row.get("visit_date") or ""), row.get("token") or "")),
    "rooms": [{"name": room.get("name"), "room_number": room.get("room_number")} for room in setup.get("rooms", [])],
}
