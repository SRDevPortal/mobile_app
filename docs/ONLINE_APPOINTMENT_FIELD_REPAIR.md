# Online appointment field repair

Fresh installations can mark the online-appointment patch completed without
running it. Previously, the install and migration setup created the OPD switch
but did not ensure its online counterpart existed. Saving appointment settings
then failed with "Appointment settings require the mobile_app migration."

The shared practitioner setup now ensures `custom_accept_online_appointments`
exists before creating the OPD switch. The existing `after_install` and
`after_migrate` hooks both run this setup. It reads uncached metadata, creates
only a missing field, defaults new online eligibility to disabled, and leaves
existing fields and doctor values untouched. No Patch Log reset is required.

## Deployment to Bharat and SRIAAS

Deploy the commit containing this repair from `SRDevPortal/mobile_app` develop
through each site's normal hosting process. Confirm each site's deployed app
revision; updating the Flutter or Node backend does not deploy this Frappe fix.

Before deployment, take a backup and record each practitioner's OPD/online
eligibility and consultation fees. On a bench-managed host, use its actual site
directory name in these commands (the public hostname may differ):

```sh
bench --site SITE_NAME backup
# Deploy the corrected mobile_app revision through the normal hosting process.
bench --site SITE_NAME migrate
bench --site SITE_NAME clear-cache
```

Reload the Doctor Portal. Save appointment settings without changing values and
confirm success. Compare eligibility and fees against the recorded values and
verify the mobile doctor directory. Repeat for both sites. Existing online
eligibility should be preserved; a newly created switch defaults to disabled.

## Verification performed locally

- Nine unit regression tests pass, covering install/migration hook wiring,
  a missing field despite a completed patch, repeated setup, Healthcare being
  installed later, preserving manual fields, and existing price migration.
- Ruff passes for the changed Python files.
- On local `site1.local`, the field already existed. Running the repair twice
  preserved all four practitioners' eligibility and fee values.
- These local checks do not establish production deployment or a full fresh-site
  installation test. Verify both hosted sites after deployment as described above.
