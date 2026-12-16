"""Protect data and external consumers when retiring the template dependency."""

import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

import frappe

from mobile_app.patches.v1_0 import retire_item_group_templates as migration


class TestRetireItemGroupTemplates(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.definitions = {
            name: frappe._dict(module="MobileApp", custom=int(name != migration.BRIDGE),
                               istable=int(name != "Item Group Template"))
            for name in migration.RETIRED
        }
        self.field = frappe._dict(
            dt="Diet Chart", fieldname=migration.FIELDNAME, fieldtype="Table MultiSelect",
            options=migration.BRIDGE, module="MobileApp", insert_after="custom_items",
        )
        self.counts = dict.fromkeys(migration.RETIRED, 0)
        self.references = {"DocField": [], "Custom Field": [], "Property Setter": []}
        self.dynamic_links = []
        self.layout_fields = []
        self.deleted = []
        self.db = Mock()
        self.db.get_value.side_effect = self.get_value
        self.db.table_exists.return_value = True
        self.db.has_column.return_value = True
        self.db.count.side_effect = lambda name: self.counts.get(name, 0)
        self.db.exists.return_value = False
        self.db.get_single_value.return_value = None
        stack.enter_context(patch.object(frappe, "db", self.db, create=True))
        stack.enter_context(patch.object(frappe, "get_all", side_effect=self.get_all))
        stack.enter_context(patch.object(frappe, "get_meta", return_value=frappe._dict(issingle=0)))
        stack.enter_context(patch.object(frappe, "delete_doc", side_effect=self.delete_doc))
        stack.enter_context(patch.object(frappe, "clear_cache"))
        stack.enter_context(patch.object(frappe, "logger", return_value=Mock()))
        stack.enter_context(patch.object(migration, "get_dynamic_links", side_effect=lambda: self.dynamic_links))
        self.output = stack.enter_context(patch("builtins.print"))

    def get_value(self, doctype, name, *args, **kwargs):
        return self.definitions.get(name) if doctype == "DocType" else self.field

    def get_all(self, doctype, filters=None, **kwargs):
        if filters and "insert_after" in filters:
            return self.layout_fields
        return self.references[doctype]

    def delete_doc(self, doctype, name, **kwargs):
        self.deleted.append((doctype, name))
        if doctype == "Custom Field":
            self.field = None
        else:
            self.definitions.pop(name)

    def assert_preserved(self):
        migration.execute()
        self.assertEqual(self.deleted, [])
        self.assertIsNotNone(self.field)
        self.output.assert_called_once()
        # The retired controller must not be required to read retained rows.
        self.db.set_value.assert_called_with(
            "DocType", migration.BRIDGE, "custom", 1, update_modified=False
        )

    def test_unused_schema_removed_in_dependency_order_and_repeatable(self):
        migration.execute()
        self.assertEqual(self.deleted, [("Custom Field", migration.FIELD)] + [
            ("DocType", name) for name in migration.RETIRED
        ])
        migration.execute()
        self.assertEqual(len(self.deleted), 4)
        self.db.commit.assert_not_called()

    def test_partial_install_without_parent_or_field_is_cleaned(self):
        self.field = None
        self.definitions.pop("Item Group Template")
        migration.execute()
        self.assertEqual(self.deleted, [
            ("DocType", migration.BRIDGE), ("DocType", "Item Group Template Item")
        ])

    def test_fresh_install_with_no_retired_schema_is_noop(self):
        self.field = None
        self.definitions.clear()
        migration.execute()
        self.assertEqual(self.deleted, [])
        self.db.set_value.assert_not_called()

    def test_any_template_or_link_rows_preserve_entire_dependency(self):
        for name in migration.RETIRED:
            with self.subTest(doctype=name):
                self.counts = dict.fromkeys(migration.RETIRED, 0)
                self.counts[name] = 1
                self.output.reset_mock()
                self.assert_preserved()

    def test_foreign_template_owner_is_preserved(self):
        self.definitions["Item Group Template"].module = "Siya Clinic"
        self.assert_preserved()

    def test_standard_template_definition_is_preserved(self):
        self.definitions["Item Group Template"].custom = 0
        self.assert_preserved()

    def test_changed_custom_field_is_preserved(self):
        self.field.module = "Another App"
        self.assert_preserved()

    def test_external_static_reference_preserves_templates_even_without_rows(self):
        self.references["Custom Field"] = [frappe._dict(
            name="Patient Encounter-template", dt="Patient Encounter", fieldname="template",
            options="Item Group Template",
        )]
        self.assert_preserved()

    def test_internal_schema_references_do_not_prevent_cleanup(self):
        self.references["DocField"] = [frappe._dict(
            parent=migration.BRIDGE, fieldname="item_group_template", options="Item Group Template"
        )]
        self.references["Custom Field"] = [frappe._dict(
            name=migration.FIELD, dt="Diet Chart", fieldname=migration.FIELDNAME, options=migration.BRIDGE
        )]
        migration.execute()
        self.assertEqual(len(self.deleted), 4)

    def test_property_setter_reference_is_preserved(self):
        self.references["Property Setter"] = [frappe._dict(
            doc_type="Sales Invoice", field_name="template", value="Item Group Template"
        )]
        self.assert_preserved()

    def test_optional_auto_pex_dynamic_link_without_selections_allows_cleanup(self):
        self.dynamic_links.append(frappe._dict(
            parent="Auto Pex Item Mapping", fieldname="item_group_template", options="mapping_type"
        ))
        migration.execute()
        self.assertEqual(len(self.deleted), 4)

    def test_populated_dynamic_link_preserves_templates(self):
        self.dynamic_links.append(frappe._dict(
            parent="Auto Pex Item Mapping", fieldname="item_group_template", options="mapping_type"
        ))
        self.db.exists.return_value = "mapping-1"
        self.assert_preserved()

    def test_single_doctype_dynamic_link_is_protected(self):
        self.dynamic_links.append(frappe._dict(
            parent="External Settings", fieldname="template", options="template_type"
        ))
        self.db.get_single_value.side_effect = ["Item Group Template", "IGT-1"]
        with patch.object(frappe, "get_meta", return_value=frappe._dict(issingle=1)):
            self.assert_preserved()

    def test_foreign_bridge_is_not_converted_to_custom(self):
        self.definitions[migration.BRIDGE].module = "Another App"
        migration.execute()
        self.assertEqual(self.deleted, [])
        self.db.set_value.assert_not_called()

    def test_following_custom_fields_are_repositioned(self):
        self.layout_fields.append("Diet Chart-custom_notes")
        migration.execute()
        self.db.set_value.assert_called_with(
            "Custom Field", "Diet Chart-custom_notes", "insert_after", "custom_items", update_modified=False
        )

    def test_cleanup_runs_before_schema_sync_and_orphan_cleanup(self):
        app_path = Path(migration.__file__).parents[2]
        patches = (app_path / "patches.txt").read_text()
        self.assertIn(migration.__name__, patches.split("[post_model_sync]")[0])
        self.assertFalse((app_path / "mobileapp/doctype/diet_chart_item_group_template"
                          / "diet_chart_item_group_template.json").exists())
