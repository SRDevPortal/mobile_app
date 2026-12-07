# Appointment Calendar

Open `/app/doctor-clinical` for the calendar, doctor filters, appointment list and appointment details.

## Booking sources and status

Patient Encounter records with `sr_encounter_type = Appointment` appear automatically, using `pe_appointment_date` and `pe_appointment_time` (encounter date/time are fallbacks). Mobile App Appointment records are also supported. Set their `patient_encounter` link when the integration creates a corresponding encounter; the encounter then becomes the canonical calendar entry without name/phone deduplication.

The workflow is Pending -> Approved -> Checked In. Pending and Approved can instead become Cancelled, with a mandatory reason. Checked In completes the appointment flow and is terminal; there are no consultation-start or checkout actions, waiting-time metrics, or consultation-time metrics.

Patient Encounter has a read-only **Appointment Status** field (`custom_appointment_status`) directly below Encounter Type, visible for Appointment encounters. Its options are Pending, Approved, Cancelled and Checked In. Calendar actions update it in the same transaction. Normal encounter saves derive it from the workflow, so changing that field through a form/API cannot bypass approval. Clinical encounter status and billing remain separate.

`Mobile Appointment Workflow` stores assignment, decisions, timestamps and audit history independently of Android booking payloads. Updates lock the source record, require its expected current status, use authenticated POST requests and enforce permissions server-side. Legacy Rejected states become Cancelled; In Consultation and Completed become Checked In. Existing audit records and timestamps are preserved; obsolete consultation transitions are omitted from the calendar details.

Linked Clinic Appointments follow Pending -> Draft, Approved -> Confirmed, Checked In -> Completed and Cancelled -> Cancelled. The clinic_appointments encounter-sync hook preserves this state on later encounter saves. Deploy both apps' changes together. No patient notifications or Android status updates are sent by these calendar actions.

## Staff access

Assign roles in User -> Roles, then sign out and back in:

| Role | Calendar and doctors | OPD portal |
| --- | --- | --- |
| Appointment Agent | All OPD/online appointments and all doctor profiles | Display access; add Receptionist for queue/setup/checkout |
| Appointment Manager (doctor role) | Own online appointments when the linked active practitioner accepts online appointments; own profile | When OPD is enabled: My OPD only, all enabled rooms across all enabled routes |
| Appointment Receptionist | Complete calendar, including all statuses | Queue, My OPD, OPD Setup and Check Out |

All three roles grant Patient Encounter and Display access. Encounter online records remain scoped to the doctor's own enabled online appointments for Appointment Manager alone. Roles combine additively: Agent or Receptionist widens calendar access. Settings requires **all three roles together**, checked in the UI and settings APIs. Administrator retains access. No role assignments or practitioner availability flags are changed by migration.

System Manager retains general administrative calendar/OPD access; the Settings rule above still applies to ordinary user accounts. Legacy doctor and online roles remain supported. New role permissions are installed by `setup_clinical_role_permissions` during migration, including the encounter and display grants; ownership hooks protect doctor records.

## Calendar and filtering

Search matches patient names/IDs, normalized mobile numbers (including country prefixes), doctor names/IDs, booking/encounter IDs, email and assigned agent within the displayed period and active filters. Only authorized records reach the browser.

The main doctor count matches the appointments displayed after date, search, doctor, channel and status filters, including Checked In bookings. A separate awaiting count includes only Pending and Approved; check-in reduces that count without hiding the appointment. The right-side appointment list covers the same displayed period and filters as the calendar; each entry includes its date.

Day/Week/Month keep the selected date as their anchor. The toolbar date picker and previous/next controls allow past/future navigation. The browser remembers date/view, custom range and time-scale zoom per user across hard refreshes, without caching appointment data. A first visit opens the current period. It no longer performs an automatic 62-day search or moves to another period.

The visible period loads progressively in sections of at most seven days, with the selected date first. A lightweight change-token check runs every 15 seconds while visible; only changed or incomplete sections are fetched. Unchanged calendar events stay in place. Same-range polls wait for an existing read, navigation cancels obsolete reads, and failures retain loaded records with a retry notice after the 45-second deadline. Opening an encounter and returning preserves the selection and scroll. Calendar blocks use a default 30-minute display duration. See CALENDAR_LAZY_LOADING.md for deployment and validation.

