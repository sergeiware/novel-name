#!/usr/bin/env node
import { checkHealth, loadAppsFile, validateApps } from "../src/index.js";

const [cmd, filePath] = process.argv.slice(2);
if (!cmd || cmd === "--help" || cmd === "-h" || !filePath) {
  console.log("Usage: binto <check|health> <apps.json>");
  process.exit(cmd === "--help" || cmd === "-h" ? 0 : 2);
}

const apps = loadAppsFile(filePath);
const errors = validateApps(apps);
if (errors.length > 0) {
  for (const err of errors) console.error(`binto: ${err}`);
  process.exit(1);
}

if (cmd === "check") {
  console.log(`binto: ${apps.length} app(s) valid`);
  process.exit(0);
}

if (cmd === "health") {
  const results = await checkHealth(apps);
  let failed = 0;
  for (const r of results) {
    const label = r.ok ? `OK (${r.status})` : `FAIL (${r.error || r.status})`;
    console.log(`${r.id.padEnd(16)} ${label}  ${r.url}`);
    if (!r.ok) failed += 1;
  }
  process.exit(failed > 0 ? 1 : 0);
}

console.error(`binto: unknown command '${cmd}'`);
process.exit(2);
