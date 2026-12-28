export function stableQueue(current, incoming, pending = new Set()) {
  const byName = new Map(incoming.filter((item) => !pending.has(item.name)).map((item) => [item.name, item]));
  const result = [];
  for (const item of current) {
    if (byName.has(item.name)) {
      result.push(byName.get(item.name));
      byName.delete(item.name);
    }
  }
  return [...result, ...byName.values()];
}
