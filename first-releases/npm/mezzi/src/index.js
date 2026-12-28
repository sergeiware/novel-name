export function validateGraph(steps) {
  if (!Array.isArray(steps)) {
    return { valid: false, errors: ["steps must be an array"] };
  }
  const errors = [];
  const ids = new Set();
  for (const step of steps) {
    if (!step || typeof step !== "object") {
      errors.push("every step must be an object");
      continue;
    }
    if (typeof step.id !== "string" || step.id.trim().length === 0) {
      errors.push("every step must have a non-empty string id");
      continue;
    }
    if (ids.has(step.id)) {
      errors.push(`duplicate step id: "${step.id}"`);
    }
    ids.add(step.id);
    if (step.weight !== undefined && (typeof step.weight !== "number" || !Number.isFinite(step.weight) || step.weight < 0)) {
      errors.push(`step "${step.id}" weight must be a non-negative finite number`);
    }
  }
  for (const step of steps) {
    if (!step || typeof step.id !== "string") continue;
    const deps = step.dependsOn ?? [];
    if (!Array.isArray(deps)) {
      errors.push(`step "${step.id}" dependsOn must be an array`);
      continue;
    }
    for (const dep of deps) {
      if (!ids.has(dep)) {
        errors.push(`step "${step.id}" depends on unknown step "${dep}"`);
      } else if (dep === step.id) {
        errors.push(`step "${step.id}" cannot depend on itself`);
      }
    }
  }
  return { valid: errors.length === 0, errors };
}

export function planWaves(steps) {
  const check = validateGraph(steps);
  if (!check.valid) {
    throw new Error(`Invalid step graph: ${check.errors.join("; ")}`);
  }

  const inDegree = new Map();
  const dependents = new Map();
  for (const step of steps) {
    const deps = step.dependsOn ?? [];
    inDegree.set(step.id, deps.length);
    if (!dependents.has(step.id)) dependents.set(step.id, []);
    for (const dep of deps) {
      if (!dependents.has(dep)) dependents.set(dep, []);
      dependents.get(dep).push(step.id);
    }
  }

  const waves = [];
  let remaining = steps.length;
  let ready = [...inDegree.entries()]
    .filter(([, deg]) => deg === 0)
    .map(([id]) => id)
    .sort();

  while (ready.length > 0) {
    waves.push(ready);
    remaining -= ready.length;
    const nextReady = [];
    for (const id of ready) {
      for (const child of dependents.get(id) ?? []) {
        const nextDeg = inDegree.get(child) - 1;
        inDegree.set(child, nextDeg);
        if (nextDeg === 0) nextReady.push(child);
      }
    }
    nextReady.sort();
    ready = nextReady;
  }

  if (remaining > 0) {
    const stuck = [...inDegree.entries()].filter(([, deg]) => deg > 0).map(([id]) => id).sort();
    throw new Error(`Cycle detected involving steps: ${stuck.join(", ")}`);
  }

  return waves;
}

export function criticalPath(steps) {
  const waves = planWaves(steps);
  const byId = new Map(steps.map((s) => [s.id, s]));
  const bestCost = new Map();
  const prevNode = new Map();

  for (const wave of waves) {
    for (const id of wave) {
      const step = byId.get(id);
      const weight = step.weight ?? 1;
      const deps = step.dependsOn ?? [];
      let maxDep = 0;
      let chosen = null;
      for (const dep of deps) {
        const c = bestCost.get(dep) ?? 0;
        if (c > maxDep || (c === maxDep && chosen !== null && dep < chosen)) {
          maxDep = c;
          chosen = dep;
        }
      }
      bestCost.set(id, maxDep + weight);
      prevNode.set(id, chosen);
    }
  }

  let endId = null;
  let totalWeight = -1;
  for (const [id, cost] of bestCost.entries()) {
    if (cost > totalWeight || (cost === totalWeight && endId !== null && id < endId)) {
      totalWeight = cost;
      endId = id;
    }
  }

  const path = [];
  let cur = endId;
  while (cur !== null) {
    path.push(cur);
    cur = prevNode.get(cur) ?? null;
  }
  path.reverse();

  return { path, totalWeight: totalWeight < 0 ? 0 : totalWeight };
}

export function formatPlan(waves) {
  return waves.map((wave, idx) => `Wave ${idx + 1}: ${wave.join(", ")}`).join("\n");
}
