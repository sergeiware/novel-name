import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const BIN = resolve(import.meta.dirname, "../bin/tecta.js");

function withStore(fn) {
  const dir = mkdtempSync(join(tmpdir(), "tecta-test-"));
  const env = { ...process.env, TECTA_STORE: join(dir, "sub", "notes.jsonl") };
  try {
    fn((...args) => spawnSync(process.execPath, [BIN, ...args], { encoding: "utf8", env }));
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

test("a saved note is found by its words and by its tag, best match first", () => {
  withStore((tecta) => {
    assert.equal(tecta("add", "The deploy key rotates in March", "--tag", "ops").status, 0);
    assert.equal(tecta("add", "Deploy only after the tests pass").status, 0);
    const found = tecta("search", "deploy key").stdout.trim().split("\n");
    assert.equal(found.length, 2);
    assert.match(found[0], /rotates in March \[ops\]/);
    assert.match(tecta("search", "ops").stdout, /rotates in March/);
    assert.equal(tecta("list").stdout.trim().split("\n").length, 2);
  });
});

test("a search without a match says so and exits 1", () => {
  withStore((tecta) => {
    const res = tecta("search", "nothing");
    assert.equal(res.status, 1);
    assert.match(res.stderr, /no match/);
  });
});

test("an empty note and an unknown command exit 2", () => {
  withStore((tecta) => {
    assert.equal(tecta("add").status, 2);
    assert.equal(tecta("frobnicate").status, 2);
  });
});
