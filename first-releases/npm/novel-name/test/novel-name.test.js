import test from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { resolve } from "node:path";
import { countSyllables, isPronounceable, rankNames, scoreName } from "../src/index.js";

const BIN = resolve(import.meta.dirname, "../bin/novel-name.js");

test("countSyllables and isPronounceable handle typical coined names", () => {
  assert.equal(countSyllables("binto"), 2);
  assert.equal(countSyllables("flok"), 1);
  assert.equal(isPronounceable("binto"), true);
  assert.equal(isPronounceable("xqzkj"), false);
  assert.equal(isPronounceable("ab"), false);
});

test("rankNames orders crisp short names above clunky or unpronounceable ones", () => {
  const ranked = rankNames(["xqzkj", "supercalifragilistic", "binto", "mezzi"]);
  assert.equal(ranked[0].pronounceable, true);
  assert.ok(ranked[0].score > ranked[2].score);
  assert.equal(ranked[ranked.length - 1].name, "xqzkj");
  assert.equal(ranked[ranked.length - 1].score, 0);
});

test("CLI rank and check commands", () => {
  const out = execFileSync(process.execPath, [BIN, "rank", "binto", "xqzkj"], { encoding: "utf8" });
  assert.match(out, /NAME\s+LEN/);
  assert.match(out, /binto/);
  const check = execFileSync(process.execPath, [BIN, "check", "binto"], { encoding: "utf8" });
  const parsed = JSON.parse(check);
  assert.equal(parsed.pronounceable, true);
  assert.ok(scoreName("binto").score > 80);
});
