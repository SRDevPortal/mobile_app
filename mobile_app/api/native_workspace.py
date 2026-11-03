"""Small, permission-preserving adapter for the native Flutter workspace.

Records and integration actions continue to use Frappe's existing controllers.
No provider credentials or business records are returned by bootstrap.
"""
import frappe
from functools import wraps
from frappe.permissions import get_doctypes_with_read
from frappe.sessions import get_csrf_token
from frappe.utils import cint


def _privacy():
    return "privacy_shield" in frappe.get_installed_apps()


def _without_passwords(data, doctype):
    """Password controls are write-only, including nested child records."""
    if not isinstance(data, dict):
        return data
    for field in getattr(frappe.get_meta(doctype), "fields", []):
        if field.fieldtype == "Password":
            data.pop(field.fieldname, None)
        elif field.fieldtype in ("Table", "Table MultiSelect"):
            for row in data.get(field.fieldname) or []:
                _without_passwords(row, field.options)
    return data


def _project(doc):
    doc.apply_fieldlevel_read_permissions()
    data = _without_passwords(doc.as_dict(), doc.doctype)
    if _privacy():
        from privacy_shield.desk import enabled, project_document
        from privacy_shield.policy import current_capabilities
        if enabled(doc.doctype):
            return project_document(data, current_capabilities())
    return data


