#!/usr/bin/env node
import { readFileSync } from "node:fs";
import { criticalPath, formatPlan, planWaves, validateGraph } from "../src/index.js";

const VERSION = "0.0.1";

function usage() {
  return [
    "mezzi — deterministic topological step-graph planner",
    "",
    "Usage:",
    "  mezzi plan <file>            Print parallel execution waves",
    "  mezzi critical-path <file>   Print the weighted critical path",
    "  mezzi check <file>           Validate graph structure and acyclicity",
    "  mezzi --version              Print version",
    "  mezzi --help                 Print this help",
  ].join("\n");
}

function loadSteps(file) {
  if (!file) {
    console.error("error: file path required");
    process.exit(2);
  }
  try {
    return JSON.parse(readFileSync(file, "utf8"));
  } catch (err) {
    console.error(`error: failed to read JSON from ${file}: ${err.message}`);
    process.exit(2);
  }
}

const args = process.argv.slice(2);
const cmd = args[0];

if (!cmd || cmd === "--help" || cmd === "-h") {
  console.log(usage());
  process.exit(0);
}

if (cmd === "--version" || cmd === "-v") {
  console.log(VERSION);
  process.exit(0);
}

const steps = loadSteps(args[1]);

if (cmd === "check") {
  const res = validateGraph(steps);
  if (!res.valid) {
    console.error(`INVALID:\n${res.errors.map((e) => `- ${e}`).join("\n")}`);
    process.exit(1);
  }
  try {
    planWaves(steps);
  } catch (err) {
    console.error(`INVALID: ${err.message}`);
    process.exit(1);
  }
  console.log(`OK: ${steps.length} steps, acyclic`);
  process.exit(0);
}

if (cmd === "plan") {
  try {
    console.log(formatPlan(planWaves(steps)));
  } catch (err) {
    console.error(`error: ${err.message}`);
    process.exit(1);
  }
  process.exit(0);
}

if (cmd === "critical-path") {
  try {
    const cp = criticalPath(steps);
    console.log(`${cp.path.join(" -> ")} (weight ${cp.totalWeight})`);
  } catch (err) {
    console.error(`error: ${err.message}`);
    process.exit(1);
  }
  process.exit(0);
}

console.error(`error: unknown command "${cmd}"\n\n${usage()}`);
process.exit(2);
