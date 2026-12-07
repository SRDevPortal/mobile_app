"""Online role isolation against real database records, rolled back after each test."""
import unittest
from unittest.mock import patch
from io import BytesIO

import frappe

from mobile_app import online_permissions
from mobile_app.api import appointment_calendar as api
from mobile_app.tests import test_appointment_calendar as fixtures


class TestOnlineAppointmentAccess(unittest.TestCase):
    tearDown = fixtures.TestAppointmentCalendar.tearDown

    def setUp(self):
        fixtures.TestAppointmentCalendar.setUp(self)
        self.roles[self.doctor] = [api.ONLINE_DOCTOR_ROLE]
        self.roles[self.other] = [api.ONLINE_MANAGER_ROLE]
        self.practitioner = "online-access-" + self.suffix
        frappe.get_doc({"doctype": "Healthcare Practitioner", "name": self.practitioner,
            "first_name": "Access Test", "practitioner_name": "Access Test", "status": "Active",
            "user_id": self.doctor, "custom_accept_online_appointments": 1}).db_insert()
        frappe.db.set_value("Mobile App Appointment", self.name, "practitioner_id", self.practitioner)
        self.foreign = self.name + "-other"
        self.offline = self.name + "-offline"
        for name, online in ((self.foreign, 1), (self.offline, 0)):
            frappe.get_doc({"doctype": "Mobile App Appointment", "name": name,
                "appointment_external_id": name, "patient_name": "Access Test",
                "appointment_date": "2099-01-10", "appointment_time": "10:00:00",
                "doctor_user": self.agent, "status": "Booked", "is_online": online}).db_insert()

    def listed(self):
        return api.get_calendar("2099-01-10", "2099-01-11")

    def test_online_disabled_doctor_cannot_list_read_or_update_online_appointments(self):
        frappe.db.set_value('Healthcare Practitioner',self.practitioner,'custom_accept_online_appointments',0)
        frappe.set_user(self.doctor)
        self.assertFalse(api.get_online_access()['can_online'])
        result=self.listed()
        self.assertFalse(result['can_online'])
        self.assertEqual(result['appointments'],[])
        self.assertFalse(result['doctors'][0]['accepts_online_appointments'])
        for roles in ([api.ONLINE_DOCTOR_ROLE], [api.ONLINE_DOCTOR_ROLE,'Appointment Agent','Appointment Receptionist']):
            self.roles[self.doctor]=roles
            with self.assertRaises(frappe.PermissionError):api.get_appointment('Mobile App Appointment',self.name)
            with self.assertRaises(frappe.PermissionError):api.update_appointment('Mobile App Appointment',self.name,'approve','Pending')
            self.assertFalse(online_permissions.has_permission(frappe.get_doc('Mobile App Appointment',self.name)))
            condition=online_permissions.appointment_query()
            self.assertFalse(frappe.db.sql(f'SELECT name FROM `tabMobile App Appointment` WHERE name=%s AND ({condition})',self.name))

    def test_manager_keeps_inactive_doctor_and_existing_bookings_visible(self):
        frappe.db.set_value('Healthcare Practitioner',self.practitioner,'custom_accept_online_appointments',0)
        frappe.set_user(self.other)
        result=self.listed()
        self.assertTrue(result['can_online'])
        self.assertIn(self.name,{row['name'] for row in result['appointments']})
        self.assertFalse(next(row for row in result['doctors'] if row['id']==self.practitioner)['accepts_online_appointments'])

    def test_online_availability_changes_take_effect_and_keep_profile_access(self):
        from mobile_app.api import doctor_directory, opd_queue
        frappe.set_user(self.doctor)
        self.assertTrue(api.get_online_access()['can_online'])
        for enabled in (0,1):
            frappe.db.set_value('Healthcare Practitioner',self.practitioner,'custom_accept_online_appointments',enabled)
            self.assertEqual(api.get_online_access()['can_online'],bool(enabled))
            self.assertEqual(opd_queue.bootstrap()['can_online'],bool(enabled))
            self.assertEqual(api._can_read(frappe.get_doc('Mobile App Appointment',self.name),{},api._context()),bool(enabled))
            self.assertEqual([d['id'] for d in doctor_directory.list_doctors()['doctors']],[self.practitioner])

    def test_disabled_practitioner_and_unmapped_doctor_have_no_online_navigation(self):
        frappe.set_user(self.doctor)
        frappe.db.set_value('Healthcare Practitioner',self.practitioner,'status','Disabled')
        self.assertFalse(api.get_online_access()['can_online'])
        with self.assertRaises(frappe.PermissionError):api.get_appointment('Mobile App Appointment',self.name)
        frappe.db.set_value('Healthcare Practitioner',self.practitioner,{'status':'Active','user_id':None})
        self.assertFalse(api.get_online_access()['can_online'])
        frappe.set_user('Guest')
        with self.assertRaises(frappe.PermissionError):api.get_online_access()

    def test_doctor_sees_only_own_bookings_and_profile(self):
        frappe.set_user(self.doctor)
        result = self.listed()
        self.assertEqual({r["name"] for r in result["appointments"]}, {self.name})
        self.assertEqual({r["id"] for r in result["doctors"]}, {self.practitioner})
        self.assertTrue(result["online_only"])
        self.assertFalse(result["can_assign"])
        self.assertEqual(api.get_appointment("Mobile App Appointment", self.name)["actions"], [])
        for name in (self.foreign, self.offline):
            with self.assertRaises(frappe.PermissionError):
                api.get_appointment("Mobile App Appointment", name)
            with self.assertRaises(frappe.PermissionError):
                api.update_appointment("Mobile App Appointment", name, "reschedule", "Pending",
                    reschedule_date="2099-01-11", expected_date="2099-01-10")

    def test_manager_sees_all_online_but_no_offline(self):
        frappe.set_user(self.other)
        result = self.listed()
        names = {r["name"] for r in result["appointments"]}
        self.assertTrue({self.name, self.foreign} <= names)
        self.assertNotIn(self.offline, names)
        self.assertTrue(result["online_only"])
        self.assertIn("reschedule", api.get_appointment("Mobile App Appointment", self.foreign)["actions"])
        with self.assertRaises(frappe.PermissionError):
            api.get_appointment("Mobile App Appointment", self.offline)

    @patch('mobile_app.online_meet.configure_meeting_access')
    def test_manager_can_approve_and_complete_any_doctor(self, access):
        frappe.db.set_value("Mobile App Appointment", self.foreign, "appointment_date", frappe.utils.today())
        frappe.db.set_value("Mobile App Appointment", self.foreign, "google_meet_link", "https://meet.google.com/abc-defg-hij")
        frappe.set_user(self.other)
        for action, before, after in (("approve", "Pending", "Approved"),
                ("complete", "Approved", "Completed")):
            result = api.update_appointment("Mobile App Appointment", self.foreign, action, before)
            self.assertEqual(result["status"], after)

    def test_agent_or_reception_role_cannot_expand_doctor_online_access(self):
        for extra in ("Agent", "Appointment Agent", "Appointment Receptionist"):
            self.roles[self.doctor] = [api.ONLINE_DOCTOR_ROLE, extra]
            frappe.set_user(self.doctor)
            self.assertNotIn(self.foreign, {r["name"] for r in self.listed()["appointments"]})
            with self.assertRaises(frappe.PermissionError):
                api.get_appointment("Mobile App Appointment", self.foreign)

    def test_linked_practitioner_overrides_stale_doctor_user(self):
        frappe.db.set_value("Mobile App Appointment", self.name, "doctor_user", self.agent)
        frappe.set_user(self.doctor)
        self.assertEqual(api.get_appointment("Mobile App Appointment", self.name)["name"], self.name)
        self.roles[self.agent] = [api.ONLINE_DOCTOR_ROLE]
        frappe.set_user(self.agent)
        with self.assertRaises(frappe.PermissionError):
            api.get_appointment("Mobile App Appointment", self.name)

    def test_missing_mapping_fails_closed(self):
        frappe.db.set_value("Healthcare Practitioner", self.practitioner, "user_id", None)
        frappe.set_user(self.doctor)
        self.assertNotIn(self.name, {r["name"] for r in self.listed()["appointments"]})

    def test_encounter_ownership_uses_practitioner(self):
        doc = frappe._dict(doctype="Patient Encounter", sr_encounter_type="Appointment",
            sr_encounter_place="Online", pe_practitioner=self.practitioner)
        frappe.set_user(self.doctor)
        self.assertTrue(api._can_read(doc, {}, api._context()))
        doc.pe_practitioner = "missing-practitioner"
        self.assertFalse(api._can_read(doc, {}, api._context()))
        self.assertFalse(online_permissions.has_permission(doc))
        frappe.set_user(self.other)
        self.assertTrue(api._can_read(doc, {}, api._context()))

    def test_standard_document_and_query_hooks(self):
        for user, expected in ((self.doctor, {self.name}), (self.other, {self.name, self.foreign})):
            frappe.set_user(user)
            condition = online_permissions.appointment_query()
            rows = frappe.db.sql(f"SELECT name FROM `tabMobile App Appointment` WHERE name IN %s AND ({condition})",
                ((self.name, self.foreign, self.offline),))
            self.assertEqual({row[0] for row in rows}, expected)
            for name in {self.name, self.foreign, self.offline} - expected:
                self.assertFalse(online_permissions.has_permission(frappe.get_doc("Mobile App Appointment", name)))
            # Exercise the encounter SQL even when this site has no test encounters.
            frappe.db.sql(f"SELECT name FROM `tabPatient Encounter` WHERE {online_permissions.encounter_query()} LIMIT 1")

    def test_unrelated_role_cannot_open_calendar(self):
        self.roles[self.agent] = ["Employee"]
        frappe.set_user(self.agent)
        with self.assertRaises(frappe.PermissionError):
            self.listed()

    def test_real_user_roles_and_session_are_enforced(self):
        self.role_patch.stop()
        for user, role in ((self.doctor, api.ONLINE_DOCTOR_ROLE), (self.other, api.ONLINE_MANAGER_ROLE)):
            if not frappe.db.exists("Role", role):
                frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert(ignore_permissions=True)
            frappe.get_doc({"doctype": "Has Role", "parent": user, "parenttype": "User",
                "parentfield": "roles", "role": role}).db_insert()
            frappe.clear_cache(user=user)
        frappe.set_user(self.doctor)
        self.assertEqual({r["name"] for r in self.listed()["appointments"]}, {self.name})
        self.assertFalse(frappe.has_permission("Mobile App Appointment", "read", doc=self.foreign))
        frappe.set_user(self.other)
        self.assertTrue({self.name, self.foreign} <= {r["name"] for r in self.listed()["appointments"]})
        self.assertNotIn(self.offline, {r["name"] for r in self.listed()["appointments"]})

    def test_private_profile_photo_checks_logged_in_doctor(self):
        from PIL import Image
        image = BytesIO()
        Image.new("RGB", (1, 1)).save(image, format="PNG")
        url = "/private/files/" + self.suffix + ".png"
        frappe.db.set_value("Healthcare Practitioner", self.practitioner, "image", url)
        frappe.get_doc({"doctype": "File", "name": "photo-" + self.suffix,
            "file_url": url, "file_name": self.suffix + ".png", "is_private": 1,
            "attached_to_doctype": "Healthcare Practitioner", "attached_to_name": self.practitioner}).db_insert()
        with patch("frappe.core.doctype.file.file.File.get_content", return_value=image.getvalue()):
            for user in (self.doctor, self.other):
                frappe.set_user(user)
                response = api.get_doctor_image(self.practitioner)
                self.assertEqual(response.content_type, "image/png")
                self.assertEqual(response.headers["Cache-Control"], "private, no-store")
            self.roles[self.agent] = [api.ONLINE_DOCTOR_ROLE]
            frappe.set_user(self.agent)
            with self.assertRaises(frappe.PermissionError):
                api.get_doctor_image(self.practitioner)
            frappe.set_user("Guest")
            with self.assertRaises(frappe.PermissionError):
                api.get_doctor_image(self.practitioner)
        frappe.set_user(self.doctor)
        self.assertIn("get_doctor_image?practitioner=", self.listed()["doctors"][0]["image"])
