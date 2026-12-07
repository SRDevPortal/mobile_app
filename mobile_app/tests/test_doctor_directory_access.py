"""Profile scope for doctor and manager sessions; fixtures are rolled back."""
import unittest

import frappe

from mobile_app.api import doctor_directory as api
from mobile_app import online_permissions
from mobile_app.tests import test_online_appointment_access as fixtures


class TestDoctorDirectoryAccess(unittest.TestCase):
    tearDown = fixtures.TestOnlineAppointmentAccess.tearDown

    def setUp(self):
        fixtures.TestOnlineAppointmentAccess.setUp(self)
        self.foreign_doctor = "directory-other-" + self.suffix
        frappe.get_doc({"doctype": "Healthcare Practitioner", "name": self.foreign_doctor,
            "first_name": "Other Doctor", "practitioner_name": "Other Doctor", "status": "Active",
            "user_id": self.agent}).db_insert()

    def test_doctor_list_details_and_mutations_are_scoped(self):
        frappe.set_user(self.doctor)
        listed = api.list_doctors()
        self.assertEqual([d["id"] for d in listed["doctors"]], [self.practitioner])
        self.assertTrue(listed["own_profile_only"])
        self.assertEqual(listed["user"], self.doctor)
        details = api.get_doctor(self.practitioner, "2099-01-10")
        self.assertEqual(details["doctor"]["id"], self.practitioner)
        self.assertTrue(details["doctor"]["can_edit"])
        self.assertTrue(details["doctor"]["can_open_profile"])
        self.assertTrue(details["can_create_schedule"])
        self.assertTrue(details["can_manage_leave"])
        with self.assertRaises(frappe.PermissionError):
            api.get_doctor(self.foreign_doctor, "2099-01-10")
        with self.assertRaises(frappe.PermissionError):
            api.set_about_doctor(self.foreign_doctor, "irrelevant", "Cannot edit another doctor")
        result = api.set_about_doctor(self.practitioner, details["doctor"]["modified"], "Own profile update")
        self.assertEqual(result["about_doctor"], "Own profile update")

    def test_manager_reads_all_profiles_without_receiving_write_grants(self):
        frappe.set_user(self.other)
        result = api.list_doctors()
        self.assertTrue({self.practitioner, self.foreign_doctor} <= {d["id"] for d in result["doctors"]})
        self.assertFalse(result["own_profile_only"])
        for doctor in (self.practitioner, self.foreign_doctor):
            self.assertEqual(api.get_doctor(doctor, "2099-01-10")["doctor"]["id"], doctor)
        self.assertFalse(api.get_doctor(self.practitioner, "2099-01-10")["doctor"]["can_edit"])

    def test_legacy_and_mixed_doctor_roles_cannot_expand_profile_scope(self):
        for roles in (["Physician"], ["Mobile App Doctor"], ["Healthcare Practitioner"],
                      ["Online Appointment Doctor", "Appointment Agent"]):
            self.roles[self.doctor] = roles
            frappe.set_user(self.doctor)
            self.assertEqual([d["id"] for d in api.list_doctors()["doctors"]], [self.practitioner])
            with self.assertRaises(frappe.PermissionError):
                api.get_doctor(self.foreign_doctor, "2099-01-10")

    def test_no_mapping_returns_empty_directory(self):
        frappe.db.set_value("Healthcare Practitioner", self.practitioner, "user_id", None)
        frappe.set_user(self.doctor)
        self.assertEqual(api.list_doctors()["doctors"], [])
        with self.assertRaises(frappe.PermissionError):
            api.get_doctor(self.practitioner, "2099-01-10")

    def test_raw_profile_hooks_restrict_foreign_records(self):
        frappe.set_user(self.doctor)
        condition = online_permissions.practitioner_query()
        rows = frappe.db.sql(f"SELECT name FROM `tabHealthcare Practitioner` WHERE {condition}")
        self.assertEqual([r[0] for r in rows], [self.practitioner])
        foreign = frappe.get_doc("Healthcare Practitioner", self.foreign_doctor)
        self.assertFalse(online_permissions.practitioner_has_permission(foreign))
        frappe.set_user(self.other)
        self.assertEqual(online_permissions.practitioner_query(), "")
        self.assertIsNone(online_permissions.practitioner_has_permission(foreign))

    def test_guest_and_unrelated_user_do_not_gain_access(self):
        for user, roles in (("Guest", []), (self.agent, ["Employee"])):
            self.roles[user] = roles
            frappe.set_user(user)
            with self.assertRaises(frappe.PermissionError):
                api.list_doctors()
            with self.assertRaises(frappe.PermissionError):
                api.get_doctor(self.practitioner, "2099-01-10")

    def test_profile_capabilities_do_not_emit_permission_popups(self):
        for user in (self.doctor, self.other):
            frappe.set_user(user)
            frappe.local.message_log = []
            result = api.list_doctors()
            self.assertTrue(result["doctors"])
            self.assertEqual(frappe.local.message_log, [])
            details = api.get_doctor(self.practitioner, "2099-01-10")
            self.assertEqual(details["doctor"]["can_edit"], user == self.doctor)
            self.assertEqual(frappe.local.message_log, [])

    def test_doctor_can_update_prices_ratings_and_appointment_settings(self):
        frappe.set_user(self.doctor)
        details = api.get_doctor(self.practitioner, "2099-01-10")["doctor"]
        result = api.set_profile_metrics(self.practitioner, details["modified"], 100, 200, 8, 4.5)
        self.assertEqual(result["doctor_rating"], 4.5)
        self.assertEqual(result["experience_years"], 8)
        result = api.set_appointment_modes(self.practitioner, result["modified"], 1, 1, 150, 250)
        self.assertTrue(result["accepts_online_appointments"])
        self.assertEqual(frappe.db.get_value("Healthcare Practitioner", self.practitioner, "custom_online_consulting_charge"), 250)

    def test_doctor_can_create_weekly_schedule_and_leave(self):
        frappe.set_user(self.doctor)
        details = api.get_doctor(self.practitioner, "2099-01-10")
        result = api.save_weekly(self.practitioner, details["doctor"]["modified"],
            [{"day": "Monday", "from_time": "10:00", "to_time": "10:30", "maximum_appointments": 1}])
        details = api.get_doctor(self.practitioner, "2099-01-10")
        self.assertEqual(details["schedules"][0]["id"], result["schedule_id"])
        self.assertTrue(details["schedules"][0]["can_edit"])
        result = api.save_leave_range(self.practitioner, details["doctor"]["modified"], "2099-01-10", "2099-01-11", {})
        self.assertEqual(result["changed_days"], 2)
        versions = api.get_leave_range(self.practitioner, "2099-01-10", "2099-01-11")
        result = api.save_leave_range(self.practitioner, versions["doctor_modified"], "2099-01-10", "2099-01-11", versions["versions"], remove=1)
        self.assertEqual(result["changed_days"], 2)

    def test_profile_identity_cannot_be_changed_to_bypass_ownership(self):
        frappe.set_user(self.doctor)
        foreign = frappe.get_doc("Healthcare Practitioner", self.foreign_doctor)
        foreign.user_id = self.doctor
        self.assertFalse(frappe.has_permission(doc=foreign, ptype="write"))
        own = frappe.get_doc("Healthcare Practitioner", self.practitioner)
        own.user_id = self.agent
        self.assertFalse(frappe.has_permission(doc=own, ptype="write"))

    def test_shared_schedule_edits_copy_instead_of_changing_another_doctor(self):
        frappe.set_user("Administrator")
        schedule = frappe.get_doc({"doctype": "Practitioner Schedule", "schedule_name": "shared-" + self.suffix,
            "time_slots": [{"day": "Monday", "from_time": "10:00", "to_time": "10:30", "maximum_appointments": 1}]}).insert()
        for doctor in (self.practitioner, self.foreign_doctor):
            frappe.get_doc({"doctype": "Practitioner Service Unit Schedule", "parent": doctor,
                "parenttype": "Healthcare Practitioner", "parentfield": "practitioner_schedules", "schedule": schedule.name}).db_insert()
        frappe.set_user(self.doctor)
        self.assertFalse(frappe.has_permission(doc=schedule, ptype="write"))
        details = api.get_doctor(self.practitioner, "2099-01-10")
        self.assertTrue(details["schedules"][0]["can_edit"])
        result = api.save_weekly(self.practitioner, details["doctor"]["modified"],
            [{"day": "Tuesday", "from_time": "11:00", "to_time": "11:30", "maximum_appointments": 1}],
            schedule_id=schedule.name, schedule_modified=str(schedule.modified))
        self.assertNotEqual(result["schedule_id"], schedule.name)
        schedule.reload()
        self.assertEqual(schedule.time_slots[0].day, "Monday")
        self.assertEqual(frappe.db.get_value("Practitioner Service Unit Schedule", {"parent":self.foreign_doctor}, "schedule"), schedule.name)

    def test_foreign_leave_and_schedule_are_blocked_in_standard_api(self):
        frappe.set_user("Administrator")
        schedule = frappe.get_doc({"doctype": "Practitioner Schedule", "schedule_name": "foreign-" + self.suffix}).insert()
        frappe.get_doc({"doctype": "Practitioner Service Unit Schedule", "parent": self.foreign_doctor,
            "parenttype": "Healthcare Practitioner", "parentfield": "practitioner_schedules", "schedule": schedule.name}).db_insert()
        leave = frappe.get_doc({"doctype": "Doctor Availability Exception", "practitioner": self.foreign_doctor,
            "date": "2099-01-10", "unavailable": 1}).insert()
        frappe.set_user(self.doctor)
        for doc in (schedule, leave):
            for ptype in ("read", "write", "delete"):
                self.assertFalse(frappe.has_permission(doc=doc, ptype=ptype))
        leave.practitioner = self.practitioner
        self.assertFalse(frappe.has_permission(doc=leave, ptype="write"))
        self.assertNotIn(schedule.name, frappe.get_list("Practitioner Schedule", pluck="name"))
        self.assertNotIn(leave.name, frappe.get_list("Doctor Availability Exception", pluck="name"))
