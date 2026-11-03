from datetime import date
import json
from pathlib import Path
import unittest
from unittest.mock import Mock

import frappe
from RestrictedPython import compile_restricted
from RestrictedPython.Guards import safe_builtins
from frappe.utils import safe_exec as sandbox


class TestCheckoutServerScript(unittest.TestCase):
    def run_script(self, selected_date=None, roles=None):
        path = Path(__file__).resolve().parents[2] / 'scripts' / 'opd_checkout_server_script.py'
        code = compile_restricted(path.read_text(), policy=sandbox.FrappeTransformer)
        records = []
        statuses = {}
        for day in ['2026-10-27', '2026-11-03']:
            for state in ['draft', 'submitted', 'unlinked', 'appointment-completed']:
                name = day + '-' + state
                visit = dict(name=name, clinic='clinic', status='Completed', visit_date=day,
                             stages=[{'state': 'Completed'}], encounter=None if state == 'unlinked' else name)
                statuses[name] = 1 if state == 'submitted' else 0
                records.append(dict(opd_visit_date=day, opd_payload=json.dumps(visit)))

        def call(method, **kwargs):
            if method.endswith('.get_roles'):
                return ['OPD Staff'] if roles is None else roles
            if method.endswith('.get_setup'):
                return {'rooms': []}
            if method.endswith('.get_visit'):
                name = kwargs['visit']
                return {'name': name, 'visit_date': name[:10], 'token': name,
                        'appointment_status': 'Completed' if name.endswith('appointment-completed') else 'Checked In'}
            raise AssertionError(method)

        def get_all(doctype, filters, **kwargs):
            self.assertEqual(doctype, 'Mobile Appointment Workflow')
            self.assertEqual(filters['opd_visit_date'], selected_date or '2026-11-03')
            return [row for row in records if row['opd_visit_date'] == filters['opd_visit_date']]

        fake = frappe._dict(
            form_dict=frappe._dict(clinic='clinic', date=selected_date), session=frappe._dict(user='staff'),
            utils=frappe._dict(today=lambda: '2026-11-03', getdate=lambda value: date.fromisoformat(value)),
            call=call, get_all=get_all, response={},
            db=frappe._dict(get_value=lambda doctype, name, field: statuses[name]),
            throw=Mock(side_effect=frappe.PermissionError), PermissionError=frappe.PermissionError,
        )
        scope = {'__builtins__': safe_builtins, 'frappe': fake, 'json': frappe._dict(loads=json.loads),
                 '_getattr_': sandbox._getattr_for_safe_exec, '_getitem_': sandbox._getitem,
                 '_getiter_': iter, '_write_': sandbox._write}
        scope.update(sandbox.get_python_builtins())
        exec(code, scope)
        return fake.response['message']

    def test_default_is_today_and_submitted_encounters_are_excluded(self):
        result = self.run_script()
        self.assertEqual(result['date'], '2026-11-03')
        self.assertEqual([row['name'] for row in result['visits']],
                         ['2026-11-03-draft', '2026-11-03-unlinked'])

    def test_selected_date_only_returns_that_days_pending_visits(self):
        result = self.run_script('2026-10-27')
        self.assertEqual(result['date'], '2026-10-27')
        self.assertEqual([row['name'] for row in result['visits']],
                         ['2026-10-27-draft', '2026-10-27-unlinked'])

    def test_no_visits_on_selected_date(self):
        self.assertEqual(self.run_script('2026-09-01')['visits'], [])

    def test_unauthorized_role_is_rejected(self):
        with self.assertRaises(frappe.PermissionError):
            self.run_script(roles=['Physician'])
