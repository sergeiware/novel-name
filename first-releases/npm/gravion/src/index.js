export const SCHEMA_VERSION = "1.0";
export const VALID_KINDS = Object.freeze(["module", "cli", "service", "adapter"]);

const NAME_RE = /^[a-z][a-z0-9-]{0,62}$/;
const SEMVER_RE = /^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$/;
const ENV_RE = /^[A-Z][A-Z0-9_]*$/;

export function defaultManifest(name = "example-module") {
  return {
    schemaVersion: SCHEMA_VERSION,
    name,
    version: "0.1.0",
    kind: "module",
    entry: "./src/index.js",
    capabilities: [],
    env: [],
  };
}

export function validateManifest(doc) {
  const errors = [];
  if (!doc || typeof doc !== "object" || Array.isArray(doc)) {
    return { valid: false, errors: ["manifest must be a JSON object"] };
  }

  if (doc.schemaVersion !== undefined && doc.schemaVersion !== SCHEMA_VERSION) {
    errors.push(`schemaVersion must be "${SCHEMA_VERSION}"`);
  }

  if (typeof doc.name !== "string" || !NAME_RE.test(doc.name)) {
    errors.push("name must be lowercase alphanumeric/hyphens starting with a letter (1-63 chars)");
  }

  if (typeof doc.version !== "string" || !SEMVER_RE.test(doc.version)) {
    errors.push("version must be valid semver (e.g. 0.1.0)");
  }

  if (!VALID_KINDS.includes(doc.kind)) {
    errors.push(`kind must be one of: ${VALID_KINDS.join(", ")}`);
  }

  if (typeof doc.entry !== "string" || doc.entry.trim().length === 0) {
    errors.push("entry must be a non-empty string");
  }

  if (doc.capabilities !== undefined) {
    if (!Array.isArray(doc.capabilities)) {
      errors.push("capabilities must be an array of strings");
    } else {
      const seen = new Set();
      for (const cap of doc.capabilities) {
        if (typeof cap !== "string" || cap.trim().length === 0) {
          errors.push("each capability must be a non-empty string");
        } else if (seen.has(cap)) {
          errors.push(`duplicate capability: "${cap}"`);
        } else {
          seen.add(cap);
        }
      }
    }
  }

  if (doc.env !== undefined) {
    if (!Array.isArray(doc.env)) {
      errors.push("env must be an array of uppercase environment variable names");
    } else {
      const seen = new Set();
      for (const key of doc.env) {
        if (typeof key !== "string" || !ENV_RE.test(key)) {
          errors.push(`invalid env variable name: "${String(key)}"`);
        } else if (seen.has(key)) {
          errors.push(`duplicate env variable: "${key}"`);
        } else {
          seen.add(key);
        }
      }
    }
  }

  return { valid: errors.length === 0, errors };
}

export function formatReport(result) {
  if (result.valid) {
    return "OK: manifest is valid";
  }
  return `INVALID (${result.errors.length} error${result.errors.length === 1 ? "" : "s"}):\n${result.errors.map((e) => `- ${e}`).join("\n")}`;
}