## Installation and verification

Run the normal site backup/migration process and clear cache. Migration synchronizes Mobile Appointment Workflow and Page roles, creates the calendar staff roles and Appointment Status custom field, normalizes legacy states, and backfills existing Appointment encounters and linked Clinic Appointments. FullCalendar and icons come from the installed Frappe version.

API: `mobile_app.api.appointment_calendar.get_calendar`, `get_appointment`, `update_appointment`.

## Google Meet on approval

Online approval creates a Google Calendar event with a Meet conference and saves the returned link before marking the appointment Approved. Doctors can approve their own online appointments; manager access remains unchanged. OPD approvals do not create meetings. Configuration, network or pending-conference errors leave the appointment Pending. Retries recover the same deterministic Google event, and existing valid Meet links are reused. No invitation emails are sent. Saving a pending encounter no longer creates a conference; updates to an existing event preserve its conference.

### Configure each Frappe site

As Administrator or a user with all three appointment roles, open **Doctor Clinical ? Settings ? Online consultations ? Configure online consultations**. Each Frappe site's `Online Consultation Settings` Single DocType stores its own account, OAuth client, meeting preferences and WhatsApp template. Client secrets and refresh tokens use Frappe encrypted password storage; the normal settings response never returns them. A separate System Manager-only POST action can reveal the Client Secret on request with a no-store response; refresh tokens are never returned. Doctors cannot access these settings.

1. Enter this site's public HTTPS URL and the Google account that should own its meetings.
2. In that account's Google Cloud project, enable Google Calendar API and Google Meet REST API. Configure the OAuth consent screen, create a Web application OAuth client and register the exact redirect URI displayed in the settings dialog. For a Testing OAuth app, add the intended Google account as a test user; use a suitable production OAuth configuration for ongoing operation.
3. Enter the Client ID and Client Secret, enable Google Meet, then click **Save and connect Google**. Sign in with the configured account and grant the requested permissions. **Check saved connection** verifies access to its primary calendar.
4. Select meeting access and duration. **OPEN** allows anyone holding the link to enter. **TRUSTED** may require guest admission by the organizer. The doctor still clicks Join video consultation; approval does not automatically join the doctor.
5. Set the WhatsApp account, approved template and language; enable sending only after Google is connected and the template is available in that account's chat catalog. Message values are derived from the selected template catalog automatically: three variables mean patient, doctor, link; five mean patient, doctor, date, time, link. There is no manual format switch or dummy-variable verification when saving settings.

Saving with a blank Client Secret preserves the existing secret. Changing the account, OAuth client/secret or public URL clears authorization and disables WhatsApp until reconnection. Disconnect removes this site's saved refresh token and disables WhatsApp; it does not delete existing meetings. Register a changed public URL's callback in Google Cloud before reconnecting.

Install/migrate runs `mobile_app.consultation_settings.migrate` once per site. No account details are imported from Google Settings, Google Calendar records or site_config. Fresh installations start disabled with blank Google account, public URL, Client ID, Client Secret, authorization and WhatsApp account/template. Administrators must configure each site explicitly. Subsequent migrations preserve explicitly saved settings. As soon as the settings DocType exists, unconfigured, disabled or disconnected settings never fall back to legacy credentials. Deploy both updated apps and run `bench --site <site> migrate` for each installation.

The authorization flow requests `calendar.events`, `calendar.calendars.readonly`, and `meetings.space.settings`, validates one-time state against the initiating user and current settings revision, checks the selected Google owner, and explicitly commits the GET callback. Other Google Calendar records retain the framework authorization flow. Approval verifies or updates the Meet space's configured access policy before saving the link; failures leave the appointment Pending.

On 2026-12-04 browser verification covered opening settings, saving credentials, Google consent and a successful live connection check. Earlier live testing verified Meet creation, retry reuse and OPEN access, then removed the temporary event without invitations. Actual doctor/patient joining and WhatsApp delivery were not exercised. Both three- and five-variable templates are supported.

Local configuration is entered explicitly through the settings screen, including Google account, public URL, OAuth credentials and consultation WhatsApp selection. No credentials are embedded in application source, imported automatically, or supplied as installation defaults. The Client Secret field displays masked characters when configured. Show saved secret reveals it only on explicit administrator action; hiding, saving or closing masks it again. The local SRIAAS setup was reauthorized and its connection verified at the user's request; this does not configure other installations.

