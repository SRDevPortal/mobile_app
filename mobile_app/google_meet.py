"""Site-scoped Google Calendar/Meet integration owned by Mobile App."""
from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import time
from urllib.parse import quote, urlparse

import frappe
import requests
from frappe.utils import get_system_timezone, getdate, get_time

TOKEN_URL = "https://oauth2.googleapis.com/token"
CALENDAR_API_BASE = "https://www.googleapis.com/calendar/v3"


class GoogleCalendarConfigError(Exception):
    """The site's consultation account is not configured or authorized."""


class GoogleCalendarAPIError(Exception):
    """Google could not complete the consultation request."""


def _consultation_settings():
    from mobile_app.consultation_settings import current
    settings = current()
    if settings is None:
        raise GoogleCalendarConfigError('Run Mobile App migration and configure Online Consultation Settings.')
    return settings


def _get_conf_value(*keys, default=None):
    # Never inherit another app's site_config credentials or account defaults.
    mapping = {'google_calendar_id': 'google_account',
               'google_meet_access_type': 'access_type',
               'google_calendar_meet_duration_minutes': 'duration_minutes'}
    for key in keys:
        if key in mapping:
            return _consultation_settings().get(mapping[key]) or default
    return default


def _get_access_token() -> str:
    settings = _consultation_settings()
    if (not settings.enabled or settings.authorized_account != settings.google_account
            or settings.authorized_client_id != settings.client_id):
        raise GoogleCalendarConfigError('Connect Google in Online Consultation Settings for this site.')
    client_id = settings.client_id
    client_secret = settings.get_password('client_secret', raise_exception=False)
    refresh_token = settings.get_password('refresh_token', raise_exception=False)
    if not all((client_id, client_secret, refresh_token)):
        raise GoogleCalendarConfigError('Google authorization is required for this site.')
    response = requests.post(TOKEN_URL, data={
        'client_id': client_id, 'client_secret': client_secret,
        'refresh_token': refresh_token, 'grant_type': 'refresh_token',
    }, timeout=30)
    if not response.ok:
        raise GoogleCalendarAPIError(f'Google token request failed ({response.status_code}).')
    access_token = response.json().get('access_token')
    if not access_token:
        raise GoogleCalendarAPIError('Google token response did not include an access_token.')
    return access_token


def _build_event_payload(encounter) -> dict:
    appointment_date = getattr(encounter, "pe_appointment_date", None) or getattr(
        encounter, "encounter_date", None
    )
    appointment_time = getattr(encounter, "pe_appointment_time", None) or getattr(
        encounter, "appointment_time", None
    )

    if not appointment_date or not appointment_time:
        raise GoogleCalendarConfigError(
            "Appointment date and time are required before generating a Google Meet link."
        )

    timezone = _get_conf_value(
        "google_calendar_timezone",
        "google_meet_timezone",
        default=get_system_timezone(),
    )
    duration_minutes = int(
        _get_conf_value("google_calendar_meet_duration_minutes", default=30) or 30
    )

    start_at = datetime.combine(getdate(appointment_date), get_time(appointment_time))
    end_at = start_at + timedelta(minutes=duration_minutes)

    patient_label = getattr(encounter, "patient_name", None) or getattr(encounter, "patient", None)
    practitioner_label = getattr(encounter, "pe_practitioner", None) or getattr(
        encounter, "practitioner", None
    )

    description_lines = [
        f"Patient Encounter: {encounter.name}",
        f"Patient: {patient_label or 'Unknown Patient'}",
    ]
    if practitioner_label:
        description_lines.append(f"Practitioner: {practitioner_label}")

    return {
        "summary": f"Online Appointment - {patient_label or encounter.name}",
        "description": "\n".join(description_lines),
        "start": {"dateTime": start_at.isoformat(), "timeZone": timezone},
        "end": {"dateTime": end_at.isoformat(), "timeZone": timezone},
        "conferenceData": {
            "createRequest": {
                "requestId": frappe.generate_hash(length=16),
                "conferenceSolutionKey": {"type": "hangoutsMeet"},
            }
        },
        "extendedProperties": {
            "private": {
                "patient_encounter": encounter.name,
            }
        },
    }

