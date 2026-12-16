"""Retire unused MobileApp templates while retaining shared or populated schemas."""

import frappe
from frappe.model.dynamic_links import get_dynamic_links

BRIDGE = "Diet Chart Item Group Template"
RETIRED = (BRIDGE, "Item Group Template", "Item Group Template Item")
FIELD = "Diet Chart-custom_item_group_templates"
FIELDNAME = "custom_item_group_templates"


def execute():
    """Remove the unused template dependency before schema synchronization."""
    definitions = {
        name: frappe.db.get_value("DocType", name, ["module", "custom", "istable"], as_dict=True)
        for name in RETIRED
    }
    field = frappe.db.get_value(
        "Custom Field", FIELD, ["dt", "fieldname", "fieldtype", "options", "module", "insert_after"],
        as_dict=True,
    )
    if not field and not any(definitions.values()):
        return

    reasons = _retention_reasons(definitions, field)
    if reasons:
        bridge = definitions[BRIDGE]
        if bridge and bridge.module == "MobileApp" and not bridge.custom:
            # Its source is retired. Keep existing rows readable and prevent
            # Frappe's orphan cleanup from deleting this standard definition.
            frappe.db.set_value("DocType", BRIDGE, "custom", 1, update_modified=False)
            frappe.clear_cache(doctype=BRIDGE)
        message = "MobileApp template cleanup deferred: " + "; ".join(sorted(set(reasons)))
        frappe.logger("mobile_app").warning(message)
        print(message)
        return

    if field:
        # Site-added fields may have been positioned after the retired field.
        for name in frappe.get_all(
            "Custom Field", filters={"dt": "Diet Chart", "insert_after": FIELDNAME}, pluck="name"
        ):
            frappe.db.set_value("Custom Field", name, "insert_after", field.get("insert_after") or "",
                                update_modified=False)
        frappe.delete_doc("Custom Field", FIELD, ignore_permissions=True)

    # Delete the incoming links before their targets. Frappe retains the empty
    # physical tables; no DROP TABLE or business-record deletion is needed.
    for name in RETIRED:
        if definitions[name]:
            frappe.delete_doc("DocType", name, ignore_permissions=True)
            frappe.clear_cache(doctype=name)
    frappe.clear_cache(doctype="Diet Chart")


def _owned_field(field):
    return (
        field.dt == "Diet Chart" and field.fieldname == FIELDNAME
        and field.fieldtype == "Table MultiSelect" and field.options == BRIDGE
        and field.module == "MobileApp"
    )


def _retention_reasons(definitions, field):
    reasons = []
    for name, definition in definitions.items():
        if definition and (
            definition.module != "MobileApp"
            or (name != BRIDGE and not definition.custom)
            or bool(definition.istable) != (name != "Item Group Template")
        ):
            reasons.append(f"{name} is not a MobileApp-owned custom template")
        # Also inspect leftover tables on partially migrated sites.
        if frappe.db.table_exists(name) and frappe.db.count(name):
            reasons.append(f"{name} contains records")
    if field and not _owned_field(field):
        reasons.append(f"{FIELD} has been customized outside this feature")

    for doctype, parent_key in (("DocField", "parent"), ("Custom Field", "dt")):
        for row in frappe.get_all(
            doctype,
            filters={"fieldtype": ["in", ["Link", "Table", "Table MultiSelect"]],
                     "options": ["in", RETIRED]},
            fields=["name", parent_key, "fieldname", "options"],
        ):
            if row[parent_key] in RETIRED:
                continue
            if doctype == "Custom Field" and row.name == FIELD and field and _owned_field(field):
                continue
            reasons.append(f"{row[parent_key]}.{row.fieldname} references {row.options}")

    for row in frappe.get_all(
        "Property Setter", filters={"property": "options", "value": ["in", RETIRED]},
        fields=["doc_type", "field_name", "value"],
    ):
        if row.doc_type not in RETIRED and not (
            row.doc_type == "Diet Chart" and row.field_name == FIELDNAME and field and _owned_field(field)
        ):
            reasons.append(f"{row.doc_type}.{row.field_name} references {row.value}")

    # Dynamic Link schema can remain (e.g. Auto PEX's optional template mode),
    # but existing selections, including attachments, must never be orphaned.
    # Query live values rather than Frappe's cached distinct-doctype map.
    for row in get_dynamic_links():
        if row.parent in RETIRED:
            continue
        meta = frappe.get_meta(row.parent)
        if meta.issingle:
            selected = frappe.db.get_single_value(row.parent, row.options)
            linked = frappe.db.get_single_value(row.parent, row.fieldname)
            used = selected in RETIRED and linked
        elif frappe.db.table_exists(row.parent) and frappe.db.has_column(row.parent, row.options):
            used = frappe.db.exists(row.parent, {
                row.options: ["in", RETIRED], row.fieldname: ["is", "set"],
            })
        else:
            used = False
        if used:
            reasons.append(f"{row.parent}.{row.fieldname} contains template references")
    return reasons
