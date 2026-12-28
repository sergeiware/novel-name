import { readFileSync } from "node:fs";

export function validateApps(apps) {
  const errors = [];
  if (!Array.isArray(apps)) {
    return ["apps manifest must be a JSON array"];
  }
  const seenIds = new Set();
  const seenPaths = new Set();
  for (let i = 0; i < apps.length; i += 1) {
    const app = apps[i];
    if (!app || typeof app !== "object") {
      errors.push(`entry[${i}]: must be an object`);
      continue;
    }
    for (const key of ["id", "title", "path", "upstream"]) {
      if (typeof app[key] !== "string" || !app[key].trim()) {
        errors.push(`entry[${i}]: missing non-empty string field '${key}'`);
      }
    }
    if (typeof app.id === "string" && app.id) {
      if (seenIds.has(app.id)) errors.push(`duplicate id '${app.id}'`);
      seenIds.add(app.id);
    }
    if (typeof app.path === "string" && app.path) {
      if (!app.path.startsWith("/")) errors.push(`entry '${app.id || i}': path must start with '/'`);
      if (seenPaths.has(app.path)) errors.push(`duplicate path '${app.path}'`);
      seenPaths.add(app.path);
    }
    if (typeof app.upstream === "string" && app.upstream) {
      try {
        const u = new URL(app.upstream);
        if (u.protocol !== "http:" && u.protocol !== "https:") {
          errors.push(`entry '${app.id || i}': upstream must be http or https`);
        }
      } catch {
        errors.push(`entry '${app.id || i}': invalid upstream URL`);
      }
    }
  }
  return errors;
}

export function loadAppsFile(filePath) {
  return JSON.parse(readFileSync(filePath, "utf8"));
}

export async function checkHealth(apps, { fetchImpl = fetch, timeoutMs = 3000 } = {}) {
  const results = [];
  for (const app of apps) {
    const healthPath = typeof app.health === "string" && app.health ? app.health : "/healthz";
    const target = `${String(app.upstream).replace(/\/$/, "")}${healthPath.startsWith("/") ? healthPath : "/" + healthPath}`;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const res = await fetchImpl(target, { signal: controller.signal });
      results.push({ id: app.id, url: target, ok: res.ok, status: res.status });
    } catch (err) {
      results.push({ id: app.id, url: target, ok: false, status: 0, error: String(err.message || err) });
    } finally {
      clearTimeout(timer);
    }
  }
  return results;
}
