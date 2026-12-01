"""Regression coverage for sites without the optional clinic template app."""

import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

import frappe

from mobile_app import diet_chart_setup, hooks


class TestDietChartSetup(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.existing = {"Diet Chart", "Item", "Item Tax Template"}
        self.created = []
        self.db = stack.enter_context(patch.object(frappe, "db", Mock(), create=True))
        self.db.exists.side_effect = lambda doctype, name: name in self.existing
        self.get_doc = stack.enter_context(patch.object(frappe, "get_doc", side_effect=self.document))
        self.reload = stack.enter_context(patch.object(frappe, "reload_doc", side_effect=self.reload_doc))
        self.fields = stack.enter_context(patch.object(
            diet_chart_setup, "create_custom_fields", side_effect=self.create_fields,
        ))

    def document(self, definition):
        doc = Mock()

        def insert(**kwargs):
            # Frappe requires each Link/Table target to exist at creation time.
            for field in definition["fields"]:
                if field["fieldtype"] in ("Link", "Table"):
                    self.assertIn(field["options"], self.existing)
            self.assertEqual(definition["module"], "MobileApp")
            self.existing.add(definition["name"])
            self.created.append(definition["name"])
            return doc

        doc.insert.side_effect = insert
        return doc

    def reload_doc(self, module, kind, name):
        self.assertIn("Item Group Template", self.existing)
        self.existing.add({
            "diet_chart_item": "Diet Chart Item",
            "diet_chart_item_group_template": "Diet Chart Item Group Template",
        }[name])

    def create_fields(self, definitions):
        for field in definitions["Diet Chart"]:
            if field["fieldtype"] == "Table MultiSelect":
                self.assertIn(field["options"], self.existing)

    def test_install_and_migrate_create_dependencies_before_link_fields(self):
        hook = "mobile_app.diet_chart_setup.after_migrate"
        self.assertIn(hook, hooks.after_install)
        self.assertIn(hook, hooks.after_migrate)
        diet_chart_setup.after_migrate()
        diet_chart_setup.after_migrate()
        self.assertEqual(self.created, ["Item Group Template Item", "Item Group Template"])
        self.assertEqual(self.fields.call_count, 2)
        self.db.commit.assert_not_called()

    def test_existing_template_schema_and_permissions_are_not_overwritten(self):
        self.existing.update({"Item Group Template Item", "Item Group Template"})
        diet_chart_setup.after_migrate()
        self.get_doc.assert_not_called()
        self.db.set_value.assert_not_called()
        self.fields.assert_called_once()

    def test_partial_setup_resumes_without_recreating_child(self):
        self.existing.add("Item Group Template Item")
        diet_chart_setup.after_migrate()
        self.assertEqual(self.created, ["Item Group Template"])

    def test_sites_without_diet_chart_are_unchanged(self):
        self.existing.remove("Diet Chart")
        diet_chart_setup.after_migrate()
        self.get_doc.assert_not_called()
        self.reload.assert_not_called()
        self.fields.assert_not_called()


if __name__ == "__main__":
    unittest.main()
