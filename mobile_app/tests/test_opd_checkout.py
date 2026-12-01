"""Checkout guards without a site; integration is separately exercised on local fixtures."""
import unittest
import inspect
from datetime import date
from contextlib import ExitStack
from unittest.mock import Mock, patch
import frappe
from mobile_app.api import opd_queue as api
from mobile_app.api import appointment_calendar as cal


class TestCheckoutList(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(api, '_access'))
        self.stack.enter_context(patch.object(api, '_checkout_access'))
        self.stack.enter_context(patch.object(api, '_roles', return_value={'Appointment Receptionist'}))
        self.stack.enter_context(patch.object(api, '_value', return_value='Clinic'))
        self.stack.enter_context(patch.object(api, 'getdate', side_effect=lambda value=None: date.fromisoformat(value or '2026-11-03')))
        self.visits = []
        self.encounters = {}
        self.appointments = {}
        self.workflows = {}
        self.records = self.stack.enter_context(patch.object(api.store, 'records', side_effect=lambda kind, filters: [
            visit for visit in self.visits if all(visit.get(key) == value for key, value in filters.items())
        ] if kind == 'Visit' else []))
        self.get_all = self.stack.enter_context(patch.object(frappe, 'get_all', side_effect=self.read_records))

    def read_records(self, doctype, filters, fields):
        records = {'Patient Encounter': self.encounters, 'Mobile App Appointment': self.appointments,
                   cal.WORKFLOW: self.workflows}[doctype]
        return [records[name] for name in filters['name'][1] if name in records]

    def visit(self, name, docstatus=None, source=None, date='2026-11-03'):
        encounter = 'encounter-' + name
        row = frappe._dict(name=name, clinic='clinic', route_id='route', token_number=len(self.visits) + 1,
                          visit_date=date, status='Completed', stages=[frappe._dict(state='Completed')])
        if docstatus is not None:
            self.encounters[encounter] = frappe._dict(name=encounter, docstatus=docstatus)
            if source == 'Patient Encounter':
                row.update(source_doctype=source, source_name=encounter)
            elif source == 'Mobile App Appointment':
                row.update(source_doctype=source, source_name='appointment-' + name)
                self.appointments[row.source_name] = frappe._dict(name=row.source_name, patient_encounter=encounter)
            else:
                row.encounter = encounter
        if row.source_doctype:
            key = cal._key(row.source_doctype, row.source_name)
            self.workflows[key] = frappe._dict(name=key, workflow_status='Checked In')
        self.visits.append(row)
        return row

    def test_submitted_encounters_are_excluded_for_every_link_type(self):
        for source in (None, 'Patient Encounter', 'Mobile App Appointment'):
            self.visit('submitted-' + str(source), 1, source)
        self.visit('old-draft', 0, date='2026-10-27')
        self.visit('new-draft', 0, date='2026-11-03')
        self.visit('unlinked')
        self.assertEqual([v['name'] for v in inspect.unwrap(api.checkout_list)('clinic')['visits']],
                         ['new-draft', 'unlinked'])

    def test_default_checkout_date_is_today(self):
        self.visit('yesterday', 0, date='2026-11-02')
        self.visit('today', 0)
        result = inspect.unwrap(api.checkout_list)('clinic')
        self.assertEqual(result['date'], '2026-11-03')
        self.assertEqual([row['name'] for row in result['visits']], ['today'])
        self.records.assert_any_call('Visit', {'clinic': 'clinic', 'status': 'Completed', 'visit_date': '2026-11-03'})

    def test_selected_date_keeps_drafts_and_excludes_submitted_encounters(self):
        self.visit('old-draft', 0, date='2026-10-27')
        self.visit('old-submitted', 1, date='2026-10-27')
        self.visit('today', 0)
        result = inspect.unwrap(api.checkout_list)('clinic', date='2026-10-27')
        self.assertEqual(result['date'], '2026-10-27')
        self.assertEqual([row['name'] for row in result['visits']], ['old-draft'])

    def test_date_without_pending_visits_returns_empty_list(self):
        self.visit('today', 0)
        result = inspect.unwrap(api.checkout_list)('clinic', date='2026-10-01')
        self.assertEqual(result['date'], '2026-10-01')
        self.assertEqual(result['visits'], [])

    def test_submitted_encounter_displays_checked_out_without_reception_flags(self):
        visit = self.visit('submitted', 1, 'Patient Encounter')
        row = api._visit_rows([visit])[0]
        self.assertEqual(row['appointment_status'], 'Checked In')
        self.assertEqual(row['checkout_status'], 'Checked out')
        self.assertFalse(row['can_complete_appointment'])
        with patch.object(cal, '_workflow', return_value={'workflow_status': 'Checked In'}):
            self.assertEqual(api._visit_data(visit)['checkout_status'], 'Checked out')

    def test_explicit_encounter_takes_precedence_over_appointment_source(self):
        visit = self.visit('appointment', 1, 'Mobile App Appointment')
        visit.encounter = 'current-draft'
        self.encounters['current-draft'] = frappe._dict(name='current-draft', docstatus=0)
        self.assertEqual([v['name'] for v in inspect.unwrap(api.checkout_list)('clinic')['visits']], [visit.name])

    def test_existing_completion_flags_still_remove_visits(self):
        self.visit('reception-completed', 0).checkout_completed_at = '2026-10-27 18:00:00'
        visit = self.visit('appointment-completed', 0, 'Patient Encounter')
        self.workflows[cal._key(visit.source_doctype, visit.source_name)].workflow_status = 'Completed'
        self.assertEqual(inspect.unwrap(api.checkout_list)('clinic')['visits'], [])

    def test_cancelled_encounter_is_not_treated_as_submitted(self):
        visit = self.visit('cancelled', 2)
        self.assertNotEqual(api._visit_rows([visit])[0]['checkout_status'], 'Checked out')

    def test_encounter_lookups_are_batched(self):
        for number in range(30):
            self.visit(str(number), 1, 'Mobile App Appointment')
        self.assertEqual(inspect.unwrap(api.checkout_list)('clinic')['visits'], [])
        reads = [call.args[0] for call in self.get_all.call_args_list]
        self.assertEqual(reads.count('Patient Encounter'), 1)
        self.assertEqual(reads.count('Mobile App Appointment'), 1)


    def test_completed_list_includes_all_completion_sources(self):
        for source in (None, 'Patient Encounter', 'Mobile App Appointment'):
            self.visit('submitted-' + str(source), 1, source)
        self.visit('reception-completed', 0).checkout_completed_at = '2026-11-03 18:00:00'
        visit = self.visit('appointment-completed', 0, 'Patient Encounter')
        self.workflows[cal._key(visit.source_doctype, visit.source_name)].workflow_status = 'Completed'
        self.visit('waiting', 0)
        result = inspect.unwrap(api.checkout_list)('clinic')
        self.assertEqual([v['name'] for v in result['visits']], ['waiting'])
        self.assertEqual(len(result['checked_out_visits']), 5)
        self.assertTrue(all(v['checkout_status'] == 'Checked out' for v in result['checked_out_visits']))

    def test_both_lists_respect_branch_date_and_completed_route(self):
        self.visit('selected-waiting', 0, date='2026-10-27')
        self.visit('selected-done', 1, date='2026-10-27')
        self.visit('other-branch', 1, date='2026-10-27').clinic = 'other'
        self.visit('in-progress', 0, date='2026-10-27').status = 'Active'
        self.visit('today', 1)
        result = inspect.unwrap(api.checkout_list)('clinic', date='2026-10-27')
        self.assertEqual([v['name'] for v in result['visits']], ['selected-waiting'])
        self.assertEqual([v['name'] for v in result['checked_out_visits']], ['selected-done'])


