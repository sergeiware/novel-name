import { describe, expect, it } from "vitest";
import { stableQueue } from "../../web/queue.js";

const item = (name, score = 80) => ({ name, queue_score: score });

describe("the visible ranked queue", () => {
  it("keeps current positions, updates rescored data, and appends new names", () => {
    const old = [item("kestrel"), item("caldera")];
    const incoming = [item("meridian", 99), item("caldera", 95), item("kestrel", 70)];
    expect(stableQueue(old, incoming)).toEqual([item("kestrel", 70), item("caldera", 95), item("meridian", 99)]);
  });
  it("removes answered names and excludes optimistic writes still pending", () => {
    expect(stableQueue([item("kestrel"), item("caldera")], [item("caldera"), item("meridian")], new Set(["caldera"]))).toEqual([item("meridian")]);
  });
});
