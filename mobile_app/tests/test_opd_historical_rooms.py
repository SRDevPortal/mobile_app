import inspect
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import frappe
from RestrictedPython import compile_restricted
from RestrictedPython.Guards import guarded_iter_unpack_sequence, safe_builtins
from frappe.utils import safe_exec as sandbox
from mobile_app.api import opd_queue as api


class TestHistoricalRooms(unittest.TestCase):
    def visit(self):
        return frappe._dict(name='visit', clinic='clinic', patient='patient',
                            stages=[frappe._dict(room='old'), frappe._dict(room='current'), frappe._dict(room='old')])

    def test_missing_rooms_get_a_fallback_without_changing_the_visit(self):
        visit = self.visit()
        room = frappe._dict(name='current', clinic='clinic', room_number='8')
        with patch.object(api.store, 'records', side_effect=[[], [room]]):
            self.assertEqual(api._visit_room_rows(visit, 'clinic'), [
                {'name': 'old', 'room_number': 'Unavailable'}, {'name': 'current', 'room_number': '8'}])
        self.assertEqual(visit.stages[0].room, 'old')

    def test_existing_room_in_another_clinic_is_rejected(self):
        with patch.object(api.store, 'records', return_value=[frappe._dict(clinic='other')]), \
             patch.object(frappe, 'throw', side_effect=frappe.PermissionError):
            with self.assertRaises(frappe.PermissionError):
                api._visit_room_rows(self.visit(), 'clinic')

    def test_patient_overview_uses_fallback_rooms(self):
        with patch.object(api, '_access'), patch.object(api, '_get', return_value=self.visit()), \
             patch.object(frappe, 'get_doc'), patch.object(api, '_viewer_record', return_value={'fields': []}), \
             patch.object(frappe, 'has_permission', return_value=False), \
             patch.object(api, '_visit_data', return_value={'name': 'visit'}), \
             patch.object(api.store, 'records', return_value=[]):
            result = inspect.unwrap(api.patient_overview)('clinic', 'visit')
        self.assertEqual([room['room_number'] for room in result['rooms']], ['Unavailable', 'Unavailable'])


class TestHistoricalRoomServerScript(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[2] / 'scripts' / 'opd_patient_overview_server_script.py'
        self.code = compile_restricted(path.read_text(), policy=sandbox.FrappeTransformer)
        self.visit = TestHistoricalRooms().visit()
        self.get_visit = Mock(return_value=self.visit)
        fields = [frappe._dict(fieldname='sex', label='Sex', fieldtype='Data'),
                  frappe._dict(fieldname='restricted', fieldtype='Data', permlevel=1),
                  frappe._dict(fieldname='password', fieldtype='Password')]
        self.patient = Mock(doctype='Patient', meta=frappe._dict(fields=fields))
        self.patient.name = 'patient'
        self.patient.get_permlevel_access.return_value = [0]
        self.patient.get.side_effect = {'sex': 'Female'}.get
        self.room_clinic = 'clinic'

    def run_script(self):
        def call(method, **kwargs):
            if method.endswith('.get_visit'):
                return self.get_visit(**kwargs)
            if method == 'frappe.client.has_permission':
                return {'has_permission': False}
            raise AssertionError(method)

        def get_all(doctype, filters, **kwargs):
            if filters['record_id'] == 'old':
                return []
            return [dict(clinic=self.room_clinic, payload=json.dumps(dict(clinic=self.room_clinic, room_number='8')))]

        fake = frappe._dict(form_dict=frappe._dict(clinic='clinic', visit='visit'), call=call,
                            get_doc=Mock(return_value=self.patient), get_all=get_all, response={},
                            throw=Mock(side_effect=frappe.PermissionError), PermissionError=frappe.PermissionError)
        scope = {'__builtins__': safe_builtins, 'frappe': fake, 'json': frappe._dict(loads=json.loads),
                 '_getattr_': sandbox._getattr_for_safe_exec, '_getitem_': sandbox._getitem,
                 '_getiter_': iter, '_write_': sandbox._write,
                 '_iter_unpack_sequence_': guarded_iter_unpack_sequence}
        scope.update(sandbox.get_python_builtins())
        exec(self.code, scope)
        return fake.response['message']

    def test_missing_room_no_longer_blocks_patient_overview(self):
        result = self.run_script()
        self.assertEqual(result['rooms'], [{'name': 'old', 'room_number': 'Unavailable'},
                                          {'name': 'current', 'room_number': '8'}])
        self.assertEqual([field['fieldname'] for field in result['patient']['fields']], ['sex'])
        self.patient.check_permission.assert_called_once_with('read')
        self.patient.apply_fieldlevel_read_permissions.assert_called_once()

    def test_visit_access_is_still_required(self):
        self.get_visit.side_effect = frappe.PermissionError
        with self.assertRaises(frappe.PermissionError):
            self.run_script()
        self.patient.check_permission.assert_not_called()

    def test_patient_read_permission_is_still_required(self):
        self.patient.check_permission.side_effect = frappe.PermissionError
        with self.assertRaises(frappe.PermissionError):
            self.run_script()

    def test_room_in_another_clinic_is_still_rejected(self):
        self.room_clinic = 'other'
        with self.assertRaises(frappe.PermissionError):
            self.run_script()
