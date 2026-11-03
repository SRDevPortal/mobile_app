import inspect
import unittest
from unittest.mock import Mock, patch

import frappe
from mobile_app import autosave_settings as settings, hooks


class TestAutosaveSettings(unittest.TestCase):
    def test_setup_is_registered_for_install_and_migrate(self):
        self.assertIn('mobile_app.autosave_settings.after_migrate', hooks.after_install)
        self.assertIn('mobile_app.autosave_settings.after_migrate', hooks.after_migrate)
        self.assertIn('mobile_app.opd_store.protect_settings', hooks.doc_events['Healthcare Settings']['validate'])
        self.assertIn('mobile_app.autosave_settings.validate', hooks.doc_events['Healthcare Settings']['validate'])

    def run_setup(self, existing=None, scripts=None):
        values = dict(existing or {})
        db = Mock()
        db.exists.return_value = True
        db.sql.side_effect = lambda *args: list(values.items())
        db.set_single_value.side_effect = lambda doctype, field, value: values.update({field: value})
        with patch.object(frappe, 'db', db, create=True), \
             patch.object(frappe, 'get_all', return_value=scripts or []), \
             patch.object(frappe, 'clear_cache') as clear, \
             patch('frappe.custom.doctype.custom_field.custom_field.create_custom_fields') as create:
            settings.after_migrate()
            settings.after_migrate()
        return values, db, create, clear

    def test_setup_adds_mobile_app_fields_and_defaults_once(self):
        values, db, create, _ = self.run_setup()
        self.assertEqual(values, {settings.ENABLED: 1, settings.DELAY: 30})
        self.assertEqual(db.set_single_value.call_count, 2)
        fields = create.call_args.args[0]['Healthcare Settings']
        self.assertEqual(len(fields), 3)
        self.assertTrue(all(field['module'] == 'MobileApp' for field in fields))

    def test_migration_preserves_disabled_and_custom_delay(self):
        values, db, _, _ = self.run_setup({settings.ENABLED: '0', settings.DELAY: '90'})
        self.assertEqual(values, {settings.ENABLED: '0', settings.DELAY: '90'})
        db.set_single_value.assert_not_called()

    def test_only_known_temporary_autosave_override_is_retired(self):
        temporary = frappe._dict(name='Autosave Delay', script="""
            const AUTOSAVE_SECONDS = 60;
            if (window.location.hostname !== 'sriaas.butest.tech') return;
            state.sriaas_delay_installed = true;
            frm.$wrapper.off('.appointment_autosave');
        """)
        unrelated = frappe._dict(name='Restore Submit', script='frm.toolbar.can_submit = function() {};')
        values, db, _, clear = self.run_setup(scripts=[temporary, unrelated])
        self.assertEqual(values[settings.DELAY], 60)
        self.assertTrue(all(call.args == ('Client Script', temporary.name, 'enabled', 0) for call in db.set_value.call_args_list))
        clear.assert_called_with(doctype='Patient Encounter')

    def test_settings_validation(self):
        with patch.object(frappe, 'throw', side_effect=frappe.ValidationError), patch.object(settings, '_', side_effect=lambda s: s):
            for value in [None, '', 0, -1, 1.5, 3601, 'bad', float('inf')]:
                with self.subTest(value=value), self.assertRaises(frappe.ValidationError):
                    settings.validate(frappe._dict({settings.ENABLED: 1, settings.DELAY: value}))
            for value in [1, 30, '60', 3600]:
                settings.validate(frappe._dict({settings.ENABLED: 1, settings.DELAY: value}))
            settings.validate(frappe._dict({settings.ENABLED: 0, settings.DELAY: None}))

    def test_endpoint_exposes_only_autosave_values(self):
        with patch.object(frappe, 'session', frappe._dict(user='doctor'), create=True), \
             patch.object(frappe, 'has_permission', return_value=True), \
             patch.object(settings, '_stored_values', return_value={settings.ENABLED: '0', settings.DELAY: '45'}):
            self.assertEqual(inspect.unwrap(settings.get_settings)(), {'enabled': False, 'delay_seconds': 45})

    def test_endpoint_requires_encounter_access(self):
        for user, permitted in [('Guest', True), ('unrelated-user', False)]:
            with patch.object(frappe, 'session', frappe._dict(user=user), create=True), \
                 patch.object(frappe, 'has_permission', return_value=permitted), \
                 patch.object(settings, '_stored_values') as read, \
                 patch.object(settings, '_', side_effect=lambda s: s), \
                 patch.object(frappe, 'throw', side_effect=frappe.PermissionError):
                with self.assertRaises(frappe.PermissionError):
                    inspect.unwrap(settings.get_settings)()
                read.assert_not_called()
