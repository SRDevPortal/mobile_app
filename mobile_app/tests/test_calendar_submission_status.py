import unittest
from unittest.mock import patch
from mobile_app.api import appointment_calendar as api
import frappe


class TestCalendarSubmissionStatus(unittest.TestCase):
    def test_submitted_encounter_overrides_stale_workflow(self):
        doc = frappe._dict(doctype="Patient Encounter", docstatus=1)
        for status in (None, "Pending", "Approved", "Checked In", "Completed"):
            with self.subTest(status=status):
                self.assertEqual(api._status(doc, {"workflow_status":status}), "Completed")

    def test_draft_encounter_retains_appointment_workflow(self):
        doc = frappe._dict(doctype="Patient Encounter", docstatus=0, status="Closed", sr_encounter_status="Completed")
        self.assertEqual(api._status(doc, {}), "Pending")
        for status in ("Pending", "Approved", "Checked In", "Cancelled"):
            self.assertEqual(api._status(doc, {"workflow_status":status}), status)

    def test_other_sources_and_raw_workflow_are_unchanged(self):
        doc = frappe._dict(doctype="Mobile App Appointment", docstatus=1)
        self.assertEqual(api._status(doc, {}), "Pending")
        self.assertEqual(api._status(None, {"workflow_status":"Checked In"}), "Checked In")

    def test_submitted_encounter_has_no_approval_or_checkin_actions(self):
        doc = frappe._dict(doctype="Patient Encounter", docstatus=1, sr_encounter_place="OPD", pe_appointment_date="2026-01-01")
        with patch.object(api, "_is_future_appointment", return_value=False):
            self.assertEqual(api._actions(doc, {}, ("Administrator", {"System Manager", "Appointment Receptionist"}, True)), [])
