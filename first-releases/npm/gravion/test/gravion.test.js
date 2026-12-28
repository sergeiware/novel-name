import test from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { writeFileSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { defaultManifest, formatReport, validateManifest } from "../src/index.js";

const BIN = resolve(import.meta.dirname, "../bin/gravion.js");

test("defaultManifest passes validation", () => {
  const res = validateManifest(defaultManifest("my-tool"));
  assert.equal(res.valid, true);
  assert.deepEqual(res.errors, []);
  assert.equal(formatReport(res), "OK: manifest is valid");
});

test("validateManifest rejects invalid fields and duplicates", () => {
  const res = validateManifest({
    schemaVersion: "9.9",
    name: "Bad_Name",
    version: "not-semver",
    kind: "unknown",
    entry: "",
    capabilities: ["read", "read"],
    env: ["bad-var", "API_KEY", "API_KEY"],
  });
  assert.equal(res.valid, false);
  assert.ok(res.errors.length >= 6);
  assert.match(formatReport(res), /^INVALID/);
});

test("CLI init and validate round-trip", () => {
  const dir = mkdtempSync(join(tmpdir(), "gravion-test-"));
  try {
    const out = execFileSync(process.execPath, [BIN, "init", "sample-mod"], { encoding: "utf8" });
    const file = join(dir, "gravion.json");
    writeFileSync(file, out);
    const val = execFileSync(process.execPath, [BIN, "validate", file], { encoding: "utf8" });
    assert.match(val, /OK: manifest is valid/);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
