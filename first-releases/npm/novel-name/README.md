# novel-name

Pronounceability, syllable-count, and shape scorer for coined project names.

## Install

```bash
npm install -g novel-name
```

## CLI

```bash
novel-name rank binto mezzi gravion magist
novel-name score flok
novel-name check binto
```

## Library

```js
import { rankNames, scoreName } from "novel-name";

console.log(scoreName("binto"));
console.log(rankNames(["gravion", "binto", "mezzi"]));
```

## License

MIT