class TestCheckout(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(frappe, "flags", frappe._dict(), create=True))
        self.checkout_allowed = self.stack.enter_context(patch.object(api, "_checkout_submission_allowed", return_value=True))
        self.stack.enter_context(patch.object(frappe, "throw", side_effect=frappe.ValidationError))
        self.stack.enter_context(patch.object(api, "_checkout_access"))
        self.stack.enter_context(patch.object(api, "_version"))
        self.stack.enter_context(patch.object(api, "now_datetime", return_value="2026-10-27 18:00:00"))
        self.stack.enter_context(patch.object(frappe, "session", frappe._dict(user="reception"), create=True))
        self.visit=frappe._dict(name="visit", status="Completed", stages=[frappe._dict(state="Completed")], source_doctype=None)
        self.stack.enter_context(patch.object(api,"_get",return_value=self.visit))
        self.doc=Mock(docstatus=0, modified="version-1")
        self.doc.meta.fields = []
        self.doc.meta.get_table_fields.return_value = []
        self.stack.enter_context(patch.object(api,"_checkout_encounter",return_value=self.doc))
        self.stack.enter_context(patch.object(api,"_checkout_documents",return_value=[{"id":"prescription"}]))
        self.save=self.stack.enter_context(patch.object(api,"_save"))

    def run_checkout(self, **overrides):
        args=dict(clinic="clinic",request_id="request",visit="visit",expected_version=1,
                  encounter_modified="version-1",checked=["prescription"],complete=1)
        args.update(overrides)
        return inspect.unwrap(api.save_checkout)(**args)

    def test_requires_every_stage_completed(self):
        self.visit.stages.append(frappe._dict(state="Waiting"))
        with self.assertRaises(frappe.ValidationError):self.run_checkout()
        self.doc.submit.assert_not_called();self.save.assert_not_called()

    def test_rejects_stale_doctor_update(self):
        with self.assertRaises(frappe.ValidationError):self.run_checkout(encounter_modified="old")
        self.doc.submit.assert_not_called()

    def test_rejects_unknown_print_sections(self):
        for checked in (["unknown"],[{}]):
            with self.subTest(checked=checked),self.assertRaises(frappe.ValidationError):self.run_checkout(checked=checked)
        self.doc.submit.assert_not_called()

    def test_completion_does_not_require_print_or_handover_confirmation(self):
        self.assertTrue(self.run_checkout(checked=[])["completed"])
        self.doc.submit.assert_called_once()

    def test_checklist_save_does_not_submit(self):
        result=self.run_checkout(complete=0)
        self.assertFalse(result["completed"])
        self.assertEqual(self.visit.checkout_checklist,["prescription"])
        self.doc.submit.assert_not_called();self.save.assert_called_once()

    def test_completes_walkin_and_submits_encounter(self):
        self.assertTrue(self.run_checkout()["completed"])
        self.doc.check_permission.assert_called_once_with("submit")
        self.doc.submit.assert_called_once()
        self.assertEqual(self.visit.checkout_completed_by,"reception")

    def test_submit_failure_never_marks_checkout_complete(self):
        self.doc.submit.side_effect=frappe.ValidationError
        with self.assertRaises(frappe.ValidationError):self.run_checkout()
        self.assertFalse(self.visit.get("checkout_completed_at"));self.save.assert_not_called()

    def test_already_submitted_encounter_is_not_submitted_again(self):
        self.doc.docstatus=1
        self.assertTrue(self.run_checkout()["completed"])
        self.doc.submit.assert_not_called()

    def test_permission_failure_prevents_submission(self):
        self.doc.check_permission.side_effect=frappe.PermissionError
        with self.assertRaises(frappe.PermissionError):self.run_checkout()
        self.doc.submit.assert_not_called();self.save.assert_not_called()

    def test_completed_checkout_cannot_run_again(self):
        self.visit.checkout_completed_at="done"
        with self.assertRaises(frappe.ValidationError):self.run_checkout()
        self.doc.submit.assert_not_called()

    def test_route_completion_does_not_require_payment_or_manual_save(self):
        self.doc.enc_multi_payments = []
        self.doc.sr_pe_order_items = []
        self.doc.sr_delivery_type = None
        self.assertTrue(self.run_checkout(checked=[])["completed"])
        self.doc.submit.assert_called_once()

    def test_checkout_submission_policy_is_enforced(self):
        self.checkout_allowed.return_value = False
        with self.assertRaises(frappe.ValidationError):
            self.run_checkout()
        self.doc.submit.assert_not_called()
        self.save.assert_not_called()

    def test_print_does_not_require_payment_or_manual_save(self):
        with patch.object(api, "_access"), patch.object(frappe, "get_print", return_value="<p>Summary</p>") as render:
            result = inspect.unwrap(api.checkout_print)(clinic="clinic", visit="visit",
                sections=["prescription"], encounter_modified="version-1")
        self.assertIn("Summary", result["html"])
        render.assert_called_once()

    def test_incomplete_route_still_blocks_print_and_details(self):
        self.visit.stages.append(frappe._dict(state="Waiting"))
        with patch.object(api, "_access"), patch.object(frappe, "get_print") as render:
            with self.assertRaises(frappe.ValidationError):
                inspect.unwrap(api.checkout_print)(clinic="clinic", visit="visit",
                    sections=["prescription"], encounter_modified="version-1")
            with self.assertRaises(frappe.ValidationError):
                inspect.unwrap(api.checkout_details)(clinic="clinic", visit="visit")
        render.assert_not_called()

    def test_completed_route_unlocks_legacy_clients(self):
        with patch.object(api, "_access"), patch.object(api, "_visit_data", return_value={}):
            result = inspect.unwrap(api.checkout_details)(clinic="clinic", visit="visit")
        self.assertTrue(result["draft_invoice_ready"])
        self.assertTrue(result["manual_save_ready"])

    def test_checkout_without_any_clinical_documents_is_allowed(self):
        with patch.object(api, "_checkout_documents", return_value=[]):
            self.assertTrue(self.run_checkout(checked=[])["completed"])
        self.doc.submit.assert_called_once()

    def test_submission_still_completes_stored_checked_in_workflow(self):
        self.visit.source_doctype = "Patient Encounter"
        self.visit.source_name = "ENC-1"
        source = frappe._dict(doctype="Patient Encounter", name="ENC-1", docstatus=1)
        state = frappe._dict(name="workflow", workflow_status="Checked In")
        workflow = Mock()
        with patch.object(cal, "_source", return_value=source), patch.object(cal, "_workflow", return_value=state), patch.object(
                frappe, "get_doc", return_value=workflow), patch.object(cal, "_sync_encounter_status"):
            self.assertTrue(self.run_checkout()["completed"])
        self.assertEqual(workflow.workflow_status, "Completed")
        workflow.save.assert_called_once_with(ignore_permissions=True)


class TestCheckoutSummary(unittest.TestCase):
    def test_empty_clinical_record_offers_permission_filtered_summary(self):
        fields = [{"fieldname":"patient", "label":"Patient", "type":"Link", "value":"PAT-1"},
                  {"fieldname":"practitioner", "label":"Doctor", "type":"Link", "value":None}]
        with patch.object(api, "_viewer_record", side_effect=[{"fields":[]}, {"fields":fields}]) as viewer:
            result = api._checkout_documents(frappe._dict())
        self.assertEqual(result, [{"id":"summary", "label":"Encounter Summary", "fields":[fields[0]]}])
        self.assertIn("patient", viewer.call_args.args[1])
        self.assertNotIn("enc_multi_payments", viewer.call_args.args[1])

    def test_recorded_clinical_sections_keep_existing_print_options(self):
        notes = {"fieldname":"notes", "label":"Notes", "type":"Text", "value":"Recorded note"}
        with patch.object(api, "_viewer_record", return_value={"fields":[notes]}) as viewer:
            result = api._checkout_documents(frappe._dict())
        self.assertEqual([item["id"] for item in result], ["notes"])
        viewer.assert_called_once()
