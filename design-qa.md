# Online consultation card QA - 4 December 2026

Final result: passed.

Source visual truth: the user-attached 410 x 238 screenshot in the request "remove check in and impliment this design". The reference card occupies approximately 392 x 208 pixels; surrounding page whitespace is excluded from comparison. No separate source image file was supplied.

Implementation: http://localhost:8000/app/doctor-clinical, online appointment drawer, Approved appointment with WhatsApp Sent. Evidence is saved in ../../manual-tests/consultation-card/:
- consultation-card-v1.png: first visual pass (416 x 213).
- consultation-card-final.png: corrected desktop card (416 x 213).
- consultation-card-reference-width.png: same-width comparison (392 x 213), viewport 446 x 900.
- consultation-card-mobile.png: mobile card (321 x 213), viewport 375 x 812.

Screenshots use CSS pixel scale (1 output pixel per CSS pixel); no image stretching. The attached reference and rendered component captures were visually reviewed. This is a component comparison, so the full card captures also expose all typography, controls and timeline details without additional close-up crops. No automated pixel diff was run.

## Findings and corrections

Initial review found an incorrect solid external-link icon and a generic video-player icon. Replaced them with Frappe's web-link icon and the existing Font Awesome video camera icon. Corrected icon CSS selectors to target Frappe's es-icon class. Recaptured desktop, reference-width and mobile versions after fixes.

No remaining P0/P1/P2 issues in the consultation card. Accepted differences: the app's Inter font and existing library icons remain; the camera glyph is filled instead of outlined. The card is five pixels taller than the estimated reference crop. The real sent time is 3:55 PM instead of the illustrative 12:15 PM. Card width adapts to the existing drawer, with a same-width capture provided.

## Required fidelity surfaces

- Typography: 12px bold heading and controls, 11px status/subtitle, 10px time/timeline labels. App Inter font retained. All labels remain readable with no truncation at the tested widths.
- Spacing/layout: 14px padding, 32px green video tile, 34px controls, 16px card corners, horizontal divider, four equal timeline columns. No component horizontal overflow at 375px viewport.
- Colors/tokens: pale mint background, fine green border/divider, green completed nodes, ring on current step, subdued upcoming step, white outlined controls.
- Assets: existing Frappe and Font Awesome library icons; no generated artwork or custom icon drawings. External-link glyph corrected after first capture.
- Copy: reference labels retained; live status/time reflect actual backend data. Failure details appear only when applicable. Read is represented by the final Delivered stage with a WhatsApp: Read label.

## Interaction and authorization checks

57 backend tests passed across consultation notifications, online Meet and online appointment access. Tests cover doctor isolation, direct Approved-to-Completed, legacy Checked In completion, unchanged OPD check-in, explicit resend, stale/in-flight rejection, disabled configuration, timestamps and mocked worker send-once behavior. Fixtures rolled back; Google and WhatsApp sending mocked.

Browser checks verified: Check In absent; Complete enabled for Approved; Copy copies the existing Meet URL; Resend produces exactly one intercepted request, displays Queued and disables further clicks. Browser resend was intercepted, with no live provider send. All eight message states were rendered and restored to the actual Sent state. Existing patient notification remains Sent with one attempt.

JavaScript syntax check passed. Final whitespace check passed. No live appointment completion or patient resend was performed. Remaining external verification: actual delivered/read receipts depend on provider callbacks; these states are not fabricated.

## Implementation checklist

- [x] Match consultation card composition and colors.
- [x] Remove online Check In and support direct completion.
- [x] Copy / Join / explicit Resend controls.
- [x] Four-step live status and message sent time.
- [x] Permission, idempotency and rollback-safe backend checks.
- [x] Desktop and mobile visual verification.

## Follow-up: actual status and removal of Delivered step

The user requested removing the Delivered timeline step and fixing stale Sending status. The card now has Queued / Sending / Sent only; the actual status heading still reports any confirmed delivery/read receipt. The current node is solid green and completed nodes pale green to distinguish the current state.

Root cause corrected: open(record, quiet=true) stopped polling before its unchanged-data early return. It now restarts polling. A transient fetch failure also used to stop polling permanently; it now retries after five seconds and clears the stale-update notice on recovery.

Browser regression checks passed: unchanged detail refresh restarts the timer; a simulated Sending display updates to the real backend Sent status; one simulated network failure automatically recovers to Sent; retry notice clears. No sends or database changes were made. Ngrok drawer reloaded and verified with exactly three steps and Sent current. JavaScript syntax and diff whitespace checks passed.

New visual evidence: ../../manual-tests/consultation-card/consultation-card-three-steps.png, desktop card at CSS pixel scale. Visually verified current Sent in solid green, earlier steps pale green, and no Delivered step. This supersedes the previous four-step reference at the user's request.
