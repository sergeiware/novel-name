import test from "node:test";
import assert from "node:assert/strict";
import { formatBoard, parseIssuesJsonl, summarizeBoard } from "../src/index.js";

test("parseIssuesJsonl and summarizeBoard sort by status and priority", () => {
  const sample = [
    JSON.stringify({ id: "t-2", title: "Closed item", status: "closed", priority: 0 }),
    JSON.stringify({ id: "t-3", title: "Open P2", status: "open", priority: 2 }),
    JSON.stringify({ id: "t-1", title: "Active P1", status: "in_progress", priority: 1, assignee: "dev" }),
  ].join("\n");

  const parsed = parseIssuesJsonl(sample);
  assert.equal(parsed.length, 3);

  const summary = summarizeBoard(parsed);
  assert.equal(summary.shown, 2);
  assert.equal(summary.items[0].id, "t-1");
  assert.equal(summary.items[1].id, "t-3");

  const text = formatBoard(summary);
  assert.match(text, /Active P1/);
  assert.doesNotMatch(text, /Closed item/);
});
