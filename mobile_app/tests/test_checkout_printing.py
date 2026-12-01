"""Exercise Frappe serialization with malformed virtual dropdown metadata."""
import unittest
from copy import deepcopy
from unittest.mock import patch

import frappe
from frappe.model.base_document import BaseDocument
from mobile_app.checkout_printing import prepare_virtual_selects_for_print


class PrintMeta:
    def __init__(self, fields):
        self.fields = [frappe._dict(field) for field in fields]
        self._fields = {field.fieldname: field for field in self.fields}

    def get_field(self, name):
        return self._fields.get(name)

    def get_valid_columns(self):
        return list(self._fields)

    def get_table_fields(self):
        return [field for field in self.fields if field.fieldtype == "Table"]


class TestCheckoutPrinting(unittest.TestCase):
    def setUp(self):
        # Use Frappe's real BaseDocument.as_dict and safe_eval; only globals need
        # isolation from a site's DB/session for these serialization tests.
        self.globals = patch("frappe.utils.safe_exec.get_safe_globals", return_value={})
        self.globals.start()
        self.addCleanup(self.globals.stop)

    def document(self, fields, values=None, cls=BaseDocument):
        meta = PrintMeta(fields)
        with patch.object(frappe, "get_meta", return_value=meta):
            doc = cls.__new__(cls)
            doc.flags = frappe._dict()
            cls.__init__(doc, {"doctype": "Patient Encounter", **(values or {})})
        doc.meta = meta
        doc.permitted_fieldnames = set(meta.get_valid_columns())
        return doc

    def dropdown(self, name="visit_type", options="New\nFollow Up", virtual=1):
        return dict(fieldname=name, fieldtype="Select", is_virtual=virtual, options=options)

    def test_reproduces_follow_up_syntax_error_and_renders_existing_value(self):
        doc = self.document([self.dropdown()], {"visit_type": "Follow Up"})
        original_meta = doc.meta
        with self.assertRaises(SyntaxError):
            doc.as_dict()
        prepare_virtual_selects_for_print(doc)
        self.assertEqual(doc.as_dict()["visit_type"], "Follow Up")
        self.assertIsNot(doc.meta, original_meta)
        self.assertEqual(original_meta.get_field("visit_type").options, "New\nFollow Up")
        self.assertEqual(doc.meta.get_field("visit_type").is_virtual, 1)

    def test_permission_denied_virtual_field_stays_excluded(self):
        doc = self.document([self.dropdown()], {"visit_type": "Follow Up"})
        doc.permitted_fieldnames = set()
        prepare_virtual_selects_for_print(doc)
        self.assertNotIn("visit_type", doc.as_dict())

    def test_valid_masking_and_select_expressions_still_evaluate(self):
        doc = self.document([
            self.dropdown(),
            self.dropdown("computed_type", "'Follow Up'"),
            dict(fieldname="mask_mobile", fieldtype="Data", is_virtual=1,
                 options="'******' + doc.phone[-4:]"),
        ], {"phone": "9876543210"})
        prepare_virtual_selects_for_print(doc)
        result = doc.as_dict()
        self.assertEqual(result["mask_mobile"], "******3210")
        self.assertEqual(result["computed_type"], "Follow Up")

    def test_controller_property_takes_precedence_over_options(self):
        class PropertyDocument(BaseDocument):
            @property
            def visit_type(self):
                return "Computed visit type"
        doc = self.document([self.dropdown()], cls=PropertyDocument)
        original_meta = doc.meta
        prepare_virtual_selects_for_print(doc)
        self.assertIs(doc.meta, original_meta)
        self.assertEqual(doc.as_dict()["visit_type"], "Computed visit type")

    def test_child_table_serialization_is_also_prepared(self):
        child = self.document([self.dropdown()], {"visit_type": "Follow Up"})
        original_meta = child.meta
        parent = self.document([dict(fieldname="items", fieldtype="Table")])
        parent.items = [child]
        prepare_virtual_selects_for_print(parent)
        self.assertEqual(parent.as_dict()["items"][0]["visit_type"], "Follow Up")
        self.assertEqual(original_meta.get_field("visit_type").options, "New\nFollow Up")

    def test_nonvirtual_dropdown_and_other_errors_are_unchanged(self):
        doc = self.document([self.dropdown(virtual=0)], {"visit_type": "Follow Up"})
        original_meta = doc.meta
        prepare_virtual_selects_for_print(doc)
        self.assertIs(doc.meta, original_meta)
        self.assertEqual(doc.as_dict()["visit_type"], "Follow Up")
        bad = self.document([dict(fieldname="broken", fieldtype="Data", is_virtual=1,
                                  options="New\nFollow Up")])
        prepare_virtual_selects_for_print(bad)
        with self.assertRaises(SyntaxError):
            bad.as_dict()
        runtime_error = self.document([self.dropdown(options="1 / 0")])
        prepare_virtual_selects_for_print(runtime_error)
        with self.assertRaises(ZeroDivisionError):
            runtime_error.as_dict()

    def test_missing_virtual_value_is_not_invented(self):
        doc = self.document([self.dropdown()])
        prepare_virtual_selects_for_print(doc)
        self.assertIsNone(doc.as_dict()["visit_type"])

    def test_print_copy_does_not_change_source_document_or_shared_metadata(self):
        doc = self.document([self.dropdown()], {"visit_type": "Follow Up"})
        original_meta = doc.meta
        printable = deepcopy(doc)
        with patch.object(frappe, "get_meta", return_value=original_meta):
            prepare_virtual_selects_for_print(printable)
        printable.permitted_fieldnames = {"visit_type"}
        self.assertEqual(printable.as_dict()["visit_type"], "Follow Up")
        self.assertEqual(doc.visit_type, "Follow Up")
        self.assertEqual(doc.meta.get_field("visit_type").options, "New\nFollow Up")
        with self.assertRaises(SyntaxError):
            doc.as_dict()
