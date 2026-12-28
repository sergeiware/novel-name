# Name review onboarding

Use the deployed page at phone and desktop widths, in dark and light mode. Capture each
state and have an independent reviewer judge the screenshots before release. The names and
answers on the page are real: never save, change or undo an answer. The test blocks every
write by itself and says so on the page.

- live-metrics: true
- url: ?view=candidates
- url: ?view=focus
- url: ?view=history
- url: ?filtered=1
- The counts, the ranking and the age change by themselves, so the test does not compare
  the text before and after a control.
- Open the ranked list. Check the project picker, the counts, the age, the live status and
  that every name has its meaning, its check results, a note field and No, Maybe and Yes.
- Select a name by its button and by keyboard. The selected row is marked, the page keeps
  its place, and typing in a note field triggers no shortcut.
- Open Candidates, Focus and History. Each has its own picture (state0, state1 and state2).
  Empty views say that they are empty.
- Show filtered names (picture state3). Only this control shows names that did not pass.
- A refused save says so and puts the name back. It is never described as saved.
- `/healthz` answers without a login. Both write routes refuse a missing login and a
  foreign Origin before they read the body.

Practise real answers only on the throw-away copy: `uv run novel-name-review serve --demo`.
The app's own tests (`tests/js/page.test.js`) run the built page for what a still picture
cannot show: saving, undo, notes, reason tags, the order of the list, Listen, a lost
connection that says Offline, and its return without a reload.
Real iPhone behaviour is unconfirmed until tested on a real iPhone.
