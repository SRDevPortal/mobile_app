"""Regression tests for online eligibility omitted by fresh-install patch logging."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from mobile_app import hooks
from mobile_app import practitioner_setup as setup

FIELD = "custom_accept_online_appointments"
DOCTYPE = "Healthcare Practitioner"


class TestPractitionerFieldSetup(unittest.TestCase):
    def test_missing_field_is_created_once_and_defaults_to_disabled(self):
        fields = set()
        with patch.object(setup, "frappe") as f, patch.object(setup, "create_custom_fields") as create:
            f.db.exists.return_value = True
            f.get_meta.return_value.has_field.side_effect = fields.__contains__
            create.side_effect = lambda definitions, **kwargs: fields.update(
                row["fieldname"] for row in definitions[DOCTYPE]
            )
            setup.ensure_online_appointments_field()
            setup.ensure_online_appointments_field()
            create.assert_called_once()
            field = create.call_args.args[0][DOCTYPE][0]
            self.assertEqual(field["fieldname"], FIELD)
            self.assertEqual(field["fieldtype"], "Check")
            self.assertEqual(field["default"], "0")
            self.assertEqual(field["hidden"], 1)
            self.assertFalse(create.call_args.kwargs["update"])
            f.clear_cache.assert_called_once_with(doctype=DOCTYPE)
            f.db.set_value.assert_not_called()
            f.db.sql.assert_not_called()

    def test_existing_manual_field_and_doctor_settings_are_untouched(self):
        with patch.object(setup, "frappe") as f, patch.object(setup, "create_custom_fields") as create:
            f.db.exists.return_value = True
            f.get_meta.return_value.has_field.return_value = True
            setup.ensure_online_appointments_field()
            create.assert_not_called()
            f.db.set_value.assert_not_called()
            f.db.sql.assert_not_called()
            f.clear_cache.assert_not_called()
            f.get_meta.assert_called_once_with(DOCTYPE, cached=False)

    def test_healthcare_installed_later_is_repaired_on_next_attempt(self):
        with patch.object(setup, "frappe") as f, patch.object(setup, "create_custom_fields") as create:
            f.db.exists.return_value = False
            setup.ensure_online_appointments_field()
            create.assert_not_called()
            f.get_meta.assert_not_called()
            f.db.exists.return_value = True
            f.get_meta.return_value.has_field.return_value = False
            setup.ensure_online_appointments_field()
            create.assert_called_once()

    def test_install_and_migration_hooks_repair_even_with_completed_patch(self):
        hook_path = "mobile_app.practitioner_setup.setup_practitioner_diseases"
        for lifecycle in (hooks.after_install, hooks.after_migrate):
            with self.subTest(lifecycle=lifecycle):
                self.assertIn(hook_path, lifecycle)
                fields = {"gender", "status"}
                with (
                    patch.object(setup, "frappe") as f,
                    patch.object(setup, "create_custom_fields") as create,
                    patch.object(setup, "setup_disease_list"),
                    patch.object(setup, "ensure_online_charge_field"),
                ):
                    # Includes a completed Patch Log and no practitioners to backfill.
                    f.db.exists.return_value = True
                    f.get_all.return_value = []
                    f.get_meta.return_value.has_field.side_effect = fields.__contains__
                    f.get_meta.return_value.fields = [SimpleNamespace(fieldname="gender")]

                    def create_fields(definitions, **kwargs):
                        for field in definitions[DOCTYPE]:
                            if field["fieldname"] == "custom_accept_opd_appointments":
                                self.assertIn(FIELD, fields, "Create online before OPD references it")
                            fields.add(field["fieldname"])

                    create.side_effect = create_fields
                    setup.setup_practitioner_diseases()
                    setup.setup_practitioner_diseases()
                    creations = [row for call in create.call_args_list
                                 for row in call.args[0][DOCTYPE] if row["fieldname"] == FIELD]
                    self.assertEqual(len(creations), 1)
                    self.assertIn(FIELD, fields)
                    self.assertTrue(all(call.args[0] != "Patch Log" for call in f.db.exists.call_args_list))


if __name__ == "__main__":
    unittest.main()
