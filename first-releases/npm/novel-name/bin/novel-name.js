#!/usr/bin/env node
import { formatTable, rankNames, scoreName } from "../src/index.js";

const VERSION = "0.0.1";

function usage() {
  return [
    "novel-name — pronounceability and shape scorer for coined names",
    "",
    "Usage:",
    "  novel-name score <name...>   Score one or more candidate names",
    "  novel-name rank <name...>    Rank candidate names best-first",
    "  novel-name check <name>      Exit 0 if pronounceable, 1 otherwise",
    "  novel-name --version         Print version",
    "  novel-name --help            Print this help",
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

const names = args.slice(1);
if (names.length === 0) {
  console.error(`error: "${cmd}" requires at least one candidate name`);
  process.exit(2);
}

if (cmd === "score") {
  console.log(formatTable(names.map(scoreName)));
  process.exit(0);
}

if (cmd === "rank") {
  console.log(formatTable(rankNames(names)));
  process.exit(0);
}

if (cmd === "check") {
  const res = scoreName(names[0]);
  console.log(JSON.stringify(res));
  process.exit(res.pronounceable ? 0 : 1);
}

console.error(`error: unknown command "${cmd}"\n\n${usage()}`);
process.exit(2);
