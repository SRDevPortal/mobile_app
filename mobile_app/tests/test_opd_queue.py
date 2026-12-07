"""Transactional integration tests; run against an initialized local Frappe site."""
import unittest
from unittest.mock import patch
import frappe
from mobile_app.api import opd_queue as api
from mobile_app import opd_store as store

class TestOPDQueue(unittest.TestCase):
    def setUp(self):
        self.original_user = frappe.session.user
        frappe.set_user("Administrator")
        self.suffix = frappe.generate_hash(length=10)
        self.roles = {"Administrator": ["System Manager", "Appointment Receptionist"], "Guest": []}
        self.role_patch = patch.object(frappe, "get_roles", side_effect=lambda user=None: self.roles.get(user or frappe.session.user, []))
        self.role_patch.start()
        self.departments = []
        self.doctors = []
        for i in range(2):
            dep = "OPD Test Department " + str(i) + self.suffix
            frappe.get_doc({"doctype":"Medical Department", "name":dep, "department":dep}).db_insert()
            self.departments.append(dep)
            doctor = "OPD Test Doctor " + str(i) + self.suffix
            frappe.get_doc({"doctype":"Healthcare Practitioner", "name":doctor, "first_name":doctor, "practitioner_name":doctor, "status":"Active", "department":dep}).db_insert()
            self.doctors.append(doctor)
        self.clinic = "OPD-test-" + self.suffix
        frappe.flags.in_opd_mutation=True
        store.lock()
        store.save(store.Record("Clinic", {"name":self.clinic,"clinic_name":self.clinic,"enabled":1}))
        config=store.configuration();config['default_clinic']=self.clinic;store.write_configuration(config)
        frappe.flags.in_opd_mutation=False
        rooms = []
        for number,purpose,doctor in [(1,api.STAGES[0],None),(3,api.STAGES[1],None),(4,api.STAGES[1],None),(5,api.STAGES[2],self.doctors[1]),(6,api.STAGES[2],self.doctors[0])]:
            rooms.append({"client_id":str(number),"room_number":str(number),"purpose":purpose,"enabled":1,"assignments":[{"user":"Administrator","practitioner":doctor}]})
        routes = [{"department":self.departments[0],"vitals_room":"1","history_room":"4","consultation_room":"6"}, {"department":self.departments[1],"vitals_room":"1","history_room":"3","consultation_room":"5"}]
        api.save_setup(self.clinic,self.req(),0,rooms,routes)
        self.setup = api.get_setup(self.clinic)
        self.rooms = {r['room_number']:r['name'] for r in self.setup['rooms']}

    def tearDown(self):
        frappe.db.rollback()
        self.role_patch.stop()
        frappe.set_user(self.original_user)

    def req(self): return frappe.generate_hash(length=20)

    def test_automatic_day_close_preserves_history_and_current_day(self):
        from mobile_app import opd_day_close as closing
        from datetime import timedelta
        today = closing.india_today()
        old = self.visit()
        active_room = self.open_room(1)
        self.act(active_room, 'call_next')
        self.act(active_room, 'start')
        empty_room = self.open_room(4)
        current = self.visit(1)
        new_room = self.open_room(3)
        frappe.flags.in_opd_mutation = True
        try:
            visit = store.get('Visit', old['name'])
            visit.visit_date = str(today - timedelta(days=2))
            api._save(visit)
            for name in (active_room, empty_room):
                room = store.get('Session', name)
                room.started_at = str(frappe.utils.now_datetime() - timedelta(days=2))
                api._save(room)
        finally:
            frappe.flags.in_opd_mutation = False
        result = closing.close_previous_day(self.clinic)
        self.assertEqual(result['closed_visits'], [old['name']])
        self.assertCountEqual(result['closed_rooms'], [active_room, empty_room])
        saved = store.get('Visit', old['name'])
        self.assertEqual(saved.status, 'Withdrawn')
        self.assertEqual(saved.stages[0].state, 'On Hold')
        self.assertFalse(saved.stages[0].get('completed_at'))
        self.assertIn('Asia/Kolkata', saved.close_reason)
        self.assertEqual(store.get('Visit', current['name']).status, 'Active')
        self.assertTrue(store.get('Session', new_room))
        sequence = store.get('Clinic', self.clinic).event_sequence
        self.assertEqual(closing.close_previous_day(self.clinic)['closed_visits'], [])
        self.assertEqual(store.get('Clinic', self.clinic).event_sequence, sequence)

    def test_automatic_day_close_keeps_old_room_serving_new_day_patient(self):
        from mobile_app import opd_day_close as closing
        from datetime import timedelta
        visit = self.visit()
        room = self.open_room(1)
        self.act(room, 'call_next')
        frappe.flags.in_opd_mutation = True
        try:
            session = store.get('Session', room)
            session.started_at = str(frappe.utils.now_datetime() - timedelta(days=1))
            api._save(session)
        finally:
            frappe.flags.in_opd_mutation = False
        self.assertEqual(closing.close_previous_day(self.clinic)['closed_rooms'], [])
        self.assertEqual(store.get('Session', room).current_visit, visit['name'])

    def test_automatic_day_close_rolls_back_on_failure(self):
        from mobile_app import opd_day_close as closing
        from datetime import timedelta
        visit = self.visit()
        frappe.flags.in_opd_mutation = True
        try:
            old = store.get('Visit', visit['name'])
            old.visit_date = str(closing.india_today() - timedelta(days=1))
            api._save(old)
        finally:
            frappe.flags.in_opd_mutation = False
        with patch.object(frappe, 'publish_realtime', side_effect=RuntimeError('Test failure')):
            with self.assertRaises(RuntimeError):
                closing.close_previous_day(self.clinic)
        self.assertEqual(store.get('Visit', visit['name']).status, 'Active')
        self.assertFalse(frappe.flags.in_opd_mutation)

    def test_india_day_boundary_independent_of_server_timezone(self):
        from mobile_app import opd_day_close as closing
        from datetime import datetime, timezone, date
        instant = datetime(2026, 12, 7, 18, 29, 59, tzinfo=timezone.utc)
        class Clock:
            @staticmethod
            def now(tz): return instant.astimezone(tz)
        with patch.object(closing, 'datetime', Clock), patch.object(closing, 'get_system_timezone', return_value='UTC'):
            self.assertEqual(closing.india_today(), date(2026, 12, 7))
            instant = datetime(2026, 12, 7, 18, 30, tzinfo=timezone.utc)
            self.assertEqual(closing.india_today(), date(2026, 12, 8))
            self.assertEqual(closing.india_date('2026-12-07 18:30:00'), date(2026, 12, 8))
    def visit(self,index=0,request=None):
        patient="OPD Test Patient " + self.req()
        frappe.get_doc({"doctype":"Patient","name":patient,"first_name":patient,"patient_name":patient}).db_insert()
        return api.check_in(self.clinic,request or self.req(),self.departments[index],self.doctors[index],patient=patient)
    def act(self,session,action,**kwargs):
        revision=api._value('Session',session,'revision')
        return api.room_action(self.clinic,self.req(),session,revision,action,**kwargs)
    def open_room(self,number,index=None):
        return api.start_session(self.clinic,self.req(),self.rooms[str(number)],self.doctors[index] if index is not None else None)['session']
    def stage(self,visit): return api.get_visit(self.clinic,visit['name'])

    def test_shared_queue_and_complete_journey(self):
        kidney,skin=self.visit(),self.visit(1)
        self.assertEqual((kidney['token'],skin['token']),('001','002'))
        session=self.open_room(1)
        self.assertEqual(self.act(session,'call_next')['visit'],kidney['name'])
        calls=api.display_snapshot(self.clinic)['calls']; self.assertEqual(len(calls),1)
        old=calls[0]['call_id']; self.act(session,'recall')
        self.assertGreater(api.display_snapshot(self.clinic)['calls'][0]['call_id'],old)
        self.act(session,'start'); self.assertEqual(api.display_snapshot(self.clinic)['calls'],[])
        self.act(session,'complete')
        self.assertEqual(self.stage(kidney)['stages'][1]['room'],self.rooms['4'])
        self.assertEqual(self.act(session,'call_next')['visit'],skin['name'])
        self.act(session,'start'); self.act(session,'complete'); self.act(session,'end')
        self.assertEqual(self.stage(skin)['stages'][1]['room'],self.rooms['3'])
        for room,index in [(4,None),(6,0)]:
            session=self.open_room(room,index); self.act(session,'call_next'); self.act(session,'start'); self.act(session,'complete'); self.act(session,'end')
        self.assertEqual(self.stage(kidney)['status'],'Completed')
        self.assertTrue(all(s['state']=='Completed' for s in self.stage(kidney)['stages']))

    def test_idempotency_and_stale_versions(self):
        visit=self.visit(); args=dict(clinic=self.clinic,request_id=self.req(),room=self.rooms['1'])
        a=api.start_session(**args); b=api.start_session(**args); self.assertEqual(a,b)
        with self.assertRaises(frappe.ValidationError): api.start_session(**dict(args,room=self.rooms['4']))
        self.act(a['session'],'call_next')
        with self.assertRaises(frappe.TimestampMismatchError): api.room_action(self.clinic,self.req(),a['session'],a['revision'],'start')
        self.assertEqual(self.stage(visit)['stages'][0]['state'],'Called')

    def test_absent_priority_and_requeue(self):
        a,b=self.visit(),self.visit(1); session=self.open_room(1)
        self.act(session,'call_next'); self.act(session,'absent')
        a=self.stage(a); self.assertEqual(a['stages'][0]['state'],'On Hold')
        a=api.visit_action(self.clinic,self.req(),a['name'],a['revision'],'requeue','Patient returned')
        self.assertEqual(self.act(session,'call_next')['visit'],b['name'])
        self.act(session,'absent')
        self.assertEqual(self.act(session,'call_next')['visit'],a['name'])
        with self.assertRaises(frappe.ValidationError): api.visit_action(self.clinic,self.req(),a['name'],self.stage(a)['revision'],'withdraw','Leaving')

    def test_unassigned_active_doctor_and_atomic_setup(self):
        route = api._route(self.clinic, self.departments[0], self.doctors[1])
        self.assertEqual(route.department, self.departments[0])
        self.assertEqual(len(store.records('Visit',{'clinic':self.clinic})),0)
        setup=api.get_setup(self.clinic); setup['rooms'][0]['room_label']='Must rollback'; setup['routes'][0]['vitals_room']=self.rooms['4']
        with self.assertRaises(frappe.ValidationError): api.save_setup(self.clinic,self.req(),setup['config_version'],setup['rooms'],setup['routes'])
        self.assertFalse(api._value('Room',setup['rooms'][0]['name'],'room_label'))

    def test_routes_are_snapshotted_and_apply_is_explicit(self):
        old=self.visit(); queued=old['stages'][0]['queued_at']
        setup=api.get_setup(self.clinic)
        next(r for r in setup['routes'] if r['department']==self.departments[0])['history_room']=self.rooms['3']
        api.save_setup(self.clinic,self.req(),setup['config_version'],setup['rooms'],setup['routes'])
        self.assertEqual(self.stage(old)['stages'][1]['room'],self.rooms['4'])
        self.assertEqual(self.visit()['stages'][1]['room'],self.rooms['3'])
        preview=api.preview_reroute(self.clinic)
        api.apply_routes(self.clinic,self.req(),preview['config_version'],[{'visit':old['name'],'revision':old['revision']}],'Room moved')
        current=self.stage(old); self.assertEqual(current['token'],old['token']); self.assertEqual(current['stages'][0]['queued_at'],queued)
        self.assertEqual(current['stages'][1]['room'],self.rooms['3'])
        session=self.open_room(1); self.act(session,'call_next'); current=self.stage(old)
        with self.assertRaises(frappe.ValidationError): api.visit_action(self.clinic,self.req(),old['name'],current['revision'],'reroute','Department change',self.departments[1],self.doctors[1])

    def test_permissions_and_direct_write_protection(self):
        with self.assertRaises(frappe.PermissionError): api._doc('Clinic',self.clinic).save(ignore_permissions=True)
        frappe.set_user('Guest')
        for fn in (api.get_setup,api.snapshot,api.display_snapshot):
            with self.assertRaises(frappe.PermissionError): fn(self.clinic)

    def opd_doctor_user(self, role='Online Appointment Doctor'):
        user = self.user(role)
        frappe.db.set_value('Healthcare Practitioner', self.doctors[0],
            {'user_id': user, 'custom_accept_opd_appointments': 1})
        return user

    def test_doctor_bootstrap_and_snapshot_include_complete_assigned_route(self):
        user = self.opd_doctor_user()
        frappe.set_user(user)
        boot = api.bootstrap(room=self.rooms['6'])
        self.assertTrue(boot['can_opd'])
        self.assertTrue(boot['doctor_only'])
        self.assertFalse(boot['manager'])
        self.assertFalse(boot['reception'])
        self.assertEqual([c.name for c in boot['clinics']], [self.clinic])
        self.assertEqual({r['name'] for r in api.snapshot(self.clinic)['rooms']}, {self.rooms[n] for n in ('1','4','6')})
        for number in ('1', '4', '6'):
            self.assertEqual(api.bootstrap(room=self.rooms[number])['room_clinic'],self.clinic)
        for number in ('3', '5'):
            with self.assertRaises(frappe.PermissionError): api.bootstrap(room=self.rooms[number])

    def test_doctor_requires_enabled_opd_profile_and_routed_room(self):
        user = self.opd_doctor_user()
        frappe.set_user(user)
        for field, value, restore in [('custom_accept_opd_appointments', 0, 1),
                ('status', 'Disabled', 'Active'), ('user_id', None, user)]:
            frappe.db.set_value('Healthcare Practitioner', self.doctors[0], field, value)
            self.assertFalse(api.bootstrap()['can_opd'])
            with self.assertRaises(frappe.PermissionError): api.snapshot(self.clinic)
            frappe.db.set_value('Healthcare Practitioner', self.doctors[0], field, restore)
        with patch.object(api, '_route_steps', return_value=[]):
            self.assertFalse(api.bootstrap()['can_opd'])
        with patch.object(api, '_opd_practitioners', return_value=set()):
            with self.assertRaises(frappe.PermissionError): api.start_session(self.clinic,self.req(),self.rooms['6'],self.doctors[0])

    def test_doctor_cannot_read_other_room_patient_or_session(self):
        visit = self.visit(1)
        session = self.open_room(3)
        user = self.opd_doctor_user()
        frappe.set_user(user)
        self.assertEqual(api.snapshot(self.clinic)['visits'], [])
        self.assertEqual(api.snapshot(self.clinic)['sessions'], [])
        for fn in (api.get_visit, api.patient_overview):
            with self.assertRaises(frappe.PermissionError): fn(self.clinic, visit['name'])
        with self.assertRaises(frappe.PermissionError): api.patient_records(self.clinic,visit['name'],'encounters')
        with self.assertRaises(frappe.PermissionError): api.room_vitals(self.clinic, session)
        with self.assertRaises(frappe.PermissionError): self.act(session, 'pause')
        with self.assertRaises(frappe.PermissionError): self.open_room(5, 1)
        for fn in (api.daily_visits, api.queue_snapshot, api.display_snapshot, api.get_setup, api.checkout_list):
            with self.assertRaises(frappe.PermissionError): fn(self.clinic)

    def test_doctor_can_operate_own_room_and_retries_cannot_bypass_revocation(self):
        visit = self.visit()
        for number in (1, 4):
            session = self.open_room(number)
            self.act(session,'call_next');self.act(session,'start');self.act(session,'complete');self.act(session,'end')
        user = self.opd_doctor_user()
        frappe.set_user(user)
        request = dict(clinic=self.clinic,request_id=self.req(),room=self.rooms['6'],practitioner=self.doctors[0])
        opened = api.start_session(**request)
        self.assertEqual(api.start_session(**request), opened)
        session = opened['session']
        self.assertEqual(self.act(session,'call_next')['visit'], visit['name'])
        self.act(session,'start')
        self.assertEqual(api.room_vitals(self.clinic,session)['visit'],visit['name'])
        self.act(session,'complete');self.act(session,'end')
        self.assertEqual(api.get_visit(self.clinic,visit['name'])['status'],'Completed')
        frappe.db.set_value('Healthcare Practitioner',self.doctors[0],'custom_accept_opd_appointments',0)
        with self.assertRaises(frappe.PermissionError): api.start_session(**request)

    def test_doctor_cannot_select_another_doctor_in_shared_room(self):
        user = self.opd_doctor_user()
        room = api._doc('Room',self.rooms['6'])
        room.assignments.append(frappe._dict(practitioner=self.doctors[1]))
        frappe.flags.in_opd_mutation=True
        try: api._save(room)
        finally: frappe.flags.in_opd_mutation=False
        frappe.set_user(user)
        assignments=next(r for r in api.snapshot(self.clinic)['rooms'] if r['name']==room.name)['assignments']
        self.assertEqual(assignments,[{'practitioner':self.doctors[0]}])
        with self.assertRaises(frappe.PermissionError): api.start_session(self.clinic,self.req(),room.name,self.doctors[1])

    def test_legacy_doctor_roles_are_scoped_but_managers_retain_access(self):
        user = self.opd_doctor_user()
        frappe.set_user(user)
        for role in api.DOCTOR_ROLES - {'Appointment Manager'}:
            self.roles[user]=[role]
            self.assertEqual(api._assigned_rooms(self.clinic),{self.rooms[n] for n in ('1','4','6')})
            self.assertFalse(api._manager())
        self.roles[user]=['Online Appointment Doctor','System Manager']
        self.assertFalse(api.bootstrap()['doctor_only'])
        self.assertEqual(len(api.snapshot(self.clinic)['rooms']),5)

    def test_doctor_can_access_assigned_nonconsultation_room(self):
        user = self.opd_doctor_user()
        room = api._doc('Room',self.rooms['1'])
        room.set('assignments',[{'practitioner':self.doctors[0]}])
        frappe.flags.in_opd_mutation=True
        try: api._save(room)
        finally: frappe.flags.in_opd_mutation=False
        frappe.set_user(user)
        self.assertEqual(api._assigned_rooms(self.clinic),set(self.rooms.values()))
        self.open_room(1)

    def test_route_visibility_does_not_expand_through_shared_rooms(self):
        own = self.visit()
        other = self.visit(1)
        session = self.open_room(1)
        user = self.opd_doctor_user()
        frappe.set_user(user)
        snapshot = api.snapshot(self.clinic)
        self.assertEqual({v['name'] for v in snapshot['visits']},{own['name']})
        self.assertEqual({r['name'] for r in snapshot['rooms'] if r['can_operate']},{self.rooms['6']})
        self.assertEqual(api.get_visit(self.clinic,own['name'])['name'],own['name'])
        with self.assertRaises(frappe.PermissionError): api.get_visit(self.clinic,other['name'])
        with self.assertRaises(frappe.PermissionError): self.open_room(4)
        with self.assertRaises(frappe.PermissionError): self.act(session,'pause')

    def test_shared_room_session_does_not_expose_other_route_patient(self):
        other = self.visit(1)
        session = self.open_room(1)
        self.act(session,'call_next')
        user = self.opd_doctor_user()
        frappe.set_user(user)
        snapshot=api.snapshot(self.clinic)
        self.assertEqual(snapshot['visits'],[])
        self.assertIsNone(snapshot['sessions'][0]['current_visit'])
        self.assertTrue(snapshot['sessions'][0]['restricted_patient'])
        with self.assertRaises(frappe.PermissionError): api.room_vitals(self.clinic,session)

    def test_busy_room_assignment_cannot_change(self):
        self.visit(); session=self.open_room(1); self.act(session,'call_next')
        setup=api.get_setup(self.clinic); next(r for r in setup['rooms'] if r['room_number']=='1')['enabled']=0
        with self.assertRaises(frappe.ValidationError): api.save_setup(self.clinic,self.req(),setup['config_version'],setup['rooms'],setup['routes'])
        self.assertEqual(api._value('Room',self.rooms['1'],'enabled'),1)

    def test_linked_booking_single_visit_and_completion(self):
        from mobile_app.api import appointment_calendar as cal
        patient='opd-patient-'+self.suffix
        encounter='opd-encounter-'+self.suffix
        booking='opd-booking-'+self.suffix
        mobile='opd-mobile-'+self.suffix
        frappe.get_doc({'doctype':'Patient','name':patient,'patient_name':'OPD integration patient'}).db_insert()
        frappe.get_doc({'doctype':'Patient Encounter','name':encounter,'patient':patient,
            'practitioner':self.doctors[0],'sr_encounter_type':'Appointment','sr_encounter_place':'OPD',
            'sr_encounter_status':'Draft','encounter_reference':booking}).db_insert()
        frappe.get_doc({'doctype':'Clinic Appointment','name':booking,'encounter_reference':encounter,'appointment_status':'Draft'}).db_insert()
        frappe.get_doc({'doctype':'Mobile App Appointment','name':mobile,'patient_encounter':encounter,'status':'Booked'}).db_insert()
        cal.update_appointment('Patient Encounter',encounter,'approve','Pending')
        args=dict(clinic=self.clinic,request_id=self.req(),department=self.departments[0],doctor=self.doctors[0],source_doctype='Mobile App Appointment',source_name=mobile)
        visit=api.check_in(**args)
        self.assertFalse(visit['can_complete_appointment'])
        with self.assertRaises(frappe.ValidationError):
            api.complete_appointment(self.clinic,self.req(),visit['name'],visit['revision'])
        self.assertEqual(frappe.as_json(api.check_in(**args)),frappe.as_json(visit))
        repeat=api.check_in(**dict(args,request_id=self.req(),source_doctype='Patient Encounter',source_name=encounter))
        self.assertEqual(visit['name'],repeat['name'])
        self.assertEqual(frappe.db.get_value('Clinic Appointment',booking,'appointment_status'),'Draft')
        doc=frappe.get_doc('Clinic Appointment',booking); doc.appointment_status='Completed'
        api.preserve_clinic_progress(doc); self.assertEqual(doc.appointment_status,'Confirmed')
        for number,doctor in [(1,None),(4,None),(6,0)]:
            session=self.open_room(number,doctor)
            self.act(session,'call_next');self.act(session,'start');self.act(session,'complete');self.act(session,'end')
        self.assertEqual(frappe.db.get_value('Clinic Appointment',booking,'appointment_status'),'Draft')
        current=api.get_visit(self.clinic,visit['name'])
        self.assertEqual(current['appointment_status'],'Checked In')
        self.assertTrue(current['can_complete_appointment'])
        for role in ('Appointment Agent','Appointment Manager','System Manager','Mobile App Doctor'):
            user=self.user(role);frappe.set_user(user)
            with self.assertRaises(frappe.PermissionError):
                api.complete_appointment(self.clinic,self.req(),visit['name'],current['revision'])
        staff=self.user('OPD Staff');frappe.set_user(staff)
        args=dict(clinic=self.clinic,request_id=self.req(),visit=visit['name'],expected_version=current['revision'])
        result=api.complete_appointment(**args)
        self.assertEqual(result['appointment_status'],'Completed')
        self.assertFalse(result['can_complete_appointment'])
        self.assertEqual(api.complete_appointment(**args),result)
        with self.assertRaises(frappe.TimestampMismatchError):
            api.complete_appointment(**dict(args,request_id=self.req()))
        workflow=cal._workflow('Patient Encounter',encounter)
        self.assertEqual(workflow.completed_by,staff)
        self.assertTrue(workflow.checked_out_at)
        self.assertEqual(frappe.db.get_value('Patient Encounter',encounter,'sr_encounter_status'),'Draft')
        self.assertEqual(frappe.db.get_value('Clinic Appointment',booking,'appointment_status'),'Draft')
        self.assertEqual(len(store.records('Visit',{'clinic':self.clinic})),1)

    def user(self, role):
        user=role.replace(' ','-').lower()+'-'+self.req()+'@example.invalid'
        frappe.get_doc({'doctype':'User','name':user,'email':user,'first_name':'OPD Test','enabled':1,'user_type':'System User'}).db_insert()
        self.roles[user]=[role]
        return user

    def test_display_restricted_and_opd_staff_have_full_controls(self):
        display=self.user('OPD Display');staff=self.user('OPD Staff')
        setup=api.get_setup(self.clinic)
        next(r for r in setup['rooms'] if r['room_number']=='1')['assignments'].append({'user':staff,'practitioner':None})
        api.save_setup(self.clinic,self.req(),setup['config_version'],setup['rooms'],setup['routes'],[display])
        self.visit();session=self.open_room(1);self.act(session,'call_next')
        frappe.set_user(display)
        snapshot=api.display_snapshot(self.clinic)
        self.assertEqual(len(snapshot['calls']),1)
        self.assertEqual(set(snapshot['calls'][0]),{'call_id','token','visit_date','patient_name','room','stage'})
        for fn in [api.get_setup,api.snapshot]:
            with self.assertRaises(frappe.PermissionError):fn(self.clinic)
        frappe.set_user(staff)
        self.assertEqual(len(api.snapshot(self.clinic)['rooms']),5)
        self.act(session,'start')
        self.assertTrue(api.bootstrap()['manager'])
        self.assertTrue(api.get_setup(self.clinic)['departments'])
        self.act(session,'complete')
        current=api.get_setup(self.clinic)
        api.save_setup(self.clinic,self.req(),current['config_version'],current['rooms'],current['routes'])

    def test_priority_precedes_arrival_and_walkin_retry_returns_token(self):
        first,second=self.visit(),self.visit(1)
        second=api.visit_action(self.clinic,self.req(),second['name'],second['revision'],'priority','Reception triage',priority=1)
        retry=api.check_in(self.clinic,self.req(),self.departments[1],self.doctors[1],patient=second['patient'])
        self.assertEqual(retry['name'],second['name'])
        session=self.open_room(1)
        self.assertEqual(self.act(session,'call_next')['visit'],second['name'])

    def test_consultation_room_calls_route_queue_in_order_regardless_of_booked_doctor(self):
        other=self.user('OPD Staff');setup=api.get_setup(self.clinic)
        room5=next(r for r in setup['rooms'] if r['room_number']=='5')
        room5['assignments']=[{'user':other,'practitioner':self.doctors[1]},{'user':'Administrator','practitioner':self.doctors[0]}]
        room6=next(r for r in setup['rooms'] if r['room_number']=='6');room6['enabled']=0;room6['assignments']=[]
        for route in setup['routes']:route['consultation_room']=self.rooms['5'];route['history_room']=self.rooms['3']
        api.save_setup(self.clinic,self.req(),setup['config_version'],setup['rooms'],setup['routes'])
        skin,kidney=self.visit(1),self.visit(0)
        for room in [1,3]:
            session=self.open_room(room)
            for visit in [skin,kidney]:
                self.assertEqual(self.act(session,'call_next')['visit'],visit['name'])
                self.act(session,'start');self.act(session,'complete')
            self.act(session,'end')
        session=self.open_room(5,0)
        self.assertEqual(self.act(session,'call_next')['visit'],skin['name'])
        self.assertEqual(self.stage(skin)['consultation_doctor'], self.doctors[0])
        self.assertEqual(self.stage(skin)['original_doctor'], self.doctors[1])
        self.assertEqual(self.stage(kidney)['stages'][2]['state'],'Waiting')
        self.act(session,'start');self.act(session,'complete')
        self.assertEqual(self.act(session,'call_next')['visit'],kidney['name'])

    def test_reroute_preserves_completed_stages(self):
        visit=self.visit();session=self.open_room(1)
        self.act(session,'call_next');self.act(session,'start');self.act(session,'complete');self.act(session,'end')
        before=self.stage(visit)
        after=api.visit_action(self.clinic,self.req(),visit['name'],before['revision'],'reroute','Department corrected',self.departments[1],self.doctors[1])
        self.assertEqual(before['stages'][0],after['stages'][0])
        self.assertEqual(before['stages'][1]['queued_at'],after['stages'][1]['queued_at'])
        self.assertEqual(after['stages'][1]['room'],self.rooms['3'])
        self.assertEqual(before['token'],after['token'])

    def test_new_walkin_patient_uses_existing_patient_validation(self):
        gender=frappe.db.get_value('Gender',{},'name')
        visit=api.check_in(self.clinic,self.req(),self.departments[0],self.doctors[0],patient_details={'first_name':'OPD Walkin Test '+self.suffix,'sex':gender,'mobile':'7700'+str(int(self.suffix,16))[-6:].zfill(6)})
        self.assertTrue(frappe.db.exists('Patient',visit['patient']))
        self.assertEqual(visit['token'],'001')

    def test_legacy_records_absent_and_direct_payload_edit_is_denied(self):
        from mobile_app.opd_setup import LEGACY
        self.assertFalse(frappe.get_all('DocType',filters={'name':['in',list(LEGACY)]},pluck='name'))
        visit=self.visit()
        workflow=frappe.db.get_value(store.WORKFLOW,{'opd_visit_id':visit['name']},'name')
        self.assertTrue(workflow)
        doc=frappe.get_doc(store.WORKFLOW,workflow);doc.opd_status='Completed'
        with self.assertRaises(frappe.PermissionError):doc.save(ignore_permissions=True)
        self.assertEqual(store.value('Visit',visit['name'],'status'),'Active')
        settings=frappe.get_doc(store.SETTINGS);settings.set(store.FIELD,'{}')
        store.protect_settings(settings)
        self.assertEqual(frappe.parse_json(settings.get(store.FIELD))['default_clinic'], self.clinic)
        state = frappe.get_doc(store.STATE, store.state_key('Clinic',self.clinic))
        state.payload = '{}'
        with self.assertRaises(frappe.PermissionError): state.save(ignore_permissions=True)
        self.assertEqual(store.get('Clinic',self.clinic).name,self.clinic)

    def test_setup_lists_departments_and_genders_without_filters(self):
        setup=api.get_setup(self.clinic)
        self.assertTrue(set(self.departments).issubset(set(setup['departments'])))
        self.assertEqual(set(setup['departments']),set(frappe.get_all('Medical Department',pluck='name')))
        self.assertEqual(set(setup['genders']),set(frappe.get_all('Gender',pluck='name')))

    def test_staff_share_controls_without_duplicate_room_sessions(self):
        staff=self.user('OPD Staff');other=self.user('OPD Staff')
        frappe.set_user(staff)
        session=self.open_room(1)
        self.assertEqual(api._value('Session',session,'controller'),staff)
        frappe.set_user(other)
        with self.assertRaises(frappe.ValidationError): self.open_room(1)
        self.act(session,'pause')
        frappe.set_user(staff);self.act(session,'end')
        frappe.set_user(other);self.open_room(1)

    def test_finish_and_call_next_is_atomic_and_retry_safe(self):
        first,second=self.visit(),self.visit(1)
        session=self.open_room(1);self.act(session,'call_next');self.act(session,'start')
        args=dict(clinic=self.clinic,request_id=self.req(),session=session,expected_version=api._value('Session',session,'revision'),action='complete_next')
        result=api.room_action(**args)
        self.assertEqual(api.room_action(**args),result)
        self.assertEqual(result['visit'],second['name'])
        self.assertEqual(self.stage(first)['stages'][0]['state'],'Completed')
        self.assertEqual(self.stage(first)['stages'][1]['state'],'Waiting')
        self.assertEqual(self.stage(second)['stages'][0]['state'],'Called')
        self.assertEqual(result['audit']['next_call']['affected_visit'],second['name'])
        self.assertEqual(len(api.display_snapshot(self.clinic)['calls']),1)

    def test_finish_with_empty_queue_keeps_room_open(self):
        visit=self.visit();session=self.open_room(1);self.act(session,'call_next');self.act(session,'start')
        self.act(session,'pause')
        with self.assertRaises(frappe.ValidationError):self.act(session,'complete_next')
        self.assertEqual(self.stage(visit)['stages'][0]['state'],'In Progress')
        self.act(session,'resume');result=self.act(session,'complete_next')
        self.assertIsNone(result['visit'])
        self.assertIsNone(result['audit']['next_call'])
        self.assertEqual(api._value('Session',session,'status'),'Available')
        self.assertEqual(self.stage(visit)['stages'][0]['state'],'Completed')

    def test_same_user_controls_multiple_rooms_with_active_patient(self):
        patient=self.visit()
        first=self.open_room(1)
        self.act(first,'call_next');self.act(first,'start')
        second=self.open_room(4)
        self.assertNotEqual(first,second)
        self.assertEqual(self.stage(patient)['stages'][0]['state'],'In Progress')
        self.assertEqual(api._value('Session',first,'current_visit'),patient['name'])

    def test_walkin_syncs_calendar_and_retries(self):
        from mobile_app.api import appointment_calendar as cal
        patient='walkin-patient-'+self.suffix
        frappe.get_doc({'doctype':'Patient','name':patient,'patient_name':'Walkin test'}).db_insert()
        encounter='walkin-encounter-'+self.suffix
        frappe.get_doc({'doctype':'Patient Encounter','name':encounter,'patient':patient,
            'practitioner':self.doctors[0],'sr_encounter_type':'Appointment',
            'sr_encounter_place':'OPD','pe_appointment_date':frappe.utils.today()}).db_insert()
        cal.update_appointment('Patient Encounter',encounter,'approve','Pending')
        visit=api.check_in(self.clinic,self.req(),self.departments[0],self.doctors[0],patient=patient)
        self.assertEqual(visit['source_name'],encounter)
        doc=frappe.get_doc('Patient Encounter',encounter)
        self.assertEqual(cal._status(doc,cal._workflow(doc.doctype,doc.name)),'Checked In')
        again=api.check_in(self.clinic,self.req(),self.departments[0],self.doctors[0],patient=patient)
        self.assertEqual(again['name'],visit['name'])

    def test_existing_walkin_is_linked_without_resetting_progress(self):
        from mobile_app.api import appointment_calendar as cal
        visit=self.visit()
        session=self.open_room(1)
        self.act(session,'call_next');self.act(session,'start');self.act(session,'complete')
        stages=self.stage(visit)['stages']
        encounter='legacy-walkin-'+self.suffix
        frappe.get_doc({'doctype':'Patient Encounter','name':encounter,'patient':visit['patient'],
            'practitioner':self.doctors[0],'sr_encounter_type':'Appointment',
            'sr_encounter_place':'OPD','pe_appointment_date':frappe.utils.today()}).db_insert()
        cal.update_appointment('Patient Encounter',encounter,'approve','Pending')
        args=dict(clinic=self.clinic,department=self.departments[0],doctor=self.doctors[0],
            patient=visit['patient'],source_doctype='Patient Encounter',source_name=encounter)
        linked=api.check_in(request_id=self.req(),**args)
        self.assertEqual(linked['name'],visit['name'])
        self.assertEqual(linked['token'],visit['token'])
        self.assertEqual(linked['stages'],stages)
        self.assertEqual(linked['source_name'],encounter)
        doc=frappe.get_doc('Patient Encounter',encounter)
        self.assertEqual(cal._status(doc,cal._workflow(doc.doctype,doc.name)),'Checked In')
        again=api.check_in(request_id=self.req(),**args)
        self.assertEqual(again['name'],visit['name'])
        self.assertEqual(len(store.records('Visit',{'clinic':self.clinic})),1)

    def test_display_missing_clinic_resolves_only_authorized_single_clinic(self):
        with patch.object(api, 'bootstrap', return_value={'clinics':[{'name':self.clinic}]}):
            self.assertEqual(api.display_snapshot(),api.display_snapshot(self.clinic))
        for clinics in [[],[{'name':self.clinic},{'name':'another'}]]:
            with patch.object(api, 'bootstrap', return_value={'clinics':clinics}):
                with self.assertRaises(frappe.PermissionError):api.display_snapshot()
        frappe.set_user('Guest')
        with self.assertRaises(frappe.PermissionError):api.display_snapshot()

    def test_end_day_preserves_history_and_retry(self):
        visit=self.visit();session=self.open_room(1)
        day=frappe.utils.today()
        before=api.daily_visits(self.clinic,day)
        self.assertEqual(before['counts']['Waiting'],1)
        preview=api.preview_end_day(self.clinic,day)
        args=dict(clinic=self.clinic,request_id=self.req(),date=day,
            expected_sequence=preview['sequence'],reason='Clinic closed',close_visits=1)
        result=api.end_day(**args)
        self.assertEqual(result,api.end_day(**args))
        self.assertEqual(result['closed_visits'],[visit['name']])
        self.assertFalse(store.records('Session',{'clinic':self.clinic}))
        after=api.daily_visits(self.clinic,day)
        self.assertEqual(after['counts']['Withdrawn'],1)
        self.assertEqual(after['visits'][0]['token'],visit['token'])

    def test_end_day_releases_claimed_visits_and_rejects_stale_preview(self):
        visit=self.visit();session=self.open_room(1)
        preview=api.preview_end_day(self.clinic,frappe.utils.today())
        self.act(session,'call_next')
        with self.assertRaises(frappe.TimestampMismatchError):
            api.end_day(self.clinic,self.req(),preview['date'],preview['sequence'],'Closing',1)
        preview=api.preview_end_day(self.clinic,preview['date'])
        result=api.end_day(self.clinic,self.req(),preview['date'],preview['sequence'],'Closing',1)
        self.assertEqual(self.stage(visit)['status'],'Withdrawn')
        self.assertEqual(result['released_patients'][0]['previous_state'],'Called')
        self.assertFalse(store.records('Session',{'clinic':self.clinic}))
        self.assertEqual(api.display_snapshot(self.clinic)['calls'],[])

    def test_daily_history_date_and_guest_access(self):
        visit=self.visit()
        self.assertEqual(api.daily_visits(self.clinic,frappe.utils.add_days(frappe.utils.today(),-1))['counts']['Total'],0)
        frappe.set_user('Guest')
        with self.assertRaises(frappe.PermissionError):api.daily_visits(self.clinic)
        with self.assertRaises(frappe.PermissionError):api.preview_end_day(self.clinic,frappe.utils.today())

    def test_end_day_releases_in_progress_without_completing_treatment(self):
        visit=self.visit();session=self.open_room(1)
        self.act(session,'call_next');self.act(session,'start')
        preview=api.preview_end_day(self.clinic,frappe.utils.today())
        result=api.end_day(self.clinic,self.req(),preview['date'],preview['sequence'],'Clinic closed',1)
        self.assertEqual(result['released_patients'][0]['previous_state'],'In Progress')
        current=self.stage(visit)
        self.assertEqual(current['status'],'Withdrawn')
        self.assertFalse(current['stages'][0]['completed_at'])
        self.assertEqual(current['stages'][1]['state'],'Not Ready')

    def test_room_purpose_create_rename_delete_and_in_use_guard(self):
        setup=api.get_setup(self.clinic)
        purposes=setup['purposes']+[{'id':'triage','name':'Triage','stage':'Vitals'}]
        api.save_setup(self.clinic,self.req(),setup['config_version'],setup['rooms'],setup['routes'],purposes=purposes)
        setup=api.get_setup(self.clinic)
        purposes[-1]['name']='Initial assessment'
        api.save_setup(self.clinic,self.req(),setup['config_version'],setup['rooms'],setup['routes'],purposes=purposes)
        setup=api.get_setup(self.clinic)
        self.assertEqual(setup['purposes'][-1]['name'],'Initial assessment')
        api.save_setup(self.clinic,self.req(),setup['config_version'],setup['rooms'],setup['routes'],purposes=purposes[:-1])
        setup=api.get_setup(self.clinic)
        with self.assertRaises(frappe.ValidationError):
            api.save_setup(self.clinic,self.req(),setup['config_version'],setup['rooms'],setup['routes'],purposes=setup['purposes'][1:])

    def test_custom_room_purpose_keeps_routing_stage(self):
        setup=api.get_setup(self.clinic)
        purposes=setup['purposes']+[{'id':'triage','name':'Triage','stage':'Vitals'}]
        next(r for r in setup['rooms'] if r['room_number']=='1')['purpose_id']='triage'
        for route in setup['routes']:
            route['vitals_room']=None
            route['steps'][0]['purpose_id']='triage'
        api.save_setup(self.clinic,self.req(),setup['config_version'],setup['rooms'],setup['routes'],purposes=purposes)
        room=next(r for r in api.get_setup(self.clinic)['rooms'] if r['room_number']=='1')
        self.assertEqual(room['purpose_name'],'Triage')
        self.assertEqual(room['purpose'],'Vitals')
        self.assertEqual(next(s['room'] for s in self.visit()['stages'] if s['purpose_id']=='triage'),room['name'])

    def test_added_purpose_is_a_real_fourth_step_and_old_visit_stays_saved(self):
        old=self.visit()
        setup=api.get_setup(self.clinic)
        purposes=setup['purposes']+[{'id':'lab','name':'Lab Test','stage':'Vitals'}]
        setup['rooms'].append({'client_id':'lab-room','room_number':'7','purpose_id':'lab','purpose':'Vitals','enabled':1,'assignments':[]})
        for route in setup['routes']:
            route['steps'].append({'purpose_id':'lab','stage':'Lab Test','room':'lab-room'})
        api.save_setup(self.clinic,self.req(),setup['config_version'],setup['rooms'],setup['routes'],purposes=purposes)
        visit=self.visit()
        self.assertEqual([s['stage'] for s in visit['stages']],['Vitals','Medical History','Lab Test','Doctor Consultation'])
        self.assertEqual(len(self.stage(old)['stages']),3)
        # Withdraw the older unclaimed visit so the new visit is next in each queue.
        api.visit_action(self.clinic,self.req(),old['name'],self.stage(old)['revision'],'withdraw','Test isolates new route')
        rooms={r['name']:r for r in api.get_setup(self.clinic)['rooms']}
        for i,stage in enumerate(visit['stages']):
            room=rooms[stage['room']]
            session=api.start_session(self.clinic,self.req(),room['name'],self.doctors[0] if room['purpose']=='Doctor Consultation' else None)['session']
            self.act(session,'call_next');self.act(session,'start');self.act(session,'complete')
            self.assertEqual(self.stage(visit)['status'],'Completed' if i==3 else 'Active')
            self.act(session,'end')

    def test_delete_unused_room_and_department_route(self):
        setup=api.get_setup(self.clinic)
        # Remove a route and its exclusive rooms together.
        remaining=[r for r in setup['routes'] if r['department']==self.departments[0]]
        rooms=[r for r in setup['rooms'] if r['room_number'] not in ('3','5')]
        api.save_setup(self.clinic,self.req(),setup['config_version'],rooms,remaining)
        after=api.get_setup(self.clinic)
        self.assertEqual(len(after['routes']),1)
        self.assertEqual(len(after['rooms']),3)
        self.assertTrue(frappe.db.exists('Medical Department',self.departments[1]))

    def test_cannot_delete_room_in_route_or_department_with_active_visit(self):
        setup=api.get_setup(self.clinic)
        rooms=[r for r in setup['rooms'] if r['room_number']!='1']
        with self.assertRaises(frappe.ValidationError):
            api.save_setup(self.clinic,self.req(),setup['config_version'],rooms,setup['routes'])
        self.visit()
        with self.assertRaises(frappe.ValidationError):
            api.save_setup(self.clinic,self.req(),setup['config_version'],setup['rooms'],[])
        self.assertEqual(len(api.get_setup(self.clinic)['routes']),2)

    def test_branch_copy_and_access_isolation(self):
        staff=self.user('OPD Staff')
        result=api.save_branch(self.clinic,self.req(),'Noida '+self.suffix,'N'+self.suffix[:5],members=[staff],copy_setup=1)
        branch=result['branch']
        copied=api.get_setup(branch)
        self.assertEqual(len(copied['rooms']),5)
        self.assertTrue(all(r['name'] not in self.rooms.values() for r in copied['rooms']))
        self.assertEqual(api.daily_visits(branch)['counts']['Total'],0)
        other=self.user('OPD Staff')
        frappe.set_user(other)
        with self.assertRaises(frappe.PermissionError):api.snapshot(branch)
        frappe.set_user(staff)
        self.assertEqual(len(api.snapshot(branch)['rooms']),5)
        with self.assertRaises(frappe.PermissionError):api.save_branch(branch,self.req(),'Forbidden','NO',members=[])
        frappe.set_user('Administrator')
        self.open_room(6,0)
        consult=next(r for r in copied['rooms'] if r['room_number']=='6')
        with self.assertRaises(frappe.ValidationError):api.start_session(branch,self.req(),consult['name'],self.doctors[0])

    def test_branch_prefix_and_end_day_isolation(self):
        result=api.save_branch(self.clinic,self.req(),'Noida '+self.suffix,'N'+self.suffix[:5],members=[],copy_setup=1)
        branch=result['branch'];first=self.visit()
        patient='branch-patient-'+self.suffix
        frappe.get_doc({'doctype':'Patient','name':patient,'patient_name':patient}).db_insert()
        visit=api.check_in(branch,self.req(),self.departments[0],self.doctors[0],patient=patient)
        self.assertTrue(visit['token'].endswith('-001'))
        preview=api.preview_end_day(branch,frappe.utils.today())
        api.end_day(branch,self.req(),preview['date'],preview['sequence'],'Closed branch',1)
        self.assertEqual(self.stage(first)['status'],'Active')

    def test_appointment_branch_binding_and_wrong_branch_checkin(self):
        from mobile_app.api import appointment_calendar as cal
        branch=api.save_branch(self.clinic,self.req(),'Noida '+self.suffix,'N'+self.suffix[:5],members=[],copy_setup=1)['branch']
        patient='branch-booking-patient-'+self.suffix
        frappe.get_doc({'doctype':'Patient','name':patient,'patient_name':patient}).db_insert()
        encounter='branch-booking-'+self.suffix
        frappe.get_doc({'doctype':'Patient Encounter','name':encounter,'patient':patient,'practitioner':self.doctors[0],
            'sr_encounter_type':'Appointment','sr_encounter_place':'OPD','pe_appointment_date':frappe.utils.today()}).db_insert()
        cal.update_appointment('Patient Encounter',encounter,'approve','Pending')
        api.assign_appointment_branch(branch,self.req(),'Patient Encounter',encounter,'Patient chose Noida')
        self.assertEqual(api.appointment_branch('Patient Encounter',encounter),branch)
        with self.assertRaises(frappe.ValidationError):
            api.check_in(self.clinic,self.req(),self.departments[0],self.doctors[0],source_doctype='Patient Encounter',source_name=encounter)
        result=api.check_in(branch,self.req(),self.departments[0],self.doctors[0],source_doctype='Patient Encounter',source_name=encounter)
        self.assertEqual(result['clinic'],branch)

    def test_delete_empty_branch_and_protect_configured_branch(self):
        branch=api.save_branch(self.clinic,self.req(),'Empty '+self.suffix,'E'+self.suffix[:5],members=[])['branch']
        revision=api.branch_details(branch)['revision']
        args=dict(clinic=self.clinic,request_id=self.req(),branch=branch,expected_revision=revision,reason='Test branch no longer needed')
        self.assertEqual(api.delete_branch(**args),api.delete_branch(**args))
        self.assertFalse(store.records('Clinic',{'name':branch}))
        other=api.save_branch(self.clinic,self.req(),'Configured '+self.suffix,'C'+self.suffix[:5],members=[],copy_setup=1)['branch']
        with self.assertRaises(frappe.ValidationError):
            api.delete_branch(self.clinic,self.req(),other,api.branch_details(other)['revision'],'Remove')
        staff=self.user('OPD Staff');frappe.set_user(staff)
        with self.assertRaises(frappe.PermissionError):api.list_branches()

    def test_readonly_patient_view_and_record_tabs(self):
        visit=self.visit()
        result=api.patient_overview(self.clinic,visit['name'])
        self.assertEqual(result['patient']['name'],visit['patient'])
        self.assertTrue(all(f['type'] not in ('Password','HTML','Button') for f in result['patient']['fields']))
        for tab in ('invoice','prescription','history','dispatch'):
            result=api.patient_records(self.clinic,visit['name'],tab)
            self.assertIn('records',result)
        self.assertEqual(self.stage(visit)['revision'],visit['revision'])
        with self.assertRaises(frappe.ValidationError):api.patient_records(self.clinic,visit['name'],'anything')
        frappe.set_user('Guest')
        with self.assertRaises(frappe.PermissionError):api.patient_overview(self.clinic,visit['name'])

    def test_patient_view_respects_patient_read_permission(self):
        visit=self.visit()
        staff=self.user('OPD Staff');frappe.set_user(staff)
        with patch.object(frappe,'has_permission',return_value=False):
            with self.assertRaises(frappe.PermissionError):api.patient_overview(self.clinic,visit['name'])

    def test_room_vitals_append_encounter_notes_and_safe_retry(self):
        visit=self.visit();session=self.open_room(1)
        self.act(session,'call_next');self.act(session,'start')
        options=api.add_vital_option(self.clinic,self.req(),session,'Temperature','C')['options']
        custom=options[-1]['id']
        context=api.room_vitals(self.clinic,session)
        args=dict(clinic=self.clinic,request_id=self.req(),session=session,expected_session_revision=context['session_revision'],visit=visit['name'],expected_revision=context['revision'],values={'pulse':72,custom:36.5})
        result=api.update_room_vitals(**args)
        notes=frappe.db.get_value('Patient Encounter',result['encounter'],'sr_notes')
        self.assertIn('Temperature: 36.5 C',notes)
        self.assertEqual(result,api.update_room_vitals(**args))
        self.assertEqual(notes,frappe.db.get_value('Patient Encounter',result['encounter'],'sr_notes'))
        summary=api.patient_overview(self.clinic,visit['name'])
        self.assertTrue(any(f['label']=='Heart Rate / Pulse' and f['value']==72 for f in summary['vitals']['fields']))
        context=api.room_vitals(self.clinic,session)
        api.update_room_vitals(self.clinic,self.req(),session,context['session_revision'],visit['name'],context['revision'],{'pulse':74})
        self.assertIn(notes,frappe.db.get_value('Patient Encounter',result['encounter'],'sr_notes'))

    def test_room_vitals_require_started_patient(self):
        visit=self.visit();session=self.open_room(1);self.act(session,'call_next')
        context=api.room_vitals(self.clinic,session)
        with self.assertRaises(frappe.ValidationError):
            api.update_room_vitals(self.clinic,self.req(),session,context['session_revision'],visit['name'],context['revision'],{'pulse':72})

    def test_delete_vital_options_stays_empty_and_preserves_notes(self):
        visit=self.visit();session=self.open_room(1)
        self.act(session,'call_next');self.act(session,'start')
        context=api.room_vitals(self.clinic,session)
        result=api.update_room_vitals(self.clinic,self.req(),session,context['session_revision'],visit['name'],context['revision'],{'pulse':72})
        notes=frappe.db.get_value('Patient Encounter',result['encounter'],'sr_notes')
        for option in context['options']:
            api.delete_vital_option(self.clinic,self.req(),session,option['id'])
        self.assertEqual(api.room_vitals(self.clinic,session)['options'],[])
        self.assertEqual(frappe.db.get_value('Patient Encounter',result['encounter'],'sr_notes'),notes)

    def test_named_route_checkin_without_department_and_reroute(self):
        setup = api.get_setup(self.clinic)
        route = dict(next(r for r in setup['routes'] if r['department'] == self.departments[0]))
        route.pop('name')
        route.pop('department')
        route['route_name'] = 'General OPD route'
        api.save_setup(self.clinic, self.req(), setup['config_version'], setup['rooms'], setup['routes'] + [route])
        setup = api.get_setup(self.clinic)
        route = next(r for r in setup['routes'] if r['route_name'] == 'General OPD route')
        patient = 'Named route patient ' + self.req()
        frappe.get_doc({'doctype':'Patient','name':patient,'first_name':patient,'patient_name':patient}).db_insert()
        with patch('mobile_app.token_notifications.queue_token'):
            visit = api.check_in(self.clinic, self.req(), route_id=route['name'], doctor=self.doctors[0], patient=patient)
        self.assertEqual(visit['route_id'], route['name'])
        self.assertEqual(visit['route_name'], 'General OPD route')
        self.assertFalse(visit['department'])
        self.assertEqual(len(visit['stages']), 3)
        # Renaming must not break active visit identity or route application.
        route['route_name'] = 'Standard OPD route'
        api.save_setup(self.clinic, self.req(), setup['config_version'], setup['rooms'], setup['routes'])
        setup = api.get_setup(self.clinic)
        with self.assertRaises(frappe.ValidationError):
            api.save_setup(self.clinic, self.req(), setup['config_version'], setup['rooms'],
                [r for r in setup['routes'] if r['name'] != route['name']])
        target = next(r for r in setup['routes'] if r['department'] == self.departments[1])
        updated = api.visit_action(self.clinic, self.req(), visit['name'], visit['revision'], 'reroute',
            'Test room route change', route_id=target['name'], doctor=self.doctors[1])
        self.assertEqual(updated['route_id'], target['name'])
        self.assertFalse(updated['department'])
        self.assertEqual(updated['stages'][-1]['room'], self.rooms['5'])

    def test_named_routes_require_unique_names_and_explicit_selection(self):
        setup = api.get_setup(self.clinic)
        setup['routes'][1]['route_name'] = setup['routes'][0]['route_name'].upper()
        with self.assertRaises(frappe.ValidationError):
            api.save_setup(self.clinic, self.req(), setup['config_version'], setup['rooms'], setup['routes'])
        for selection in (None, 'missing-route'):
            with self.assertRaises(frappe.ValidationError):
                api._route(self.clinic, selection, self.doctors[0])
        with self.assertRaises(frappe.ValidationError):
            api._route('another-branch', self.setup['routes'][0]['name'], self.doctors[0])

    def test_call_next_follows_room_route_and_records_current_doctor(self):
        visit = frappe._dict(name='waiting-visit', stage_index=0, consultation_doctor='Doctor B',
            original_doctor='Doctor B', priority=0, creation='2026-10-19',
            stages=[frappe._dict(room='room-a', state='Waiting', stage='Doctor Consultation', queued_at='2026-10-19')])
        other_room = frappe._dict(name='other-visit', stage_index=0, consultation_doctor='Doctor A',
            stages=[frappe._dict(room='room-b', state='Waiting')])
        room = frappe._dict(name='room-a', purpose='Doctor Consultation')
        session = frappe._dict(name='session-a', practitioner='Doctor A')
        with patch.object(store, 'records', return_value=[other_room, visit]), \
             patch.object(api, '_get', return_value=visit), \
             patch.object(api, '_value', return_value=1), patch.object(api, '_save') as save:
            result = api._claim_next(self.clinic, room, session, required=True)
        self.assertEqual(visit.stages[0].state, 'Called')
        self.assertEqual(session.current_visit, visit.name)
        self.assertEqual(visit.consultation_doctor, 'Doctor A')
        self.assertEqual(visit.original_doctor, 'Doctor B')
        self.assertEqual(result['previous_consultation_doctor'], 'Doctor B')
        self.assertEqual(result['consultation_doctor'], 'Doctor A')
        self.assertEqual(other_room.stages[0].state, 'Waiting')
        save.assert_called_once_with(visit)

    def test_display_snapshot_uses_actual_waiting_and_completed_visits(self):
        visit = self.visit()
        snapshot = api.display_snapshot(self.clinic)
        self.assertEqual(snapshot['waiting_count'], 1)
        self.assertEqual(snapshot['served_today'], 0)
        self.assertEqual(snapshot['upcoming'][0]['token'], visit['token'])
        self.assertEqual(snapshot['upcoming'][0]['room'], '1')
        for number, doctor in [(1, None), (4, None), (6, 0)]:
            session = self.open_room(number, doctor)
            self.act(session, 'call_next')
            snapshot = api.display_snapshot(self.clinic)
            self.assertEqual(snapshot['waiting_count'], 0)
            self.assertEqual(len(snapshot['calls']), 1)
            self.act(session, 'start')
            self.act(session, 'complete')
            self.act(session, 'end')
        snapshot = api.display_snapshot(self.clinic)
        self.assertEqual(snapshot['served_today'], 1)
        self.assertEqual(snapshot['upcoming'], [])
        self.assertEqual(snapshot['calls'], [])
    def test_display_excludes_old_calls_until_recalled_today(self):
        visit = self.visit()
        session = self.open_room(1)
        yesterday = frappe.utils.add_days(frappe.utils.now_datetime(), -1)
        with patch.object(api, 'now_datetime', return_value=yesterday):
            self.act(session, 'call_next')
        self.assertEqual(api.display_snapshot(self.clinic)['calls'], [])
        self.act(session, 'recall')
        self.assertEqual(len(api.display_snapshot(self.clinic)['calls']), 1)

    def test_display_excludes_waiting_entries_from_previous_days(self):
        with patch.object(api, 'now_datetime', return_value=frappe.utils.add_days(frappe.utils.now_datetime(), -1)):
            self.visit()
        snapshot = api.display_snapshot(self.clinic)
        self.assertEqual(snapshot['waiting_count'], 0)
        self.assertEqual(snapshot['upcoming'], [])

    def test_display_lists_all_today_checkins_including_called_patients(self):
        visits = [self.visit() for _ in range(6)]
        session = self.open_room(1)
        self.act(session, 'call_next')
        snapshot = api.display_snapshot(self.clinic)
        self.assertEqual(snapshot['checked_in_count'], 6)
        self.assertEqual(len(snapshot['checked_in']), 6)
        self.assertEqual(snapshot['checked_in'][0]['status'], 'Called')
        self.assertEqual([row['token'] for row in snapshot['checked_in']], [v['token'] for v in visits])
