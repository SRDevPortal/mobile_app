"""Three-role policy, including additive combinations and direct API boundaries."""
import itertools
import unittest
from unittest.mock import patch
import frappe
from mobile_app import clinical_access, online_permissions
from mobile_app.api import appointment_calendar as calendar, opd_queue as opd
from mobile_app.tests import test_online_appointment_access as online_fixtures
from mobile_app.tests import test_opd_queue as opd_fixtures


class TestClinicalRolePolicy(unittest.TestCase):
    setUp = online_fixtures.TestOnlineAppointmentAccess.setUp
    tearDown = online_fixtures.TestOnlineAppointmentAccess.tearDown
    listed = online_fixtures.TestOnlineAppointmentAccess.listed

    def test_all_role_combinations_for_settings(self):
        roles = sorted(clinical_access.ROLES)
        for count in range(4):
            for chosen in itertools.combinations(roles, count):
                self.roles[self.doctor] = list(chosen)
                frappe.set_user(self.doctor)
                self.assertEqual(clinical_access.can_settings(), count == 3)
                self.assertEqual(clinical_access.settings_has_permission(None), count == 3)
                if count:
                    self.assertTrue(frappe.has_permission('Patient Encounter', 'read'))
                if count != 3:
                    with self.assertRaises(frappe.PermissionError): clinical_access.require_settings()
                else:
                    clinical_access.require_settings()
        self.roles[self.doctor] = ['System Manager']
        self.assertFalse(clinical_access.can_settings())
        self.assertTrue(clinical_access.can_settings('Administrator'))

    def test_doctor_role_reads_only_own_enabled_online_appointments(self):
        self.roles[self.doctor] = ['Appointment Manager']
        frappe.set_user(self.doctor)
        access = calendar.get_online_access()
        self.assertTrue(access['doctor_only'])
        self.assertTrue(access['shared_tools'])
        self.assertFalse(access['can_settings'])
        result = self.listed()
        online = [r['name'] for r in result['appointments'] if r['online']]
        self.assertEqual(online, [self.name])
        self.assertEqual(online_permissions.doctor_profile_scope(), 'own')
        with self.assertRaises(frappe.PermissionError): calendar.get_appointment('Mobile App Appointment', self.foreign)
        frappe.db.set_value('Healthcare Practitioner', self.practitioner, 'custom_accept_online_appointments', 0)
        frappe.clear_document_cache('Healthcare Practitioner', self.practitioner)
        self.assertFalse(calendar.get_online_access()['can_online'])
        self.assertFalse([r for r in self.listed()['appointments'] if r['online']])
        with self.assertRaises(frappe.PermissionError): calendar.get_appointment('Mobile App Appointment', self.name)

    def test_agent_and_receptionist_see_all_statuses_and_doctors(self):
        for role in ('Appointment Agent', 'Appointment Receptionist'):
            for extra in ([], ['Appointment Manager'], ['Online Appointment Doctor']):
                self.roles[self.doctor] = [role] + extra
                frappe.set_user(self.doctor)
                self.assertTrue(calendar.get_online_access()['can_online'])
                self.assertFalse(calendar.get_online_access()['doctor_only'])
                result = self.listed()
                self.assertTrue({self.name, self.foreign, self.offline}.issubset({r['name'] for r in result['appointments']}))
                self.assertEqual(online_permissions.doctor_profile_scope(), 'all')
                self.assertEqual(online_permissions.encounter_query(), '')
                self.assertEqual(online_permissions.appointment_query(), '')

    def test_direct_document_scope_for_doctor(self):
        self.roles[self.doctor] = ['Appointment Manager']
        frappe.set_user(self.doctor)
        foreign = frappe.get_doc('Mobile App Appointment', self.foreign)
        self.assertFalse(online_permissions.has_permission(foreign))
        query = online_permissions.appointment_query()
        names = frappe.db.sql('SELECT name FROM `tabMobile App Appointment` WHERE ' + query, pluck=True)
        self.assertIn(self.name, names)
        self.assertNotIn(self.foreign, names)

    def test_doctor_cannot_use_settings_endpoints(self):
        from mobile_app import consultation_settings, disease_settings
        self.roles[self.doctor] = ['Appointment Manager']
        frappe.set_user(self.doctor)
        with self.assertRaises(frappe.PermissionError): consultation_settings.get_settings()
        self.assertFalse(disease_settings._manager())
        self.assertFalse(online_permissions.practitioner_has_permission(
            frappe._dict(name='foreign', user_id=self.agent, is_new=lambda: False)))


class TestClinicalOPDRoles(unittest.TestCase):
    setUp = opd_fixtures.TestOPDQueue.setUp
    tearDown = opd_fixtures.TestOPDQueue.tearDown
    user = opd_fixtures.TestOPDQueue.user
    req = opd_fixtures.TestOPDQueue.req
    opd_doctor_user = opd_fixtures.TestOPDQueue.opd_doctor_user
    act = opd_fixtures.TestOPDQueue.act

    def test_doctor_has_all_rooms_but_no_reception_or_setup(self):
        user = self.opd_doctor_user()
        self.roles[user] = ['Appointment Manager']
        frappe.set_user(user)
        boot = opd.bootstrap()
        self.assertTrue(boot['can_opd'])
        self.assertTrue(boot['doctor_only'])
        self.assertFalse(boot['manager'])
        self.assertFalse(boot['reception'])
        data = opd.snapshot(self.clinic)
        self.assertEqual({r['name'] for r in data['rooms']}, set(self.rooms.values()))
        self.assertTrue(all(r['can_operate'] for r in data['rooms']))
        self.assertEqual(len(opd._doctor_routes(self.clinic)), 2)
        # A room outside this doctor's former mapped route can be operated.
        session = opd.start_session(self.clinic, self.req(), self.rooms['3'])['session']
        self.act(session, 'end')
        session = opd.start_session(self.clinic, self.req(), self.rooms['5'], self.doctors[1])['session']
        self.act(session, 'end')
        with self.assertRaises(frappe.PermissionError): opd.get_setup(self.clinic)
        with self.assertRaises(frappe.PermissionError): opd._checkout_access()
        opd.display_snapshot(self.clinic)
        frappe.db.set_value('Healthcare Practitioner', self.doctors[0], 'custom_accept_opd_appointments', 0)
        self.assertFalse(opd.bootstrap()['can_opd'])
        with self.assertRaises(frappe.PermissionError): opd.snapshot(self.clinic)
        # Display remains a shared tool, independent of doctor availability.
        opd.display_snapshot(self.clinic)

    def test_receptionist_has_full_opd_and_agent_has_display(self):
        user = self.opd_doctor_user()
        self.roles[user] = ['Appointment Receptionist']
        frappe.set_user(user)
        boot = opd.bootstrap()
        self.assertTrue(boot['can_opd'])
        self.assertTrue(boot['manager'])
        self.assertTrue(boot['reception'])
        self.assertFalse(boot['doctor_only'])
        opd.get_setup(self.clinic)
        opd._checkout_access()
        opd.display_snapshot(self.clinic)
        self.roles[user] = ['Appointment Agent']
        self.assertFalse(opd.bootstrap()['can_opd'])
        opd.display_snapshot(self.clinic)
