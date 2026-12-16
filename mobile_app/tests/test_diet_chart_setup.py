"""Diet Chart setup must work without the retired item group templates."""

import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

import frappe

from mobile_app import diet_chart_setup, hooks


class TestDietChartSetup(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.existing = {"Diet Chart", "Item"}
        self.db = stack.enter_context(patch.object(frappe, "db", Mock(), create=True))
        self.db.exists.side_effect = lambda doctype, name: name in self.existing
        self.get_doc = stack.enter_context(patch.object(frappe, "get_doc"))
        self.reload = stack.enter_context(patch.object(frappe, "reload_doc", side_effect=self.reload_doc))
        self.fields = stack.enter_context(patch.object(
            diet_chart_setup, "create_custom_fields", side_effect=self.create_fields,
        ))

    def reload_doc(self, module, kind, name):
        self.assertEqual((module, kind, name), ("mobileapp", "doctype", "diet_chart_item"))
        self.existing.add("Diet Chart Item")

    def create_fields(self, definitions):
        self.assertEqual(
            {field["fieldname"] for field in definitions["Diet Chart"]},
            {"custom_diet_chart_pdf", "custom_items"},
        )
        for field in definitions["Diet Chart"]:
            if field["fieldtype"] == "Table MultiSelect":
                self.assertIn(field["options"], self.existing)

    def test_install_and_repeated_migration_work_without_templates(self):
        hook = "mobile_app.diet_chart_setup.after_migrate"
        self.assertIn(hook, hooks.after_install)
        self.assertIn(hook, hooks.after_migrate)
        diet_chart_setup.after_migrate()
        diet_chart_setup.after_migrate()
        self.assertEqual(self.fields.call_count, 2)
        self.get_doc.assert_not_called()
        self.db.commit.assert_not_called()

    def test_existing_templates_are_not_modified_or_recreated(self):
        self.existing.update({"Item Group Template", "Item Group Template Item"})
        diet_chart_setup.after_migrate()
        self.get_doc.assert_not_called()
        self.db.set_value.assert_not_called()

    def test_sites_without_diet_chart_are_unchanged(self):
        self.existing.remove("Diet Chart")
        diet_chart_setup.after_migrate()
        self.get_doc.assert_not_called()
        self.reload.assert_not_called()
        self.fields.assert_not_called()

    def test_pdf_validation_remains_available(self):
        for value in (None, "/files/diet.pdf", "https://example.com/diet.PDF?download=1"):
            diet_chart_setup.validate_pdf({"custom_diet_chart_pdf": value})
        with (
            patch.object(diet_chart_setup, "_", side_effect=lambda text: text),
            patch.object(frappe, "throw", side_effect=ValueError),
            self.assertRaises(ValueError),
        ):
            diet_chart_setup.validate_pdf({"custom_diet_chart_pdf": "/files/diet.txt"})


class TestDietChartCheckout(unittest.TestCase):
    def test_checkout_uses_diet_content_without_template_queries(self):
        from mobile_app.api import opd_queue

        encounter = frappe._dict(diet_chart="Test diet")
        chart = frappe._dict(diet_chart_name="Test diet", instructions="Regular meals",
                             allowed_foods="Vegetables", restricted_foods="Added sugar")

        def viewer(doc, fields):
            return {"fields": [{"fieldname": name, "value": doc.get(name)} for name in sorted(fields)]}

        with (
            patch.object(frappe, "get_doc", return_value=chart) as get_doc,
            patch.object(opd_queue, "_viewer_record", side_effect=viewer),
        ):
            result = opd_queue._checkout_documents(encounter)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["id"], "diet")
        self.assertEqual({row["fieldname"]: row["value"] for row in result[0]["fields"]}, dict(chart))
        get_doc.assert_called_once_with("Diet Chart", "Test diet")