def _extract_meet_link(payload: dict) -> str | None:
    if payload.get("hangoutLink"):
        return payload["hangoutLink"]

    conference_data = payload.get("conferenceData") or {}
    for entry in conference_data.get("entryPoints") or []:
        if entry.get("entryPointType") == "video" and entry.get("uri"):
            return entry["uri"]

    return None

def _calendar_url(calendar_id: str, event_id: str | None = None) -> str:
    encoded_calendar_id = quote(calendar_id, safe="")
    if event_id:
        return f"{CALENDAR_API_BASE}/calendars/{encoded_calendar_id}/events/{quote(event_id, safe='')}"
    return f"{CALENDAR_API_BASE}/calendars/{encoded_calendar_id}/events"

def update_meet_event(encounter, event_id: str) -> dict:
    token = _get_access_token()
    calendar_id = _get_conf_value("google_calendar_id", default="primary")

    payload = _build_event_payload(encounter)
    # Rescheduling or saving notes must not replace the approved meeting.
    payload.pop('conferenceData', None)
    response = requests.patch(
        _calendar_url(calendar_id, event_id=event_id),
        params={"conferenceDataVersion": 1, "sendUpdates": "none"},
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=30,
    )

    if not response.ok:
        raise GoogleCalendarAPIError(
            f"Google event update failed ({response.status_code}): {response.text}"
        )

    payload = response.json()
    return {
        "event_id": payload.get("id") or event_id,
        "meet_link": _extract_meet_link(payload),
    }

def _event_id(encounter):
    identity = f'{frappe.local.site}:{encounter.doctype}:{encounter.name}'
    return encounter.get('google_calendar_event_id') or hashlib.sha256(identity.encode()).hexdigest()


def _attach_recording_space(payload, url, token, calendar_id, event_id):
    """Attach an API-created Meet space; Calendar-created rooms lose API co-hosts.

    Keep the Calendar reservation and pending room across approval retries. Never
    replace an existing conference, which may already have been sent to a patient.
    """
    from mobile_app import meeting_recordings as recordings
    identity = f'{frappe.local.site}:{calendar_id}:{event_id}'
    key = 'consultation_pending_space:' + hashlib.sha256(identity.encode()).hexdigest()
    with frappe.cache.lock(key + ':lock', timeout=120, blocking_timeout=5):
        # Another approval, or a timed-out PATCH, may already have attached it.
        payload = recordings._request('GET', url, token)
        if payload.get('status') == 'cancelled':
            raise GoogleCalendarAPIError('The Google Calendar event was cancelled.')
        if _extract_meet_link(payload):
            frappe.cache.delete_value(key)
            return payload
        if payload.get('conferenceData'):
            raise GoogleCalendarAPIError('Google is preparing an existing conference. Retry approval shortly.')
        space = frappe.cache.get_value(key)
        if not space:
            access = _get_conf_value('google_meet_access_type', default='OPEN')
            space = recordings._request('POST', recordings.MEET + 'spaces', token,
                json={'config': {'accessType': access}})
            # Space creation has no idempotency key. Retain a known response if
            # Calendar attachment fails; an unknown timed-out creation is unshared.
            frappe.cache.set_value(key, space, expires_in_sec=86400)
        link = space.get('meetingUri', '')
        parsed = urlparse(link)
        import re
        if (parsed.scheme != 'https' or parsed.netloc != 'meet.google.com'
                or not re.fullmatch(r'/[a-z]+-[a-z]+-[a-z]+', parsed.path)
                or not re.fullmatch(r'spaces/[A-Za-z0-9_-]+', space.get('name', ''))):
            raise GoogleCalendarAPIError('Google returned an invalid meeting space.')
        private = dict((payload.get('extendedProperties') or {}).get('private') or {})
        private['mobile_app_meet_provisioner'] = 'meet-api-v1'
        payload = recordings._request('PATCH', url, token,
            params={'conferenceDataVersion': 1, 'sendUpdates': 'none'},
            json={'conferenceData': {
                'conferenceId': parsed.path.strip('/'),
                'conferenceSolution': {'key': {'type': 'hangoutsMeet'}},
                'entryPoints': [{'entryPointType': 'video', 'uri': link}]},
                'extendedProperties': {'private': private}})
        if _extract_meet_link(payload) != link:
            raise GoogleCalendarAPIError('Google has not confirmed the Calendar meeting link. Retry approval.')
        frappe.cache.delete_value(key)
        return payload