## Consultation WhatsApp template

Create `online_consultation_approved` in Interakt, English (`en`), Utility category, with five body variables in this order. Use a body link, with no header variables or dynamic button:

```text
Hello {{1}}, your online consultation with Dr. {{2}} is confirmed.

Date: {{3}}
Time: {{4}} (IST)

Join your consultation here:
{{5}}

Please join at the scheduled time.
SRIAAS AYURVEDA
```

Variables: patient name; doctor name without Dr.; date (04 Dec 2026); time (12:30 PM); full Google Meet URL. Use synthetic samples for template submission. After provider approval, refresh templates for the WhatsApp channel and enable this template in the chat catalog. Select the account, template and language in Online Consultation Settings. The name above and SRIAAS signature are examples; each site can select its own approved template and branding. Keep sending disabled until Google authorization and template approval are complete. Appointment times follow the site time zone; adapt the template time-zone label accordingly.

Approval writes an Online Consultation Notification outbox record in the same transaction. A worker sends only after commit, validates the approved template through WhatsApp Hub, and records the message/provider IDs. One notification per appointment prevents repeat-click duplicates. The consultation card displays a three-step Queued / Sending / Sent timeline, with any confirmed Delivered/Read receipts reflected only in the actual status label. The sent timestamp comes from the linked Chat Message. Failed/Unknown/Skipped show explicit explanations. Copy copies the existing Meet link; Join opens it in a new tab. While open, it refreshes every two seconds for queued/sending and ten seconds for sent/delivered. Polling stops when closed, on navigation, or at a terminal message status; hidden tabs defer requests. Unchanged background detail refreshes restart polling, and transient status-fetch failures retry after five seconds. The active step is solid green; earlier steps are pale green. The permission-checked status endpoint reads recorded WhatsApp delivery receipts directly, so the display does not depend on the scheduler. Sent means provider acceptance, not confirmed delivery. Disabled setup or missing phone records Skipped. Cancellation or a changed meeting before dispatch suppresses the message. Workers fence attempted sends; unknown outcomes are not automatically retried. Resend explicitly requeues the existing Meet link for an approved online consultation. The assigned doctor or responsible manager/agent must have completion permission. Notification/source locks, an expected-attempt counter and queued/sending checks prevent concurrent or stale duplicate sends. Resends preserve cumulative attempt counts and audit the previous message. Unknown deliveries require review in WhatsApp Hub and cannot be resent here. There is no automatic resend or reschedule notification. The minute scheduler recovers queued dispatches and tracks delivery receipts.

`mobile_app.tests.test_online_meet` covers approval/link persistence, own-doctor access, denial of another doctor, Google failures, duplicate retries, asynchronous conference creation and preserving existing conferences. `mobile_app.tests.test_consultation_settings` covers site configuration, fresh-install defaults, migration, account changes, encrypted credential handling, administrator restrictions and OAuth persistence. Test HTTP responses are mocked; live connection checks are described above, and meeting admission still requires verification.

Eighteen backend tests in `mobile_app/tests/test_appointment_calendar.py` cover transitions, cancellation reasons, terminal/invalid/stale actions, staff permissions, source cancellation, legacy normalization, encounter field synchronization, deduplication and Clinic Appointment synchronization. Fixtures roll back. Normal-save verification also exercises Patient/Customer creation and encounter document hooks without persisting fixtures.

Chromium verified the read-only encounter field, simplified terminal details, approval/cancellation controls, doctor counts, encounter Back and reload. Prior browser coverage includes role restrictions, mobile/doctor search, date/view navigation, filters, delayed/failed requests and responsive layout. A live Android request and real Google Meet delivery were not exercised.

Local practitioner profiles were copied from dev on 2026-09-25 (9 active, 7 disabled). Synthetic September 25-26 appointments were retained for user testing; this change does not delete appointments. Their states and availability can change during manual testing.

## Calendar time scale

Day and Week views include minus/plus controls for 50%, 75%, 100%, 125%, 150% and 200% vertical zoom. Click the percentage to reset to 100%. Ctrl + mouse wheel over the time grid changes the scale around the pointer; ordinary wheel scrolling moves through the day. Buttons preserve the visible centre time where the start/end of the day allows it. Month view disables time-scale controls and retains the preference for the next Day/Week view. Appointment times, filters and counts are unchanged.

