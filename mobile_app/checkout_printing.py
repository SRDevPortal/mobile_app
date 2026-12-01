"""Compatibility for encounter print copies; never change stored field metadata."""
import ast
from copy import deepcopy

from frappe.utils import is_a_property


def prepare_virtual_selects_for_print(doc):
    """Keep malformed virtual Select options out of Frappe's expression evaluator.

    Some sites mark ordinary dropdowns as virtual while retaining newline-separated
    choices in Options. During letterhead rendering, as_dict() evaluates those
    choices as Python and fails. On the disposable print document only, remove
    invalid Select expressions and retain the existing, permission-filtered value.
    Keep is_virtual so Frappe still enforces permitted_fieldnames. Valid expressions
    (including privacy masking), controller properties, and other field types are
    left alone; unrelated rendering errors must still surface.
    """
    invalid_fields = []
    for field in doc.meta.fields:
        if not (field.fieldtype == "Select" and field.get("is_virtual") and field.options):
            continue
        if is_a_property(getattr(type(doc), field.fieldname, None)):
            continue
        try:
            ast.parse(field.options, mode="eval")
        except SyntaxError:
            invalid_fields.append(field.fieldname)

    if invalid_fields:
        # A Document deepcopy drops its meta attribute and reloads shared metadata.
        # Explicitly copy it before changing even a single DocField.
        doc.meta = deepcopy(doc.meta)
        for fieldname in invalid_fields:
            doc.meta.get_field(fieldname).options = None

    for table in doc.meta.get_table_fields():
        for child in doc.get(table.fieldname) or []:
            prepare_virtual_selects_for_print(child)
