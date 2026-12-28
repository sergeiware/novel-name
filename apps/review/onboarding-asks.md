# Review app onboarding

Use the disposable store, never the production answers, for verdict and undo QA.
Run `uv run --project apps/review novel-name-review serve --demo` after building.
Configure an allowed tailnet login, exact external Host (including a port if used),
and exact Origin in the environment as described in README. The demo creates its
own temporary SQLite database, seeds `demo` and `empty`, disables background
search, and removes the database when the command exits. It never opens the
configured production database. `nn serve --demo --port 8525` is equivalent when
run from the app's environment.

Photograph each state at 390 and 1280 pixels in dark and light mode. An independent
reviewer must inspect the screenshots for readability, clipping, touch targets,
focus, errors, and understandable wording before release. Commit those images.
Browser use and screenshot review have not been completed in the build sandbox.

1. Open `/novel-name/` without a cookie through the identity proxy. Capture initial
   connecting/loading, the ranked list, age and live status. Open `/novel-name/review`
   as a deep link. Missing or unallowed identity must give 403 without a sign-in form.
2. Choose `empty`, capture the waiting-for-new-names message, then choose `demo`.
   Confirm one continuous list with no batch or ranking-refresh controls. Deliver a
   new name and rescore an existing name: existing rows keep their positions, the
   new name joins the bottom, age resets, the page keeps scroll and note drafts.
3. Click each row to select it. Try arrow keys/J/K, Y/L/1, M/2, N/3, F or /, Space/P,
   Escape, Enter and Z/U/Ctrl-Z. Text fields must accept normal typing. Capture
   selected rows and note focus. Click Listen and Slow in Focus; if device speech
   is unavailable, capture the message. Follow each availability receipt link.
4. Use No, Maybe and Yes in Ranked List and Focus. In Focus select and deselect
   reason tags, enter a note, and submit. Verify the row disappears immediately,
   saving state resolves, History preserves verdict/tags/note, and Candidates
   includes Yes and Maybe. Use Undo by button and keyboard, including while the
   save is pending. Verify the original row position and note are restored.
   Capture each verdict, undo, empty Candidates and populated Candidates/History.
5. Toggle Show filtered names and Hide filtered names. Only the explicit opt-in
   shows names that did not pass the review gate. Switch every tab and project.
6. With a controlled test proxy, refuse a save and an undo and interrupt the
   connection during each. Capture error toasts and check persisted history against
   the screen. No failed write may be described as saved. Retry and recover.
7. Close the SSE stream: capture polling, verify reads every 15 seconds, then
   restore it. Fail upstream reads: last data stays, Stale appears, retries back
   off from 1 second to a 300 second cap. Recover and confirm fresh data.
8. Hide/show the page, restore it from back-forward cache and go offline/online.
   Each return refetches once even when return events coincide. A fresh offline
   visit has no saved page. There must be no service worker registration.
9. In installed mode pull down at the top and verify one refetch without a reload;
   in a browser tab the app adds no gesture. Real iPhone behavior is unconfirmed
   until tested on a real iPhone. Capture both modes.
10. Check `/healthz` without identity: app, revision and status appear within two
    seconds. On an isolated test database outage it returns 503, degraded, database.
    Inspect HTML, asset, API, forbidden, 404 and forced 500 response headers.
    Probe both mutation routes with missing login, wrong login, missing Origin,
    foreign Origin and malformed bodies: 401/403 must precede body parsing.

The app applies WA-3's stricter page allowlist. The current onboarding security
probe expects an unauthenticated page and OpenAPI GET; it must supply an allowed
identity for those reads before this app can pass that probe. Safe authorization
GETs on both mutation routes also require the same configured Origin as POSTs.
The server never strips `/novel-name`: ingress must strip that prefix.