The calendar overrides Frappe's fixed slot-height style locally, rebuilds FullCalendar slot/event geometry, and uses fractional DOM measurements to prevent drift at 125%. Browser verification covers bounds/reset, event-time alignment, scroll anchoring, ordinary/Ctrl-wheel behavior, refresh/reload persistence, Month/Week transitions, encounter navigation and mobile controls.

## Appointment status marks

Every calendar block has a compact status symbol: a clock for Pending, one check for Approved, two checks for Checked In, and a cross for Cancelled. Doctor colors remain unchanged. The legend, daily schedule badges and detail badge use the same symbols with full status text. Calendar blocks expose the full status in hover titles and accessible names. Marks are also rendered in Month overflow popovers and remain separate from truncated patient names at smaller zoom levels.

## Date range selection

The Range button opens inclusive From/To controls with Apply range. Select 1-62 days, including across month boundaries. The range calendar uses a week-row grid with dates outside the selected range shaded; those dates have no fetched or displayed appointments. Doctor totals, search, status filters and the appointment list use the exact range. Previous/next shifts by the range length; Today returns to the current week. Day/Week/Month exits Range mode. The selection persists per user across refresh and encounter navigation. On small screens the range grid scrolls horizontally to keep cards readable.

Removed the duplicate Daily schedule heading/date picker and All/Online/Offline tabs from the right panel. Appointment mode remains visible in booking details. The panel now starts with status counters and lists appointments chronologically across the displayed period.

## Online consultation completion

Online appointments no longer offer Check In. The assigned doctor and authorized manager/agent can complete an Approved consultation directly; legacy Checked In online records can still complete. The API rejects online check-in, including requests from stale clients. OPD retains its check-in/token workflow.

Recording, Drive preservation, attendance-based completion and doctor Google-account mapping have been retired. The settings dialog contains Google Meet and WhatsApp configuration only. New Google authorizations request Calendar events, Calendar metadata and Meet access settings permissions. Existing authorization and appointment links are preserved.

The `remove_unused_consultation_recording` migration removes the retired scheduled job, settings fields and empty recording/session/account DocTypes. It stops if a different site has historical recording records or attachments, so those must be archived before upgrading. Local verification: 86 tests passed for Meet approval, settings, notifications and access; the live settings dialog and existing appointment drawer opened without retired controls. No patient messages or new Google meetings were created during verification.

## Automatic OPD day close

The OPD queue no longer shows an End day button. `mobile_app.opd_day_close.process_pending` runs each minute and closes active visits dated before the current Asia/Kolkata date as Withdrawn, preserving their stages and an automatic-close audit. Called/in-progress stages are released without marking treatment completed. Previous-day room sessions close unless they are serving a current-day patient. Today's visits and sessions remain intact. Repeated execution is idempotent, uses the same branch locks as queue operations, and catches up after downtime.

The date filter advances at midnight IST when displaying today's queue. Deliberately selected historical dates remain selected. The UI refreshes again after 70 seconds to pick up background closure even when realtime is disconnected. Token dates and default daily-queue dates use IST.

Normal installations register the minute job through scheduler hooks during migration. Where the full Frappe scheduler must remain disabled, run only this method from an OS cron entry once per minute. From the bench's `sites` directory, use the bench environment's Python:

```sh
/path/to/frappe-bench/env/bin/python -m frappe.utils.bench_helper frappe --site <site> execute mobile_app.opd_day_close.process_pending
```

Local setup on 2026-12-07: user crontab runs this command for `site1.local` every minute, guarded by `flock` at `config/opd_day_close.lock`; output goes to `logs/opd_day_close.log`. The full site scheduler remains disabled. The existing crontab was preserved and backed up under `~/.cache/opd-day-close/`. Do not enable unrelated site jobs solely for day close.

Validation: four targeted transaction/timezone tests passed, covering IST midnight, prior-day catch-up, retry idempotency, current-day protection and rollback. Browser simulation verified midnight date advancement, history-date preservation and removal of End day. The full OPD suite passed 59 of 60 tests; the existing new-walk-in test failed because this local site's configured Customer Group is a group node. No customer settings were changed. The dedicated cron executed successfully with zero errors.
