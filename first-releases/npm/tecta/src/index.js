import { appendFileSync, mkdirSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join } from "node:path";

export function defaultStorePath(env = process.env) {
  if (env.TECTA_STORE) return env.TECTA_STORE;
  const base = env.XDG_DATA_HOME || join(homedir(), ".local", "share");
  return join(base, "tecta", "notes.jsonl");
}

function words(text) {
  return text.toLowerCase().match(/[\p{L}\p{N}]+/gu) ?? [];
}

export function openStore(path = defaultStorePath()) {
  function list() {
    let raw;
    try {
      raw = readFileSync(path, "utf8");
    } catch (err) {
      if (err.code === "ENOENT") return [];
      throw err;
    }
    return raw
      .split("\n")
      .filter(Boolean)
      .map((line, i) => {
        try {
          return JSON.parse(line);
        } catch {
          throw new Error(`${path}: line ${i + 1} is not valid JSON`);
        }
      });
  }

  function add(text, tags = []) {
    if (typeof text !== "string" || text.trim() === "") {
      throw new TypeError("a note needs text");
    }
    const note = { at: new Date().toISOString(), text: text.trim(), tags };
    mkdirSync(dirname(path), { recursive: true, mode: 0o700 });
    appendFileSync(path, `${JSON.stringify(note)}\n`, { mode: 0o600 });
    return note;
  }

  function search(query, limit = 10) {
    const wanted = [...new Set(words(query))];
    return list()
      .map((note, index) => {
        const have = new Set(words([note.text, ...note.tags].join(" ")));
        return { note, index, score: wanted.filter((w) => have.has(w)).length };
      })
      .filter((hit) => hit.score > 0)
      .sort((a, b) => b.score - a.score || b.index - a.index)
      .slice(0, limit)
      .map((hit) => hit.note);
  }

  return { path, add, list, search };
}
