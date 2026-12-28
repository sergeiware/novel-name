import { readFileSync } from "node:fs";

const STATUS_ORDER = ["in_progress", "open", "blocked", "closed"];

export function parseIssuesJsonl(text) {
  const issues = [];
  for (const rawLine of String(text || "").split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) continue;
    const item = JSON.parse(line);
    issues.push({
      id: String(item.id || ""),
      title: String(item.title || ""),
      status: String(item.status || "open"),
      priority: Number.isFinite(Number(item.priority)) ? Number(item.priority) : 2,
      assignee: item.assignee ? String(item.assignee) : "",
    });
  }
  return issues;
}

export function loadIssuesFile(filePath) {
  return parseIssuesJsonl(readFileSync(filePath, "utf8"));
}

export function summarizeBoard(issues, { includeClosed = false, limit = 50 } = {}) {
  const filtered = includeClosed
    ? [...issues]
    : issues.filter((item) => item.status !== "closed");
  filtered.sort((a, b) => {
    const sa = STATUS_ORDER.indexOf(a.status);
    const sb = STATUS_ORDER.indexOf(b.status);
    const sDiff = (sa < 0 ? 99 : sa) - (sb < 0 ? 99 : sb);
    if (sDiff !== 0) return sDiff;
    if (a.priority !== b.priority) return a.priority - b.priority;
    return a.id.localeCompare(b.id);
  });
  const counts = {};
  for (const item of issues) {
    counts[item.status] = (counts[item.status] || 0) + 1;
  }
  return {
    total: issues.length,
    shown: Math.min(filtered.length, limit),
    counts,
    items: filtered.slice(0, limit),
  };
}

export function formatBoard(summary) {
  const lines = [];
  const countParts = Object.entries(summary.counts)
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([k, v]) => `${k}=${v}`);
  lines.push(`magist (${summary.total} total${countParts.length ? ": " + countParts.join(", ") : ""})`);
  for (const item of summary.items) {
    const who = item.assignee ? ` [@${item.assignee}]` : "";
    lines.push(`  [P${item.priority}] ${item.status.padEnd(11)} ${item.id}  ${item.title}${who}`);
  }
  return lines.join("\n");
}
