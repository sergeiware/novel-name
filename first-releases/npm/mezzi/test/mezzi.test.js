import test from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { criticalPath, formatPlan, planWaves } from "../src/index.js";

const BIN = resolve(import.meta.dirname, "../bin/mezzi.js");

const DIAMOND = [
  { id: "fetch", dependsOn: [], weight: 2 },
  { id: "lint", dependsOn: ["fetch"], weight: 1 },
  { id: "build", dependsOn: ["fetch"], weight: 5 },
  { id: "deploy", dependsOn: ["lint", "build"], weight: 3 },
];

test("planWaves computes deterministic diamond waves", () => {
  const waves = planWaves(DIAMOND);
  assert.deepEqual(waves, [["fetch"], ["build", "lint"], ["deploy"]]);
  assert.equal(formatPlan(waves), "Wave 1: fetch\nWave 2: build, lint\nWave 3: deploy");
});

test("criticalPath finds heaviest path", () => {
  const cp = criticalPath(DIAMOND);
  assert.deepEqual(cp, { path: ["fetch", "build", "deploy"], totalWeight: 10 });
});

test("planWaves detects cycles", () => {
  assert.throws(
    () => planWaves([
      { id: "a", dependsOn: ["b"] },
      { id: "b", dependsOn: ["a"] },
    ]),
    /Cycle detected/
  );
});

test("CLI plan and critical-path", () => {
  const dir = mkdtempSync(join(tmpdir(), "mezzi-test-"));
  try {
    const file = join(dir, "graph.json");
    writeFileSync(file, JSON.stringify(DIAMOND));
    const planOut = execFileSync(process.execPath, [BIN, "plan", file], { encoding: "utf8" });
    assert.match(planOut, /Wave 2: build, lint/);
    const cpOut = execFileSync(process.execPath, [BIN, "critical-path", file], { encoding: "utf8" });
    assert.match(cpOut, /fetch -> build -> deploy \(weight 10\)/);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
