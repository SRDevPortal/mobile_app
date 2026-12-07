"""Close the previous OPD day automatically, using India Standard Time."""
from datetime import datetime
from zoneinfo import ZoneInfo

import frappe
from frappe.utils import get_datetime, get_system_timezone, now_datetime
from mobile_app import opd_store as store

TIMEZONE = 'Asia/Kolkata'


def india_today():
    return datetime.now(ZoneInfo(TIMEZONE)).date()


def india_date(value):
    stamp = get_datetime(value)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=ZoneInfo(get_system_timezone()))
    return stamp.astimezone(ZoneInfo(TIMEZONE)).date()


def close_previous_day(clinic):
    """Caller owns the transaction; serialize against all queue mutations."""
    from mobile_app.api.opd_queue import _save

    store.lock(clinic)
    previous = frappe.flags.in_opd_mutation
    frappe.flags.in_opd_mutation = True
    frappe.db.savepoint('opd_auto_close')
    try:
        today = india_today()
        stamp = now_datetime()
        reason = f'Automatic day close at midnight Asia/Kolkata; processing date {today}'
        closed, released, rooms = [], [], []
        for visit in store.records('Visit', {'clinic': clinic, 'status': 'Active', 'visit_date': ['<', str(today)]}):
            visit = store.Record('Visit', visit)
            stage = visit.stages[visit.stage_index]
            if stage.state in ('Called', 'In Progress'):
                released.append({'visit': visit.name, 'stage': stage.stage,
                                 'previous_state': stage.state, 'session': stage.session})
                stage.update(state='On Hold', released_at=stamp, release_reason=reason, session=None)
            visit.update(status='Withdrawn', closed_at=stamp, close_reason=reason)
            _save(visit)
            closed.append(visit.name)
        for session in store.records('Session', {'clinic': clinic}):
            # A room that has already taken a new-day patient must stay open.
            if session.current_visit and session.current_visit not in closed:
                continue
            started = session.get('started_at') or session.get('creation')
            if not started or india_date(started) >= today:
                if session.current_visit in closed:
                    session = store.Record('Session', session)
                    session.current_visit = None
                    _save(session)
                continue
            session = store.Record('Session', session)
            session.update(current_visit=None, status='Closed', ended_at=stamp)
            _save(session)
            rooms.append(session.name)
        result = {'date': str(today), 'closed_visits': closed, 'closed_rooms': rooms,
                  'released_patients': released}
        if closed or rooms:
            branch = store.get('Clinic', clinic)
            branch.event_sequence = int(branch.event_sequence or 0) + 1
            branch.save(ignore_permissions=True)
            store.Record('Event', {'clinic': clinic, 'sequence': branch.event_sequence,
                'actor': 'Administrator', 'operation': 'automatic_end_day',
                'request_key': frappe.generate_hash(length=40), 'reason': reason,
                'response_json': frappe.as_json(result),
                'details_json': frappe.as_json({'timezone': TIMEZONE, 'date': str(today)})}).insert(ignore_permissions=True)
            frappe.publish_realtime('opd_queue_changed', {'clinic': clinic, 'sequence': branch.event_sequence},
                                    room='all', after_commit=True)
        return result
    except Exception:
        frappe.db.rollback(save_point='opd_auto_close')
        raise
    finally:
        frappe.flags.in_opd_mutation = previous


def process_pending():
    """Minute cadence also catches up safely after downtime."""
    if not frappe.db.table_exists(store.STATE):
        return
    totals = {'branches': 0, 'closed_visits': 0, 'closed_rooms': 0, 'errors': 0}
    for clinic in store.records('Clinic', {'enabled': 1}):
        try:
            result = close_previous_day(clinic.name)
            frappe.db.commit()
            totals['branches'] += 1
            totals['closed_visits'] += len(result['closed_visits'])
            totals['closed_rooms'] += len(result['closed_rooms'])
        except Exception:
            frappe.db.rollback()
            totals['errors'] += 1
            frappe.log_error(title='Automatic OPD day close failed', message=frappe.get_traceback())
    return totals
