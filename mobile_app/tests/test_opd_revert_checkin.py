"""Transactional coverage for reversing an unused OPD check-in."""
import unittest
from unittest.mock import patch

import frappe
from mobile_app import opd_store as store
from mobile_app.api import opd_queue as api, appointment_calendar as cal
from mobile_app.tests import test_opd_queue as fixtures


class TestRevertCheckin(unittest.TestCase):
    setUp = fixtures.TestOPDQueue.setUp
    tearDown = fixtures.TestOPDQueue.tearDown
    req = fixtures.TestOPDQueue.req
    visit = fixtures.TestOPDQueue.visit
    act = fixtures.TestOPDQueue.act
    open_room = fixtures.TestOPDQueue.open_room
    stage = fixtures.TestOPDQueue.stage

    def revert(self, visit, **kwargs):
        return api.visit_action(self.clinic, kwargs.pop('request_id', self.req()),
            visit['name'], kwargs.pop('revision', visit['revision']),
            'revert_checkin', kwargs.pop('reason', 'Patient has not arrived'), **kwargs)

    def test_walkin_revert_is_audited_idempotent_and_allows_new_token(self):
        visit = self.visit()
        self.assertTrue(visit['can_revert_checkin'])
        request = self.req()
        result = self.revert(visit, request_id=request)
        self.assertEqual(result['status'], 'Reverted')
        self.assertEqual(self.revert(visit, request_id=request), result)
        self.assertFalse(store.records('Visit', {'name': visit['name']}))
        events = store.records('Event', {'clinic': self.clinic, 'operation': 'visit_action'})
        event = next(e for e in events if frappe.parse_json(e.response_json).get('status') == 'Reverted')
        self.assertEqual(event.reason, 'Patient has not arrived')
        self.assertEqual(frappe.parse_json(event.response_json)['previous_visit']['name'], visit['name'])
        next_visit = api.check_in(self.clinic, self.req(), self.departments[0], self.doctors[0], patient=visit['patient'])
        self.assertNotEqual(next_visit['name'], visit['name'])
        self.assertNotEqual(next_visit['token'], visit['token'])

    def test_linked_appointment_returns_to_approved_and_can_check_in_again(self):
        visit = self.visit()
        encounter = 'opd-revert-' + self.suffix
        frappe.get_doc({'doctype': 'Patient Encounter', 'name': encounter, 'patient': visit['patient'],
            'practitioner': self.doctors[0], 'sr_encounter_type': 'Appointment', 'sr_encounter_place': 'OPD',
            'pe_appointment_date': frappe.utils.today(), 'encounter_date': frappe.utils.today()}).db_insert()
        cal.update_appointment('Patient Encounter', encounter, 'approve', 'Pending')
        args = dict(clinic=self.clinic, department=self.departments[0], doctor=self.doctors[0],
            source_doctype='Patient Encounter', source_name=encounter)
        linked = api.check_in(request_id=self.req(), **args)
        self.assertEqual(linked['name'], visit['name'])
        self.revert(linked)
        state = cal._workflow('Patient Encounter', encounter)
        self.assertEqual(state.workflow_status, 'Approved')
        self.assertFalse(state.checked_in_at)
        self.assertFalse(api.find_visit('Patient Encounter', encounter))
        self.assertEqual(frappe.db.get_value('Patient Encounter', encounter, cal.APPOINTMENT_STATUS_FIELD), 'Approved')
        next_visit = api.check_in(request_id=self.req(), **args)
        self.assertNotEqual(next_visit['name'], linked['name'])
        self.assertEqual(next_visit['appointment_status'], 'Checked In')

    def test_called_then_absent_requeued_and_rerouted_cannot_revert(self):
        visit = self.visit()
        session = self.open_room(1)
        self.act(session, 'call_next')
        with self.assertRaises(frappe.TimestampMismatchError): self.revert(visit)
        current = self.stage(visit)
        self.assertFalse(current['can_revert_checkin'])
        with self.assertRaises(frappe.ValidationError): self.revert(current)
        self.act(session, 'absent')
        current = self.stage(visit)
        api.visit_action(self.clinic, self.req(), visit['name'], current['revision'], 'requeue', 'Try again')
        current = self.stage(visit)
        with self.assertRaises(frappe.ValidationError): self.revert(current)
        api.visit_action(self.clinic, self.req(), visit['name'], current['revision'], 'reroute', 'Change route',
            self.departments[1], self.doctors[1])
        with self.assertRaises(frappe.ValidationError): self.revert(self.stage(visit))

    def test_in_progress_and_later_stages_cannot_revert(self):
        visit = self.visit()
        session = self.open_room(1)
        self.act(session, 'call_next'); self.act(session, 'start')
        with self.assertRaises(frappe.ValidationError): self.revert(self.stage(visit))
        self.act(session, 'complete')
        current = self.stage(visit)
        self.assertEqual(current['stage_index'], 1)
        self.assertFalse(current['can_revert_checkin'])
        with self.assertRaises(frappe.ValidationError): self.revert(current)

    def test_legacy_call_history_blocks_revert_even_if_stage_was_replaced(self):
        visit = self.visit(); session = self.open_room(1)
        self.act(session, 'call_next'); self.act(session, 'absent')
        doc = api._get('Visit', visit['name'], self.clinic)
        doc.ever_called = False
        doc.stages[0].update(state='Waiting', called_at=None, session=None)
        previous = frappe.flags.in_opd_mutation
        try:
            frappe.flags.in_opd_mutation = True
            api._save(doc)
        finally:
            frappe.flags.in_opd_mutation = previous
        with self.assertRaises(frappe.ValidationError): self.revert(api._visit_data(doc))

    def test_reason_permission_and_branch_are_required(self):
        visit = self.visit()
        with self.assertRaises(frappe.ValidationError): self.revert(visit, reason='')
        with patch.object(api, '_require_appointment_operator', side_effect=frappe.PermissionError):
            with self.assertRaises(frappe.PermissionError): self.revert(visit)
        with self.assertRaises(frappe.PermissionError):
            api._get('Visit', visit['name'], 'other-branch')
        self.assertEqual(self.stage(visit)['status'], 'Active')

    def test_pending_token_message_is_cancelled(self):
        visit = self.visit()
        frappe.db.set_value('OPD Token Notification', visit['name'], {'status': 'Queued', 'retryable': 1})
        self.revert(visit)
        notification = frappe.db.get_value('OPD Token Notification', visit['name'], ['status', 'retryable'], as_dict=True)
        self.assertEqual(notification.status, 'Skipped')
        self.assertFalse(notification.retryable)

    def test_failure_restores_queue_attachment_atomically(self):
        visit = self.visit()
        with patch.object(frappe, 'publish_realtime', side_effect=RuntimeError('test failure')):
            with self.assertRaises(RuntimeError): self.revert(visit)
        self.assertEqual(self.stage(visit)['status'], 'Active')
        self.assertTrue(self.stage(visit)['can_revert_checkin'])

    def test_direct_appointment_reversal_and_new_visit(self):
        patient = 'opd-revert-patient-' + self.suffix
        encounter = 'opd-revert-direct-' + self.suffix
        frappe.get_doc({'doctype': 'Patient', 'name': patient, 'patient_name': 'Revert test'}).db_insert()
        frappe.get_doc({'doctype': 'Patient Encounter', 'name': encounter, 'patient': patient,
            'practitioner': self.doctors[0], 'sr_encounter_type': 'Appointment', 'sr_encounter_place': 'OPD',
            'pe_appointment_date': frappe.utils.today(), 'encounter_date': frappe.utils.today()}).db_insert()
        cal.update_appointment('Patient Encounter', encounter, 'approve', 'Pending')
        args = dict(clinic=self.clinic, department=self.departments[0], doctor=self.doctors[0],
            source_doctype='Patient Encounter', source_name=encounter)
        visit = api.check_in(request_id=self.req(), **args)
        self.revert(visit)
        self.assertEqual(cal._workflow('Patient Encounter', encounter).workflow_status, 'Approved')
        self.assertFalse(api.find_visit('Patient Encounter', encounter))
        next_visit = api.check_in(request_id=self.req(), **args)
        self.assertNotEqual(next_visit['name'], visit['name'])
        self.assertNotEqual(next_visit['token'], visit['token'])
