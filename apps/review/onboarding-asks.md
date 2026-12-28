# Name review onboarding

Use the deployed page at phone and desktop widths, in dark and light mode. Capture each
state and have an independent reviewer judge the screenshots before release. The names and
answers on the page are real: never save, change or undo an answer. The test blocks every
write by itself and says so on the page.

- live-metrics: true
- The counts, the ranking and the age change by themselves, so the test does not compare
  the text before and after a control.
- Open the ranked list. Check the project picker, the counts, the age, the live status and
  that every name has its meaning, its check results, a note field and No, Maybe and Yes.
- Select a name by its button and by keyboard. The selected row is marked, the page keeps
  its place, and typing in a note field triggers no shortcut.
- Listen says which name it speaks, or that this device cannot speak.
- Open Candidates, Focus and History. In Focus select and deselect reason tags and type a
  note without sending it. Empty views say that they are empty.
- Show filtered names and hide them again. Only this control shows names that did not pass.
- A refused save says so and puts the name back. It is never described as saved.
- Interrupt the connection: the last data stays, the status says Offline, and current data
  returns without a reload.
- `/healthz` answers without a login. Both write routes refuse a missing login and a
  foreign Origin before they read the body.

Practise real answers only on the throw-away copy: `uv run novel-name-review serve --demo`.
Saving, undo, notes and the order of the list are covered there by the app's own tests.
Real iPhone behaviour is unconfirmed until tested on a real iPhone.