def ensure_meet_event(encounter, *, managed_recording=False) -> dict:
    """Create once on approval, recovering an event if a prior request timed out."""
    token = _get_access_token()
    calendar_id = _get_conf_value('google_calendar_id', default='primary')
    event_id = _event_id(encounter)
    headers = {'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'}
    url = _calendar_url(calendar_id, event_id)
    response = requests.get(url, headers=headers, timeout=15)
    if response.status_code == 404:
        payload = _build_event_payload(encounter)
        payload['id'] = event_id
        if managed_recording:
            # Reserve the event first, then attach a Meet API room. Live tests
            # confirmed external co-host recording only with this creation path.
            payload.pop('conferenceData', None)
        else:
            payload['conferenceData']['createRequest']['requestId'] = event_id
        response = requests.post(_calendar_url(calendar_id), headers=headers,
            params={'conferenceDataVersion': 1, 'sendUpdates': 'none'}, json=payload, timeout=15)
        if response.status_code == 409:
            response = requests.get(url, headers=headers, timeout=15)
    if not response.ok:
        raise GoogleCalendarAPIError(f'Google meeting request failed ({response.status_code}).')
    payload = response.json()
    if payload.get('status') == 'cancelled':
        raise GoogleCalendarAPIError('The Google Calendar event was cancelled.')
    if managed_recording and not _extract_meet_link(payload) and not payload.get('conferenceData'):
        payload = _attach_recording_space(payload, url, token, calendar_id, event_id)
    if not _extract_meet_link(payload) and not payload.get('conferenceData'):
        response = requests.patch(url, headers=headers,
            params={'conferenceDataVersion': 1, 'sendUpdates': 'none'},
            json={'conferenceData': {'createRequest': {'requestId': event_id,
                'conferenceSolutionKey': {'type': 'hangoutsMeet'}}}}, timeout=15)
        if not response.ok:
            raise GoogleCalendarAPIError(f'Google conference request failed ({response.status_code}).')
        payload = response.json()
    for attempt in range(4):
        link = _extract_meet_link(payload)
        if link:
            return {'event_id': payload.get('id') or event_id, 'meet_link': link}
        status = ((payload.get('conferenceData') or {}).get('createRequest') or {}).get('status') or {}
        if status.get('statusCode') == 'failure':
            raise GoogleCalendarAPIError('Google could not create this conference.')
        if attempt == 3:
            break
        time.sleep(0.5)
        response = requests.get(url, headers=headers, timeout=15)
        if not response.ok:
            raise GoogleCalendarAPIError(f'Google conference lookup failed ({response.status_code}).')
        payload = response.json()
    raise GoogleCalendarAPIError('Google is still preparing the meeting. Retry approval shortly.')

def configure_meeting_access(link):
    """Verify direct entry before an approved link is shared with the patient."""
    access_type = _get_conf_value('google_meet_access_type')
    if access_type not in ('OPEN','TRUSTED'):
        return
    url = urlparse(link or '')
    code = url.path.strip('/')
    if url.scheme != 'https' or url.netloc != 'meet.google.com' or not code or '/' in code:
        raise GoogleCalendarAPIError('Invalid Google Meet link.')
    headers = {'Authorization': f'Bearer {_get_access_token()}'}
    base = 'https://meet.googleapis.com/v2/'
    response = requests.get(base + 'spaces/' + quote(code, safe=''), headers=headers, timeout=15)
    if not response.ok:
        raise GoogleCalendarAPIError('Google Meet access settings could not be read. Authorize the Meet settings scope.')
    space = response.json()
    name = space.get('name') or ''
    if not name.startswith('spaces/') or name.count('/') != 1:
        raise GoogleCalendarAPIError('Google returned an invalid meeting space.')
    if (space.get('config') or {}).get('accessType') == access_type:
        return
    response = requests.patch(base + name, headers=headers,
        params={'updateMask': 'config.accessType'},
        json={'config': {'accessType': access_type}}, timeout=15)
    if not response.ok or (response.json().get('config') or {}).get('accessType') != access_type:
        raise GoogleCalendarAPIError('Google could not enable direct entry to this meeting.')
