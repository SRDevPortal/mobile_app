"""Provision Diet Chart template dependencies without requiring a clinic app."""

import frappe


def get_doctype_definitions():
    """Keep the existing template contract, but own new definitions in MobileApp.

    These are created as custom DocTypes so schema sync does not overwrite
    definitions or permissions already maintained by another app on a site.
    The child definition must be installed before its parent.
    """
    return [
        {
            "doctype": "DocType",
            "name": "Item Group Template Item",
            "module": "MobileApp",
            "custom": 1,
            "istable": 1,
            "fields": [
                {
                    "fieldname": "item_code", "label": "Item", "fieldtype": "Link",
                    "options": "Item", "reqd": 1, "in_list_view": 1,
                },
                {
                    "fieldname": "item_name", "label": "Item Name", "fieldtype": "Data",
                    "fetch_from": "item_code.item_name", "read_only": 1, "in_list_view": 1,
                },
                {
                    "fieldname": "qty", "label": "Qty", "fieldtype": "Float",
                    "default": 1, "in_list_view": 1,
                },
                {
                    "fieldname": "rate", "label": "Rate", "fieldtype": "Currency",
                    "in_list_view": 1,
                },
                {
                    "fieldname": "item_tax_template", "label": "GST Template", "fieldtype": "Link",
                    "options": "Item Tax Template", "in_list_view": 1,
                },
            ],
        },
        {
            "doctype": "DocType",
            "name": "Item Group Template",
            "module": "MobileApp",
            "custom": 1,
            "autoname": "naming_series:",
            "allow_rename": 0,
            "title_field": "template_name",
            "show_title_field_in_link": 1,
            "search_fields": "template_name",
            "show_name_in_global_search": 1,
            "track_changes": 1,
            "fields": [
                {
                    "fieldname": "naming_series", "label": "Series", "fieldtype": "Select",
                    "options": "IGT-.YY.-.#####", "default": "IGT-.YY.-.#####",
                    "reqd": 1, "hidden": 1,
                },
                {
                    "fieldname": "template_name", "label": "Template Name", "fieldtype": "Data",
                    "reqd": 1,
                },
                {"fieldname": "description", "label": "Description", "fieldtype": "Small Text"},
                {
                    "fieldname": "is_active", "label": "Is Active", "fieldtype": "Check",
                    "default": 1, "in_list_view": 1,
                },
                {"fieldname": "section_items", "label": "Items", "fieldtype": "Section Break"},
                {
                    "fieldname": "items", "label": "Items", "fieldtype": "Table",
                    "options": "Item Group Template Item", "reqd": 1,
                },
            ],
            "permissions": [
                {"role": "System Manager", "read": 1, "write": 1, "create": 1, "delete": 1, "report": 1},
            ],
        },
    ]


def ensure_item_group_templates():
    """Fill missing dependencies while preserving existing site customizations."""
    for definition in get_doctype_definitions():
        if not frappe.db.exists("DocType", definition["name"]):
            frappe.get_doc(definition).insert(ignore_permissions=True)
