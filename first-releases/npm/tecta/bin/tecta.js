#!/usr/bin/env node
import { parseArgs } from "node:util";
import { openStore } from "../src/index.js";

const VERSION = "0.0.1";
const USAGE = [
  "tecta: save short notes and find them again",
  "",
  "Usage:",
  "  tecta add <text> [--tag <tag>]...   Save a note",
  "  tecta search <words>                Find notes, best match first",
  "  tecta list                          Print every note",
  "  tecta --version | --help",
  "",
  "Notes are kept in one local file. Set TECTA_STORE to choose another.",
].join("\n");

function show(notes) {
  for (const n of notes) {
    const tags = n.tags.length ? ` [${n.tags.join(", ")}]` : "";
    console.log(`${n.at.slice(0, 10)}  ${n.text}${tags}`);
  }
}

function main() {
  const { values, positionals } = parseArgs({
    allowPositionals: true,
    options: {
      tag: { type: "string", multiple: true, default: [] },
      help: { type: "boolean", short: "h" },
      version: { type: "boolean", short: "v" },
    },
  });
  if (values.version) return console.log(VERSION);
  const [cmd, ...rest] = positionals;
  if (values.help || !cmd) return console.log(USAGE);
  const store = openStore();
  const text = rest.join(" ");
  if (cmd === "add") {
    store.add(text, values.tag);
    return console.log(`saved to ${store.path}`);
  }
  if (cmd === "search") {
    if (!text) throw new Error("search needs at least one word");
    const hits = store.search(text);
    if (hits.length === 0) {
      console.error("no match");
      process.exitCode = 1;
    }
    return show(hits);
  }
  if (cmd === "list") return show(store.list());
  throw new Error(`unknown command "${cmd}"\n\n${USAGE}`);
}

try {
  main();
} catch (err) {
  console.error(`error: ${err.message}`);
  process.exitCode = 2;
}
