### MobileApp

Mobile app data storage

### Installation

You can install this app using the [bench](https://github.com/frappe/bench) CLI:

```bash
cd $PATH_TO_YOUR_BENCH
bench get-app $URL_OF_THIS_REPO --branch develop
bench install-app mobile_app
```

If an earlier installation stopped with `Module mobileapp not found` or a missing
`Mobile Appointment Workflow` table, deploy the corrected code and take a site
backup first. Check `bench --site <site> list-apps`: if `mobile_app` is already
listed, run `bench --site <site> migrate` to finish schema synchronization and
setup. Otherwise run `bench --site <site> install-app mobile_app`. Do not uninstall
an existing app or drop its tables to retry setup. Finish deployment with
`bench build --app mobile_app`, clear the site's cache, and restart the web and
worker processes using the hosting environment's normal deployment procedure.

### AI chat integration

AI chat is served by `wa_chat_hub.api.mobile_app`. Every channel with Channel Type
`Mobile App` uses the authenticated account and selected profile, without phone
or country-code matching. Deploy the matching `wa_chat_hub` schema and code,
run the site migration, and restart web/worker processes.

When syncing existing profiles, echo the ERP profile row `name` returned by the
API. Use that same value as chat `profile_id`; the server preserves IDs belonging
to the user and rejects foreign or repeated IDs. Omit `name` only for new profiles.
Phone-owned history remains stored and is not automatically claimed by an app
account. See `wa_chat_hub/docs/MOBILE_APP_CHAT_IDENTITY.md` for integration details.

### Desk workspace

The app includes a public **Mobile App** workspace with shortcuts to mobile users,
appointments, support tickets, and the appointment calendar. Access to each
destination still follows its existing permissions.

After deploying this code, run `bench --site <site-name> migrate` and reload Desk.
The install and migration hooks also restore the workspace when it is missing,
including sites where the old workspace import patch already ran without its
JSON file. The repair hook leaves an existing workspace unchanged.

### Retired Diet Chart template links

MobileApp no longer provisions `Item Group Template`, `Item Group Template Item`,
or the `Diet Chart Item Group Template` linking table. Diet Chart PDF attachments
and individual item selection remain available.

After backing up a site and deploying this update, run `bench --site <site-name>
migrate`. The pre-schema patch removes the unused Diet Chart template field and
the empty MobileApp-owned definitions in dependency order. It does not drop the
physical tables. Repeated migrations and fresh installations do not recreate them.

If records, another app's ownership, or external references exist, the patch
preserves the dependency and prints/logs `MobileApp template cleanup deferred`
with the reasons. A retained MobileApp linking table becomes a custom DocType so
its records remain readable after its source files are retired. After resolving
the reported dependencies, rerun only this cleanup with `bench --site <site-name>
execute mobile_app.patches.v1_0.retire_item_group_templates.execute`.

Auto PEX's ordinary item mappings remain supported. Its optional template mode
requires templates supplied by another app or retained site customization.

### Contributing

This app uses `pre-commit` for code formatting and linting. Please [install pre-commit](https://pre-commit.com/#installation) and enable it for this repository:

```bash
cd apps/mobile_app
pre-commit install
```

Pre-commit is configured to use the following tools for checking and formatting your code:

- ruff
- eslint
- prettier
- pyupgrade

### License

mit


### Online consultation recording (per site)

Deploy and migrate **mobile_app** on each site, build its assets, clear cache and
restart web/worker processes. Recording has no `clinic_appointments` dependency.
New sites start with recording disabled and no Google account, credentials,
or folder. Configure each site separately in **Doctor Clinical
> Settings > Configure online consultations > Meeting recording**.

1. Enter that site's eligible Google account, OAuth client credentials and public
   HTTPS URL. Enable Calendar API, Meet REST API and Drive API in Google Cloud,
   and register the redirect URI shown in the dialog.
2. Enable recording, then **Save and connect Google**. Grant the requested Meet
   and Drive permissions. Existing connections may need renewed consent.
3. Enable **Require verified doctor co-host before approval**. Reconnect
   the clinic Google account if the `meetings.space.created` scope is missing.
   In the doctor profile, enter the doctor's Google email and click **Verify with
   Google**. This can differ from the clinic login. Verification is saved once;
   the app assigns it as co-host to each new consultation. No Calendar/Drive
   access or refresh token is requested from doctors.
   Clicking Verify also captures the current appointment types and prices. They
   are saved atomically after successful Google verification; no separate Save
   appointment settings step is needed. Cancelled verification leaves them
   unchanged, and concurrent profile edits require a fresh verification attempt.
4. Enter a writable Drive folder ID or use **Create recording folder in Google
   Drive**. Leaving it blank keeps files in the organizer's normal Meet folder.
   For a selected folder, reconnect Google and approve Drive access: Meet-created
   videos are outside the app's `drive.file` grant, and metadata access alone does
   not permit moving them. This authorization is configured independently per site.
   If moving or renaming fails, the generated video link remains available with a
   separate organization warning; synchronization retries the move/rename.
5. Optionally enable automatic completion after the latest meeting ends and its
   recordings are saved to the configured destination, then choose a reconnection wait
   (default 120 seconds). If Google reports no recording and signed-in participant
   identities confirm the verified doctor co-host did not join, the appointment also
   completes with a visible missing-recording reason. Unknown identities, API errors,
   active/rejoined calls and processing recordings do not trigger this exception.
   Late recordings are still synchronized. Use **Save and test recording capability**; this creates
   and deletes an empty test event, without attendees or notifications.
6. Approve a new online appointment. The assigned doctor (or System Manager for
   testing) clicks **Start meeting** and joins using the verified Google account.
   They must select that same
   account in Meet if the browser has several accounts open. The patient uses
   the ordinary link received through WhatsApp. Google starts recording when
   the host/co-host joins on web, not specifically when the patient joins.
   Participants see Google's recording notification.

Doctor confirmation reuses the existing clinic OAuth redirect URI, but is
separate from the administrator's Calendar connection. Start from the configured
public site URL, in the same logged-in browser session; using localhost and then
returning to a different public hostname loses that session. Google OAuth must
allow the doctors' accounts (External audience for external accounts, and test
users if the OAuth application is still in Testing). The doctor callback checks
signed identity, nonce, PKCE, session, profile edit permission, saved email and site
configuration; callbacks expire after ten minutes and cannot be reused. No
patient details or account credentials are sent in the OAuth state parameter.
With doctor confirmation off, only the clinic host path remains available.

The appointment displays recording status and links to generated MP4 files.
Synchronization moves files into the selected folder without changing Drive
sharing permissions. Viewing a video still requires access in Google Drive.
Generated videos are renamed to `Patient name - Encounter ID - YYYY-MM-DD HH-MM-SS.mp4`
using the linked encounter and the recording start time in the site's timezone.
Bookings without a linked encounter use their booking ID until an encounter is
linked. Diagnostic meetings without patient records retain their test names.
Existing shared meeting links are preserved. Previously Calendar-created rooms
may still have ineffective API co-host assignments; test a newly approved booking
to use the corrected Meet API creation path.

Automatic completion updates the operational appointment status only; it never
submits an encounter or billing document. It requires an ended conference, no
active conference, the grace period, and overlapping sessions of two distinct
participants. Google identities are not verified as the assigned doctor and
patient. Cancelled appointments are not completed. Missing/processing recordings
are retried; meetings are monitored for 30 days after approval. Changing the
connected account pauses synchronization of that account's historical meetings.

The app scheduler runs `mobile_app.meeting_recordings.process_pending` every
minute (individual meetings poll at most once every two minutes). If the site's
scheduler is intentionally disabled, configure a dedicated cron entry using the
actual bench and site paths, without enabling unrelated scheduled jobs:

```cron
* * * * * cd /path/to/bench/sites && /usr/bin/flock -n /path/to/bench/config/consultation_recordings.lock /path/to/bench/env/bin/python -m frappe.utils.bench_helper frappe --site your-site execute mobile_app.meeting_recordings.process_pending >> /path/to/bench/logs/consultation_recordings.log 2>&1
```

The settings dialog reports the last worker heartbeat. Recordings remain in
Google Drive; this app does not download video files to the Frappe server.


### Doctor Google co-host verification

In **Doctor Clinical ? Settings ? Online consultations**, enable recording and
**Require verified doctor co-host before approval**. Configure this site's own
Google organizer, OAuth credentials and optional Drive folder; no account is
pre-filled by the app. Reconnect Google if its required scopes are missing.

1. Enable Online on the Healthcare Practitioner profile.
2. In **Doctors ? Google account for online meetings**, enter the doctor's Google
   email and click **Verify with Google**. This saves the email and starts Google
   sign-in in one action. A user with profile edit permission selects that exact
   Google account. The profile updates verification status automatically when
   the Google step finishes. No linked clinic User is required for verification;
   profile access restrictions still apply.
3. Verification enables online approval when this site's Google recording setup
   is connected and the doctor is active with Online enabled. There is no
   separate Save step or recording-test requirement in this profile flow.

Optional recording diagnostic APIs remain available for troubleshooting, but
are not part of doctor onboarding and do not block approval.

Google email verification confirms account ownership, not successful recording.
A provider/UI co-host mismatch has previously been observed; check Google's live
recording indicator and the appointment's actual recording status. Changing the
saved Google email, organizer, OAuth client or public URL invalidates verification.
Settings and verified identities are private to each site's database.

For each approved online appointment, the server checks readiness, assigns only
that doctor's saved email as co-host, enables automatic recording, then approves
and queues WhatsApp. Failed setup leaves the appointment pending. Doctors must
join using their verified Google account; an open Meet link cannot force the
browser's selected account. OPD approval does not use this gate. Disabling the
site's verification requirement restores the existing organizer-hosted flow;
it does not make hostless automatic recording possible.

New meetings with verified doctor recording use the Meet API to create the room,
then attach that room to the Calendar event before configuring the co-host and
automatic recording. In live tests, assigning a member through the API to a
Calendar-created room reported COHOST without granting effective host controls;
Meet API-created rooms granted those controls and started recording automatically
with the verified external doctor alone. Calendar events are reserved with a
deterministic ID; a pending room is cached for 24 hours for attachment retries.
Existing shared links are never silently replaced. Use a newly approved booking
to test this creation path. No doctor invitations or patient messages are sent
by conference provisioning itself.
