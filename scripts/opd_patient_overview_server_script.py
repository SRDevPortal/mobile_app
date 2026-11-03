# Server Script type: API
# API Method: mobile_app.api.opd_queue.patient_overview
# Allow Guest: unchecked
# Read-only compatibility fix for visits whose historical rooms no longer exist.
# Disable after deploying the corresponding application fix.

def view_record(doc, allowed=None):
    doc.check_permission("read")
    doc.apply_fieldlevel_read_permissions()
    levels = doc.get_permlevel_access("read")
    excluded = ["Section Break", "Column Break", "Tab Break", "HTML", "Button", "Password", "Fold", "Heading"]

    def view_fields(record, meta, names=None):
        fields = []
        for field in meta.fields:
            if field.hidden or field.fieldtype in excluded or (names is not None and field.fieldname not in names):
                continue
            if field.permlevel and field.permlevel not in levels:
                continue
            value = record.get(field.fieldname)
            if field.fieldtype in ["Table", "Table MultiSelect"]:
                value = [view_fields(child, frappe.get_meta(field.options)) for child in (value or [])]
            fields.append({"fieldname": field.fieldname, "label": field.label or field.fieldname,
                           "type": field.fieldtype, "value": value})
        return fields

    return {"doctype": doc.doctype, "name": doc.name, "fields": view_fields(doc, doc.meta, allowed)}


clinic = frappe.form_dict.get("clinic")
visit_id = frappe.form_dict.get("visit")
if not clinic or not visit_id:
    frappe.throw("Select a clinic and visit.")

# Existing API validates the user's clinic and visit access before any reads.
visit = frappe.call("mobile_app.api.opd_queue.get_visit", clinic=clinic, visit=visit_id)
patient = view_record(frappe.get_doc("Patient", visit.get("patient")))

vitals = None
permission = frappe.call("frappe.client.has_permission", doctype="Vital Signs", docname=None, perm_type="read")
if permission.get("has_permission"):
    signs = frappe.get_list("Vital Signs", filters={"patient": visit.get("patient"), "signs_date": frappe.utils.today()},
                           fields=["name"], order_by="signs_time desc, creation desc", limit_page_length=1)
    if signs:
        vitals = view_record(frappe.get_doc("Vital Signs", signs[0].get("name")),
                             ["bp", "bp_systolic", "bp_diastolic", "pulse", "oxygen_saturation", "spo2"])

captured = visit.get("vitals")
if captured and frappe.utils.getdate(captured.get("recorded_at")) == frappe.utils.getdate():
    labels = {"systolic": "Blood Pressure (systolic)", "diastolic": "Blood Pressure (diastolic)",
              "pulse": "Heart Rate / Pulse", "spo2": "SpO2"}
    fields = []
    for key, value in captured.get("values", {}).items():
        label = labels.get(key)
        if not label:
            label = key
            for option in captured.get("options", []):
                if option.get("id") == key:
                    label = option.get("label")
                    break
        fields.append({"label": label, "value": value})
    vitals = {"fields": fields}

rooms = []
seen = []
for stage in visit.get("stages", []):
    room_id = stage.get("room")
    if room_id in seen:
        continue
    seen.append(room_id)
    matches = frappe.get_all("OPD State Record", filters={"record_type": "Room", "record_id": room_id},
                             fields=["clinic", "payload"], limit_page_length=1) if room_id else []
    if not matches:
        rooms.append({"name": room_id, "room_number": "Unavailable"})
        continue
    room = json.loads(matches[0].get("payload") or "{}")
    if matches[0].get("clinic") != clinic or room.get("clinic") != clinic:
        frappe.throw("The record belongs to another clinic.", frappe.PermissionError)
    rooms.append({"name": room_id, "room_number": room.get("room_number")})

frappe.response["message"] = {"visit": visit, "patient": patient, "vitals": vitals,
                              "room_vitals": captured, "rooms": rooms}
