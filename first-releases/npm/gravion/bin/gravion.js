#!/usr/bin/env node
import { readFileSync } from "node:fs";
import { defaultManifest, formatReport, SCHEMA_VERSION, VALID_KINDS, validateManifest } from "../src/index.js";

const VERSION = "0.0.1";

function usage() {
  return [
    "gravion — modular package manifest validator",
    "",
    "Usage:",
    "  gravion init [name]         Print a starter manifest JSON",
    "  gravion validate <file>     Validate a manifest JSON file",
    "  gravion schema              Print supported schema version and kinds",
    "  gravion --version           Print version",
    "  gravion --help              Print this help",
  ].join("\n");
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

if (cmd === "schema") {
  console.log(JSON.stringify({ schemaVersion: SCHEMA_VERSION, kinds: VALID_KINDS }, null, 2));
  process.exit(0);
}

if (cmd === "init") {
  console.log(JSON.stringify(defaultManifest(args[1] || "example-module"), null, 2));
  process.exit(0);
}

if (cmd === "validate") {
  const file = args[1];
  if (!file) {
    console.error("error: gravion validate requires a file path");
    process.exit(2);
  }
  let raw;
  try {
    raw = readFileSync(file, "utf8");
  } catch (err) {
    console.error(`error: could not read ${file}: ${err.message}`);
    process.exit(2);
  }
  let parsed;
  try {
    parsed = JSON.parse(raw);
  } catch (err) {
    console.error(`error: invalid JSON in ${file}: ${err.message}`);
    process.exit(1);
  }
  const result = validateManifest(parsed);
  console.log(formatReport(result));
  process.exit(result.valid ? 0 : 1);
}

console.error(`error: unknown command "${cmd}"\n\n${usage()}`);
process.exit(2);
