import test from "node:test";
import assert from "node:assert/strict";
import { checkHealth, validateApps } from "../src/index.js";

test("validateApps accepts valid entries and rejects duplicate paths", () => {
  const valid = [
    { id: "notes", title: "Notes", path: "/notes", upstream: "http://127.0.0.1:8100", health: "/healthz" },
  ];
  assert.deepEqual(validateApps(valid), []);

  const dup = [
    ...valid,
    { id: "notes2", title: "Notes 2", path: "/notes", upstream: "http://127.0.0.1:8101" },
  ];
  assert.ok(validateApps(dup).some((e) => e.includes("duplicate path")));
});

test("checkHealth reports ok and failure statuses", async () => {
  const apps = [
    { id: "up", title: "Up", path: "/up", upstream: "http://127.0.0.1:8100", health: "/healthz" },
    { id: "down", title: "Down", path: "/down", upstream: "http://127.0.0.1:8101", health: "/healthz" },
  ];
  const results = await checkHealth(apps, {
    fetchImpl: async (url) => ({ ok: url.includes("8100"), status: url.includes("8100") ? 200 : 503 }),
  });
  assert.equal(results[0].ok, true);
  assert.equal(results[1].ok, false);
});
