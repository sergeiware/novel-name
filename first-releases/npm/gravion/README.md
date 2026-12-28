# gravion

Manifest schema and validator for modular tool and agent packages.

## Install

```bash
npm install -g gravion
```

## CLI

```bash
gravion init my-module > gravion.json
gravion validate gravion.json
gravion schema
```

## Library

```js
import { defaultManifest, validateManifest } from "gravion";

const result = validateManifest(defaultManifest("my-module"));
console.log(result.valid); // true
```

## License

MIT
