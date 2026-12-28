# mezzi

Deterministic topological step-graph planner and wave scheduler.

## Install

```bash
npm install -g mezzi
```

## CLI

```bash
mezzi check graph.json
mezzi plan graph.json
mezzi critical-path graph.json
```

## Library

```js
import { planWaves, criticalPath } from "mezzi";

const steps = [
  { id: "fetch", dependsOn: [], weight: 2 },
  { id: "lint", dependsOn: ["fetch"], weight: 1 },
  { id: "build", dependsOn: ["fetch"], weight: 5 },
  { id: "deploy", dependsOn: ["lint", "build"], weight: 3 },
];

console.log(planWaves(steps));
console.log(criticalPath(steps));
```

## License

MIT