def _json_errors(fn):
    """Keep expected API errors JSON and roll back failed writes atomically."""
    @wraps(fn)
    def wrapped(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (frappe.PermissionError, frappe.AuthenticationError, frappe.ValidationError,
                frappe.DoesNotExistError) as exc:
            if not getattr(frappe.local, "request", None):
                raise
            frappe.db.rollback()
            frappe.local.response["http_status_code"] = getattr(exc, "http_status_code", 417)
            frappe.local.response["exc_type"] = type(exc).__name__
            frappe.local.response["_server_messages"] = frappe.as_json([frappe.as_json({"message": str(exc)})])
            return None
    return wrapped


def _login():
    # API clients need a safe error message, not developer tracebacks.
    frappe.flags.disable_traceback = True
    if frappe.session.user == "Guest":
        frappe.throw("Please sign in.", frappe.AuthenticationError)


@frappe.whitelist()
@_json_errors
def bootstrap():
    _login()
    allowed = get_doctypes_with_read()
    rows = frappe.get_all("DocType", filters={"name": ["in", allowed], "istable": 0},
                          fields=["name", "module", "issingle", "title_field", "is_submittable"],
                          order_by="module asc, name asc") if allowed else []
    user = frappe.get_cached_doc("User", frappe.session.user)
    return {"user": user.name, "full_name": user.full_name,
            "csrf_token": get_csrf_token(), "doctypes": rows,
            "site_timezone": frappe.utils.get_system_timezone(),
            "installed_apps": frappe.get_installed_apps(), "api_version": 1}


@frappe.whitelist()
@_json_errors
def list_records(doctype, fields=None, filters=None, or_filters=None, limit_start=0):
    _login()
    for key in ("fields", "filters", "or_filters"):
        value = locals()[key]
        if isinstance(value, str):
            if key == "fields": fields = frappe.parse_json(value)
            elif key == "filters": filters = frappe.parse_json(value)
            else: or_filters = frappe.parse_json(value)
    method = frappe.get_attr(frappe.override_whitelisted_method("frappe.client.get_list"))
    if _privacy():
        from privacy_shield.listing import get_list
        method = get_list
    return method(doctype, fields=fields, filters=filters, or_filters=or_filters,
                  order_by="modified desc", limit_start=max(0, cint(limit_start)), limit_page_length=30)


@frappe.whitelist()
@_json_errors
def read_record(doctype, name):
    _login()
    method = frappe.get_attr(frappe.override_whitelisted_method("frappe.client.get"))
    if _privacy():
        from privacy_shield.desk import get
        method = get
    return _without_passwords(method(doctype, name), doctype)


@frappe.whitelist()
@_json_errors
def schema(doctype, parenttype=None):
    _login()
    meta = frappe.get_meta(doctype)
    target = parenttype if meta.istable else doctype
    if meta.istable:
        if not parenttype or not any(f.fieldtype in ("Table", "Table MultiSelect") and f.options == doctype
                                     for f in frappe.get_meta(parenttype).fields):
            frappe.throw("Invalid child table context.", frappe.PermissionError)
    if not (frappe.has_permission(target, "read") or frappe.has_permission(target, "create")):
        frappe.throw("You do not have access to this module.", frappe.PermissionError)
    readable = set(meta.get_permitted_fieldnames(parenttype=parenttype, permission_type="read"))
    writable = set(meta.get_permitted_fieldnames(parenttype=parenttype, permission_type="write"))
    fields = []
    for field in meta.fields:
        if field.hidden or field.fieldtype in ("HTML", "Button", "Image"):
            continue
        layout = field.fieldtype in ("Section Break", "Tab Break", "Column Break")
        if not layout and field.fieldname not in readable | writable:
            continue
        fields.append({k: field.get(k) for k in (
            "fieldname", "label", "fieldtype", "options", "reqd", "read_only", "default",
            "description", "depends_on", "mandatory_depends_on", "read_only_depends_on",
            "in_list_view", "allow_on_submit", "precision", "length", "fetch_from", "fetch_if_empty")})
        if field.fieldtype == "Password":
            fields[-1]["default"] = None
        if not layout and field.fieldname not in writable:
            fields[-1]["read_only"] = 1
    return {"name": meta.name, "module": meta.module, "title_field": meta.title_field,
            "issingle": meta.issingle, "is_submittable": meta.is_submittable,
            "fields": fields, "permissions": {p: bool(frappe.has_permission(target, p))
                for p in ("read", "write", "create", "submit", "cancel", "delete")}}


@frappe.whitelist()
@_json_errors
def new_defaults(doctype):
    _login()
    meta = frappe.get_meta(doctype)
    if meta.istable or meta.issingle or not frappe.has_permission(doctype, "create"):
        frappe.throw("You cannot create this record.", frappe.PermissionError)
    doc = frappe.new_doc(doctype)
    readable = set(meta.get_permitted_fieldnames(permission_type="read"))
    writable = set(meta.get_permitted_fieldnames(permission_type="write"))
    return {f.fieldname: doc.get(f.fieldname) for f in meta.fields
            if not f.hidden and f.fieldtype not in ("Password", "HTML", "Button", "Image")
            and f.fieldname in readable | writable and doc.get(f.fieldname) is not None}


@frappe.whitelist(methods=["POST"])
@_json_errors
def save_record(doctype, values, name=None, modified=None):
    """Patch only user-edited fields; reject stale saves and preserve hidden data."""
    _login()
    if isinstance(values, str):
        values = frappe.parse_json(values)
    if not isinstance(values, dict):
        frappe.throw("Expected field values.")
    meta = frappe.get_meta(doctype)
    if meta.istable:
        frappe.throw("Save child rows through their parent document.", frappe.PermissionError)
    if name:
        doc = frappe.get_doc(doctype, name, for_update=True)
        doc.check_permission("write")
        if not modified or str(doc.modified) != str(modified):
            frappe.throw("This record changed. Reload before saving.", frappe.TimestampMismatchError)
    else:
        doc = frappe.new_doc(doctype)
        doc.check_permission("create")
    writable = set(meta.get_permitted_fieldnames(permission_type="write"))
    for key, value in values.items():
        field = meta.get_field(key)
        if not field or field.read_only or field.hidden or key not in writable:
            frappe.throw(f"Field cannot be edited: {key}", frappe.PermissionError)
        if field.fieldtype in ("Table", "Table MultiSelect"):
            if not isinstance(value, list) or len(value) > 1000:
                frappe.throw("Invalid child rows.")
            child_meta = frappe.get_meta(field.options)
            child_write = set(child_meta.get_permitted_fieldnames(parenttype=doctype, permission_type="write"))
            existing = {r.name: r.as_dict() for r in (doc.get(key) or [])}
            cleaned = []
            for row in value:
                if not isinstance(row, dict):
                    frappe.throw("Invalid child row.")
                row_name = row.get("name")
                if row_name and row_name not in existing:
                    frappe.throw("Child row does not belong to this record.", frappe.PermissionError)
                base = existing.get(row_name, {}).copy()
                for child_key, child_value in row.items():
                    df = child_meta.get_field(child_key)
                    if child_key == "name":
                        continue
                    if df and child_key in child_write and not df.read_only and not df.hidden and df.fieldtype != "Password":
                        base[child_key] = child_value
                cleaned.append(base)
            value = cleaned
        doc.set(key, value)
    if _privacy():
        from privacy_shield.desk import enabled, save
        if enabled(doctype):
            return save(doc.as_dict())
    doc.save()
    return _project(doc)


@frappe.whitelist()
@_json_errors
def actions(doctype, name):
    _login()
    doc = frappe.get_doc(doctype, name)
    doc.check_permission("read")
    from frappe.model.workflow import get_workflow_name, get_transitions
    if get_workflow_name(doctype):
        return [{"label": t.action, "action": t.action} for t in get_transitions(doc)]
    result = []
    if doc.meta.is_submittable and doc.docstatus == 0 and doc.has_permission("submit"):
        result.append({"label": "Submit", "action": "__submit"})
    if doc.docstatus == 1 and doc.has_permission("cancel"):
        result.append({"label": "Cancel document", "action": "__cancel"})
    return result


@frappe.whitelist(methods=["POST"])
@_json_errors
def transition(doctype, name, modified, action):
    _login()
    doc = frappe.get_doc(doctype, name, for_update=True)
    doc.check_permission("read")
    if str(doc.modified) != str(modified):
        frappe.throw("This record changed. Reload before continuing.", frappe.TimestampMismatchError)
    if action not in [item["action"] for item in actions(doctype, name)]:
        frappe.throw("This action is not allowed.", frappe.PermissionError)
    if action == "__submit":
        doc.submit()
    elif action == "__cancel":
        doc.cancel()
    else:
        from frappe.model.workflow import apply_workflow
        doc = apply_workflow(doc, action)
    return _project(doc)


@frappe.whitelist()
@_json_errors
def timeline(doctype, name):
    _login()
    doc = frappe.get_doc(doctype, name)
    doc.check_permission("read")
    if _privacy():
        from privacy_shield.import_access import TARGETS
        from privacy_shield.raw_access import restricted
        if doctype in TARGETS and restricted():
            return []
    return frappe.get_all("Comment", filters={"reference_doctype": doctype,
        "reference_name": name, "comment_type": "Comment"},
        fields=["name", "content", "comment_by", "creation"], order_by="creation desc", limit_page_length=50)


@frappe.whitelist(methods=["POST"])
@_json_errors
def add_note(doctype, name, content):
    _login()
    doc = frappe.get_doc(doctype, name)
    doc.check_permission("write")
    text = str(content or "").strip()
    if not text or len(text) > 10000:
        frappe.throw("Enter a note of up to 10,000 characters.")
    from html import escape
    comment = doc.add_comment("Comment", text=escape(text).replace("\n", "<br>"))
    return {"name": comment.name}
