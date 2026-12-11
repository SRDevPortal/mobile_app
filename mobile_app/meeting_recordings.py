"""Per-site Meet recording and private Drive preservation."""
from datetime import datetime, timedelta, timezone
from functools import wraps
from urllib.parse import quote, urlparse
from zoneinfo import ZoneInfo
import re
import time
import uuid

import frappe
import requests
from frappe.utils import cint, now_datetime, get_system_timezone

from mobile_app import consultation_settings as settings_api
from mobile_app.google_meet import _get_access_token, GoogleCalendarAPIError, GoogleCalendarConfigError

DT = 'Online Consultation Meeting'
MEET = 'https://meet.googleapis.com/v2/'
DRIVE = 'https://www.googleapis.com/drive/v3/files'
READ_SCOPE = 'https://www.googleapis.com/auth/meetings.space.readonly'
SETTINGS_SCOPE = 'https://www.googleapis.com/auth/meetings.space.settings'
DRIVE_SCOPE = 'https://www.googleapis.com/auth/drive.metadata'
FILE_SCOPE = 'https://www.googleapis.com/auth/drive.file'


def _google_action(fn):
    @wraps(fn)
    def run(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (GoogleCalendarAPIError, GoogleCalendarConfigError) as exc:
            frappe.throw(str(exc))
        except requests.RequestException:
            frappe.throw('Google could not be reached. Check the connection and retry.')
    return run


def required_scopes(settings):
    # Minimum scopes for reading Meet artifacts and managing file metadata.
    # Moving Meet-created videos additionally requires authorization_scopes().
    scopes = {READ_SCOPE, SETTINGS_SCOPE, FILE_SCOPE, DRIVE_SCOPE}
    if cint(settings.get('doctor_google_join')):
        scopes.add('https://www.googleapis.com/auth/meetings.space.created')
    return scopes


def validate_settings(doc):
    doc.recording_grace_seconds = cint(doc.get('recording_grace_seconds')) or 120
    doc.recording_folder_id = (doc.get('recording_folder_id') or '').strip()
    if doc.recording_folder_id and not re.fullmatch(r'[A-Za-z0-9_-]{10,200}', doc.recording_folder_id):
        frappe.throw('Enter the Google Drive folder ID, not its full URL.')
    if not 30 <= doc.recording_grace_seconds <= 3600:
        frappe.throw('Recording completion wait must be between 30 and 3600 seconds.')
    if doc.get('recording_enabled') and not doc.enabled:
        frappe.throw('Enable Google Meet before enabling recording.')
    if doc.get('recording_auto_complete') and not doc.get('recording_enabled'):
        frappe.throw('Enable recording before automatic consultation completion.')


def authorization_scopes(settings):
    scopes = required_scopes(settings)
    if settings.get('recording_folder_id'):
        # Meet creates videos outside this app's drive.file grant. Moving those
        # videos requires Drive access granted by the organizer during OAuth.
        scopes.add('https://www.googleapis.com/auth/drive')
    return scopes


def _request(method, url, token, **kwargs):
    try:
        response = requests.request(method, url, headers={'Authorization': 'Bearer ' + token},
                                    timeout=25, **kwargs)
    except requests.RequestException:
        raise GoogleCalendarAPIError('Google could not be reached. Retry shortly.') from None
    if not response.ok:
        # Never echo raw responses that might contain patient details or credentials.
        reason = ''
        try:
            if any(item.get('reason') == 'appNotAuthorizedToFile' for item in response.json().get('error', {}).get('errors', [])):
                raise GoogleCalendarAPIError('Google has not granted this app permission to move this Meet recording. Reconnect Google with the Drive access required for the selected folder.')
            for detail in response.json().get('error', {}).get('details', []):
                if detail.get('reason') in ('FEATURE_UNAVAILABLE_TO_USER', 'ACCESS_TOKEN_SCOPE_INSUFFICIENT'):
                    reason = detail['reason']
        except (ValueError, AttributeError):
            pass
        if reason == 'FEATURE_UNAVAILABLE_TO_USER':
            raise GoogleCalendarAPIError('Google has not enabled automatic recording for this account (FEATURE_UNAVAILABLE_TO_USER). Check the subscription and Meet recording permissions.')
        if reason == 'ACCESS_TOKEN_SCOPE_INSUFFICIENT':
            raise GoogleCalendarAPIError('Reconnect Google and allow the recording and Drive permissions.')
        raise GoogleCalendarAPIError(f'Google recording request failed (HTTP {response.status_code}). Check account permissions and retry.')
    return response.json() if response.content else {}


def _token(settings):
    if not settings or not settings_api.connected(settings):
        raise GoogleCalendarAPIError('Connect this site’s Google account first.')
    if not required_scopes(settings).issubset(set((settings.authorized_scopes or '').split())):
        raise GoogleCalendarAPIError('Save and reconnect Google to grant recording and Drive permissions.')
    token = _get_access_token()
    owner = _request('GET', 'https://www.googleapis.com/calendar/v3/calendars/primary', token)
    if owner.get('id', '').lower() != settings.google_account:
        raise GoogleCalendarAPIError('The Google account primary email changed. Update the email in settings and reconnect Google.')
    return token


def _pages(url, key, token, params=None):
    params = dict(params or {}, pageSize=100)
    result, seen = [], set()
    while True:
        data = _request('GET', url, token, params=params)
        result.extend(data.get(key) or [])
        cursor = data.get('nextPageToken')
        if not cursor:
            return result
        if cursor in seen:
            raise GoogleCalendarAPIError('Google returned a repeated page. Retry synchronization.')
        seen.add(cursor)
        params['pageToken'] = cursor


def _space(link, token):
    parsed = urlparse(link or '')
    code = parsed.path.strip('/')
    if parsed.scheme != 'https' or parsed.netloc != 'meet.google.com' or not re.fullmatch(r'[a-z]+-[a-z]+-[a-z]+', code):
        raise GoogleCalendarAPIError('A valid Google Meet link is required.')
    space = _request('GET', MEET + 'spaces/' + code, token)
    if not re.fullmatch(r'spaces/[A-Za-z0-9_-]+', space.get('name', '')):
        raise GoogleCalendarAPIError('Google returned an invalid meeting space.')
    return space


def _enable(space, token):
    data = _request('PATCH', MEET + space, token,
        params={'updateMask': 'config.artifactConfig.recordingConfig.autoRecordingGeneration'},
        json={'config': {'artifactConfig': {'recordingConfig': {'autoRecordingGeneration': 'ON'}}}})
    if data.get('config', {}).get('artifactConfig', {}).get('recordingConfig', {}).get('autoRecordingGeneration') != 'ON':
        raise GoogleCalendarAPIError('Google did not confirm automatic recording. Approval remains pending.')


def _folder(folder, token):
    data = _request('GET', DRIVE + '/' + quote(folder, safe=''), token,
        params={'fields': 'id,name,mimeType,trashed,capabilities(canAddChildren)', 'supportsAllDrives': 'true'})
    if data.get('trashed'):
        raise GoogleCalendarAPIError('The selected recording folder is in Google Drive Trash. Restore it or select another folder in Online consultation settings.')
    if data.get('mimeType') != 'application/vnd.google-apps.folder':
        raise GoogleCalendarAPIError('The recording destination must be a Google Drive folder, not a file.')
    if not data.get('capabilities', {}).get('canAddChildren'):
        raise GoogleCalendarAPIError('Choose a Drive folder this Google account can add recordings to.')
    return data


@frappe.whitelist(methods=['POST'])
@_google_action
def create_recording_folder(expected_revision):
    """Create a private, site-specific destination; retries reuse the same folder."""
    import hashlib
    settings_api._admin()
    settings = settings_api.current()
    if settings_api.revision(settings) != expected_revision:
        frappe.throw('Settings changed. Reopen them before creating a folder.', frappe.TimestampMismatchError)
    token = _token(settings)
    if settings.recording_folder_id:
        return {'id': settings.recording_folder_id, 'name': _folder(settings.recording_folder_id, token)['name']}
    site_key = hashlib.sha256(frappe.local.site.encode()).hexdigest()
    rows = _pages(DRIVE, 'files', token, {'q': "trashed = false and mimeType = 'application/vnd.google-apps.folder' and appProperties has { key='mobile_app_site' and value='" + site_key + "' }",
                                       'fields': 'files(id,name),nextPageToken'})
    folder = rows[0] if rows else _request('POST', DRIVE, token,
        params={'fields': 'id,name'}, json={'name': 'Online appointment recordings - ' + frappe.local.site,
            'mimeType': 'application/vnd.google-apps.folder', 'appProperties': {'mobile_app_site': site_key}})
    # Drive file permission is deliberately unchanged; never create public links.
    return {'id': folder['id'], 'name': folder['name']}


def prepare_recording(doc, link):
    settings = settings_api.current()
    if not settings or not cint(settings.get('recording_enabled')):
        return
    from mobile_app.api import appointment_calendar as calendar
    try:
        token = _token(settings)
        if settings.recording_folder_id:
            _folder(settings.recording_folder_id, token)
        space = _space(link, token)['name']
        _enable(space, token)
    except (GoogleCalendarAPIError, GoogleCalendarConfigError) as exc:
        frappe.throw(str(exc))
    name = calendar._key(doc.doctype, doc.name)
    existing = frappe.db.exists(DT, name)
    meeting = frappe.get_doc(DT, name) if existing else frappe.new_doc(DT)
    if existing and (meeting.space_name != space or meeting.google_account != settings.google_account):
        frappe.throw('This appointment already has recording history for another meeting or account.')
    meeting.update({'name': name, 'appointment_key': name, 'reference_doctype': doc.doctype, 'reference_name': doc.name,
        'google_account': settings.google_account, 'client_id': settings.client_id,
        'space_name': space, 'meet_link': link,
        'folder_id': settings.recording_folder_id, 'auto_complete': settings.recording_auto_complete,
        'grace_seconds': cint(settings.recording_grace_seconds) or 120,
        'next_sync_at': now_datetime(), 'last_error': ''})
    if not existing:
        meeting.tracking_since = datetime.now(timezone.utc).isoformat()
        meeting.sync_until = now_datetime() + timedelta(days=30)
        meeting.status = 'Waiting for meeting'
        meeting.recordings = '[]'
    meeting.save(ignore_permissions=True)


@frappe.whitelist(methods=['POST'])
@_google_action
def test_capability():
    """Create one empty calendar event without invites; delete it in finally."""
    settings_api._admin()
    settings = settings_api.current()
    token = _token(settings)
    if settings.recording_folder_id:
        _folder(settings.recording_folder_id, token)
    event_id = uuid.uuid4().hex
    base = 'https://www.googleapis.com/calendar/v3/calendars/primary/events'
    start = datetime.now(timezone.utc) + timedelta(days=1)
    created = False
    try:
        payload = {'id': event_id, 'summary': 'Mobile App recording capability test (empty)',
            'start': {'dateTime': start.isoformat()}, 'end': {'dateTime': (start + timedelta(minutes=5)).isoformat()},
            'conferenceData': {'createRequest': {'requestId': event_id, 'conferenceSolutionKey': {'type': 'hangoutsMeet'}}}}
        created = True  # A timed-out create may still have reached Google.
        data = _request('POST', base, token, params={'conferenceDataVersion': 1, 'sendUpdates': 'none'}, json=payload)
        for attempt in range(5):
            if data.get('hangoutLink'):
                break
            time.sleep(0.5)
            data = _request('GET', base + '/' + event_id, token)
        space = _space(data.get('hangoutLink'), token)['name']
        _enable(space, token)
        return {'available': True, 'account': settings.google_account,
                'message': 'Google accepted automatic recording. The doctor must confirm their Google account using Start meeting and join as co-host, or the connected clinic host must join on web.'}
    finally:
        if created:
            response = requests.delete(base + '/' + event_id, headers={'Authorization': 'Bearer ' + token},
                                       params={'sendUpdates': 'none'}, timeout=25)
            if response.status_code not in (204, 404, 410):
                frappe.throw('The empty capability-test event could not be removed. Delete it from the connected Google Calendar.')


def _canonical(doc):
    from mobile_app.api import appointment_calendar as calendar
    if doc.doctype == 'Mobile App Appointment' and doc.get('patient_encounter'):
        return calendar._source('Patient Encounter', doc.patient_encounter)
    return doc


def summary(doc):
    if not frappe.db.table_exists(DT):
        return None
    from mobile_app.api import appointment_calendar as calendar
    target = _canonical(doc)
    if target is not doc and not calendar._can_read(target, calendar._workflow(target.doctype, target.name), calendar._context()):
        return None
    row = frappe.db.get_value(DT, calendar._key(target.doctype, target.name),
        ['name', 'status', 'last_error', 'last_sync_at', 'recordings', 'auto_completed'], as_dict=True)
    if not row:
        return None
    return {'status': row.status, 'last_error': row.last_error, 'last_sync_at': row.last_sync_at,
            'meeting_ended': row.status in ('Recording processing', 'Recording saved', 'Waiting for Google recording', 'Recording missing'),
            'auto_completed': bool(row.auto_completed), 'recordings': frappe.parse_json(row.recordings or '[]')}


@frappe.whitelist(methods=['POST'])
def refresh_recording(doctype, name):
    from mobile_app.api import appointment_calendar as calendar
    context = calendar._context()
    doc = calendar._source(doctype, name)
    target = _canonical(doc)
    for source in (doc, target):
        if not calendar._can_read(source, calendar._workflow(source.doctype, source.name), context):
            frappe.throw('You cannot access this appointment’s recording.', frappe.PermissionError)
    key = calendar._key(target.doctype, target.name)
    if frappe.db.exists(DT, key):
        sync_one(key)
    return summary(doc)


def _stamp(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00')) if value else None


def participants_overlapped(conference, token):
    people = _pages(MEET + conference + '/participants', 'participants', token)
    intervals = []
    for person in people:
        name = person.get('name', '')
        if not re.fullmatch(re.escape(conference) + r'/participants/[A-Za-z0-9_-]+', name):
            raise GoogleCalendarAPIError('Invalid Google participant resource.')
        sessions = _pages(MEET + name + '/participantSessions', 'participantSessions', token)
        for session in sessions:
            start, end = _stamp(session.get('startTime')), _stamp(session.get('endTime'))
            if start and end and end > start:
                intervals.append((name, start, end))
    return any(a != b and max(start_a, start_b) < min(end_a, end_b)
               for a, start_a, end_a in intervals for b, start_b, end_b in intervals)


def _missing_cohost_reason(meeting, doc, conference, space, token):
    """Only diagnose absent verified identities, never infer email from display names."""
    from mobile_app.api import appointment_calendar as calendar
    if (space.get('config', {}).get('artifactConfig', {}).get('recordingConfig', {})
            .get('autoRecordingGeneration') != 'ON'):
        return ''
    email, subject, verified_at = (meeting.doctor_google_email, meeting.doctor_google_subject,
                                   meeting.doctor_confirmed_at)
    if not (email and subject and verified_at):
        practitioner = calendar._doctor(doc)[0]
        account = frappe.db.get_value('Online Consultation Doctor Account',
            {'practitioner': practitioner}, ['google_email', 'verified_subject', 'verified_at'], as_dict=True)
        if not account:
            return ''
        email, subject, verified_at = account.google_email, account.verified_subject, account.verified_at
    if not (email and subject and verified_at):
        return ''
    verified = frappe.utils.get_datetime(verified_at).replace(tzinfo=ZoneInfo(get_system_timezone()))
    if verified > _stamp(conference.get('startTime')):
        return ''
    members = _pages(MEET + meeting.space_name + '/members', 'members', token)
    if not any(member.get('role') == 'COHOST' and member.get('email', '').lower() == email.lower()
               and member.get('name', '').rsplit('/', 1)[-1] == subject for member in members):
        return ''
    people = _pages(MEET + conference['name'] + '/participants', 'participants', token)
    identities = [(person.get('signedinUser') or {}).get('user', '') for person in people]
    # Anonymous/phone participants cannot be matched conclusively.
    if len(set(identities)) < 2 or any(not re.fullmatch(r'users/[0-9]+', value) for value in identities):
        return ''
    if 'users/' + subject in identities:
        return ''
    return (f'Google has not reported a recording for this ended meeting. The verified doctor co-host '
            f'account ({email}) did not join; the participants joined with different Google accounts. '
            'Automatic recording requires a host or co-host to join on the web. '
            'Join future consultations using the verified Google account.')



def _recording_filename(doc, recording):
    """Use the linked encounter's identity, never the Meet code or doctor name."""
    encounter = _canonical(doc)
    patient_name = encounter.get('patient_name')
    if not patient_name and encounter.get('patient'):
        patient_name = frappe.db.get_value('Patient', encounter.patient, 'patient_name') or encounter.patient
    def clean(value):
        return re.sub(r'\s+', ' ', re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|]', ' ', str(value or ''))).strip(' .')
    label = clean(patient_name)[:120] or 'Patient'
    reference = clean(encounter.name)[:140]
    # Different recording segments of the same encounter remain distinguishable.
    started = _stamp(recording.get('startTime'))
    suffix = (' - ' + started.astimezone(ZoneInfo(get_system_timezone())).strftime('%Y-%m-%d %H-%M-%S')) if started else ''
    return f'{label} - {reference}{suffix}.mp4'


def _preserve(recording, folder, token, filename=None):
    file_id = (recording.get('driveDestination') or {}).get('file')
    if not re.fullmatch(r'[A-Za-z0-9_-]+', file_id or ''):
        raise GoogleCalendarAPIError('Google has not returned the recording file yet.')
    url = DRIVE + '/' + file_id
    data = _request('GET', url, token, params={'fields': 'id,name,parents,trashed', 'supportsAllDrives': 'true'})
    if data.get('trashed'):
        raise GoogleCalendarAPIError('The recording is in Google Drive Trash. Restore it to access the video.')
    result = {'resource': recording['name'], 'url': 'https://drive.google.com/file/d/' + file_id + '/view',
              'start_time': recording.get('startTime'), 'end_time': recording.get('endTime'), 'format': 'MP4'}
    if data.get('name'):
        result['filename'] = data['name']
    # A generated, accessible video remains available even if organizing it fails.
    # Retry the move/rename separately without hiding the original Drive link.
    try:
        if folder:
            _folder(folder, token)
        parents = data.get('parents') or []
        params = {'fields': 'id,name,parents', 'supportsAllDrives': 'true'}
        changes = {'name': filename} if filename and data.get('name') != filename else {}
        if folder and folder not in parents:
            params['addParents'] = folder
            if parents:
                params['removeParents'] = ','.join(parents)
        if changes or 'addParents' in params:
            updated = _request('PATCH', url, token, params=params, json=changes)
            if filename and updated.get('name') != filename:
                raise GoogleCalendarAPIError('Google has not confirmed the recording filename. Synchronization will retry.')
        if filename:
            result['filename'] = filename
    except (GoogleCalendarAPIError, GoogleCalendarConfigError) as exc:
        result['preservation_pending'] = True
        result['preservation_error'] = 'Video is saved in Google Drive, but moving or renaming it is pending. ' + str(exc)
    return result


def _saved_consultation(conferences, recorded_conferences, conference_recordings, token):
    """Ignore ended empty/solo reopenings after a saved consultation."""
    for conference in sorted(conferences, key=lambda row: _stamp(row['startTime']), reverse=True):
        if not conference.get('endTime'):
            return None
        resource = conference['name']
        if resource in recorded_conferences:
            return conference
        # A later recording must finish saving before completion is possible.
        if conference_recordings.get(resource):
            return None
        people = _pages(MEET + resource + '/participants', 'participants', token)
        names = set()
        for person in people:
            name = person.get('name', '')
            if not re.fullmatch(re.escape(resource) + r'/participants/[A-Za-z0-9_-]+', name):
                raise GoogleCalendarAPIError('Invalid Google participant resource.')
            names.add(name)
        if len(names) > 1:
            return None
    return None


def _complete(meeting, doc, missing_reason=None):
    from mobile_app.api import appointment_calendar as calendar
    state = calendar._workflow(doc.doctype, doc.name)
    if not state or calendar._status(doc, state) not in ('Approved', 'Checked In'):
        return
    # Operational status only; never submit clinical records or billing.
    state = frappe.get_doc(calendar.WORKFLOW, state.name)
    state.workflow_status = 'Completed'
    state.checked_out_at = now_datetime()
    state.completed_by = 'Administrator'
    state.save(ignore_permissions=True)
    calendar._sync_encounter_status(doc, 'Completed')
    message = ('Automatically completed after Google confirmed the conference ended and two distinct participants overlapped. '
               + missing_reason if missing_reason else
               'Automatically completed after Google confirmed the conference ended, its recordings were saved to the configured destination, and two distinct participants overlapped. Participant identities were not verified as doctor and patient.')
    state.add_comment('Comment', text=frappe.utils.escape_html(message))
    meeting.auto_completed = 1


def sync_one(name):
    from mobile_app.api import appointment_calendar as calendar
    settings = settings_api.current()
    if not settings or not settings.get('recording_enabled') or not settings_api.connected(settings):
        return
    reference = frappe.db.get_value(DT, name, ['reference_doctype', 'reference_name'], as_dict=True)
    if not reference:
        return
    # Same source-first lock order as approval and manual completion.
    doc = calendar._source(reference.reference_doctype, reference.reference_name, lock=True)
    frappe.db.get_value(DT, name, 'name', for_update=True)
    meeting = frappe.get_doc(DT, name)
    now = now_datetime()
    if meeting.next_sync_at and meeting.next_sync_at > now:
        return
    meeting.next_sync_at = now + timedelta(minutes=2)
    try:
        if meeting.google_account != settings.google_account or meeting.client_id != settings.client_id:
            raise GoogleCalendarAPIError('Recording belongs to a different Google connection. Reconnect its original account to synchronize.')
        if not calendar._is_online(doc) or doc.get('google_meet_link') != meeting.meet_link:
            raise GoogleCalendarAPIError('The appointment meeting changed. Recording synchronization paused.')
        token = _token(settings)
        config = dict(settings.as_dict(), recording_folder_id=meeting.folder_id)
        if not required_scopes(config).issubset(set((settings.authorized_scopes or '').split())):
            raise GoogleCalendarAPIError('Reconnect Google to authorize this recording’s Drive destination.')
        space = _space(meeting.meet_link, token)
        conferences = _pages(MEET + 'conferenceRecords', 'conferenceRecords', token,
            {'filter': f'space.name = "{meeting.space_name}" AND start_time >= "{meeting.tracking_since}"'})
        saved = {r['resource']: r for r in frappe.parse_json(meeting.recordings or '[]')}
        active_resource = (space.get('activeConference') or {}).get('conferenceRecord')
        pending, active = False, bool(space.get('activeConference'))
        recording_active = False
        recorded_conferences = set()
        missing_reason = ''
        conference_recordings = {}
        for conference in conferences:
            resource = conference.get('name', '')
            if not re.fullmatch(r'conferenceRecords/[A-Za-z0-9_-]+', resource):
                raise GoogleCalendarAPIError('Invalid Google conference resource.')
            if not conference.get('endTime'):
                active = True
            recordings = _pages(MEET + resource + '/recordings', 'recordings', token)
            conference_recordings[resource] = recordings
            for recording in recordings:
                # An enabled setting or an older recording does not prove that
                # the current call is being recorded.
                current_call = (resource == active_resource if active_resource
                                else not conference.get('endTime'))
                if current_call and recording.get('state') == 'STARTED':
                    recording_active = True
                if recording.get('state') == 'FILE_GENERATED':
                    filename = _recording_filename(doc, recording)
                    if (saved.get(recording['name'], {}).get('filename') != filename
                            or saved.get(recording['name'], {}).get('preservation_pending')):
                        saved[recording['name']] = _preserve(recording, meeting.folder_id, token, filename=filename)
                else:
                    pending = True
            if recordings and all(
                    item.get('state') == 'FILE_GENERATED'
                    and saved.get(item.get('name'))
                    and not saved[item['name']].get('preservation_pending')
                    for item in recordings):
                recorded_conferences.add(resource)
        meeting.recordings = frappe.as_json(list(saved.values()))
        meeting.status = ('Recording' if active and recording_active
                          else 'Recording not started' if active else 'Recording processing' if pending
                          else 'Recording saved' if saved else 'Waiting for Google recording' if conferences
                          else 'Waiting for meeting')
        if conferences and not active:
            latest = max(conferences, key=lambda row: _stamp(row['startTime']))
            ended = _stamp(latest.get('endTime'))
            settled = ended and (datetime.now(timezone.utc) - ended).total_seconds() >= meeting.grace_seconds
            if settled and not saved and not pending and not conference_recordings[latest['name']]:
                missing_reason = _missing_cohost_reason(meeting, doc, latest, space, token)
                if missing_reason:
                    meeting.status = 'Recording missing'
            completion_call = latest if missing_reason or latest['name'] in recorded_conferences else None
            if (settled and not pending and meeting.auto_complete
                    and settings.recording_auto_complete and not meeting.auto_completed):
                if completion_call is None and recorded_conferences:
                    completion_call = _saved_consultation(conferences, recorded_conferences, conference_recordings, token)
                if completion_call and participants_overlapped(completion_call['name'], token):
                    if _space(meeting.meet_link, token).get('activeConference'):
                        meeting.status = 'Meeting in progress'
                        missing_reason = ''
                    elif missing_reason:
                        _complete(meeting, doc, missing_reason=missing_reason)
                    else:
                        _complete(meeting, doc)
        if now > meeting.sync_until:
            meeting.next_sync_at = now + timedelta(days=3650)
            if not saved and not missing_reason:
                meeting.status = 'No recording found'
        meeting.last_sync_at = now
        meeting.last_error = missing_reason or '\n'.join(dict.fromkeys(
            item['preservation_error'] for item in saved.values() if item.get('preservation_error')))
    except (GoogleCalendarAPIError, GoogleCalendarConfigError, requests.RequestException) as exc:
        meeting.last_error = str(exc) if isinstance(exc, (GoogleCalendarAPIError, GoogleCalendarConfigError)) else 'Google could not be reached. Synchronization will retry.'
    meeting.save(ignore_permissions=True)


def process_pending():
    """Run via scheduler or dedicated runner when the site scheduler is disabled."""
    frappe.cache.set_value('mobile_app_recording_sync_last_run', str(now_datetime()), expires_in_sec=600)
    settings = settings_api.current()
    if not settings or not settings.get('recording_enabled') or not settings_api.connected(settings) or not frappe.db.table_exists(DT):
        return
    for row in frappe.get_all(DT, filters={'next_sync_at': ['<=', now_datetime()]}, pluck='name',
                             order_by='next_sync_at asc', limit_page_length=20):
        try:
            sync_one(row)
            frappe.db.commit()
        except Exception:
            frappe.db.rollback()
            frappe.log_error('A consultation recording sync failed. Retry from its appointment.', 'Consultation recording sync')
