#!/usr/bin/env node
import { existsSync } from "node:fs";
import { formatBoard, loadIssuesFile, summarizeBoard } from "../src/index.js";

const args = process.argv.slice(2);
if (args.includes("--help") || args.includes("-h")) {
  console.log("Usage: magist [issues.jsonl] [--closed] [--limit N] [--json]");
  process.exit(0);
}

let filePath = ".beads/issues.jsonl";
let includeClosed = false;
let asJson = false;
let limit = 50;

for (let i = 0; i < args.length; i += 1) {
  const arg = args[i];
  if (arg === "--closed") includeClosed = true;
  else if (arg === "--json") asJson = true;
  else if (arg === "--limit" && args[i + 1]) {
    limit = Math.max(1, Number.parseInt(args[i + 1], 10) || 50);
    i += 1;
  } else if (!arg.startsWith("-")) {
    filePath = arg;
  }
}

if (!existsSync(filePath)) {
  console.error(`magist: file not found: ${filePath}`);
  process.exit(1);
}

const summary = summarizeBoard(loadIssuesFile(filePath), { includeClosed, limit });
console.log(asJson ? JSON.stringify(summary, null, 2) : formatBoard(summary));
