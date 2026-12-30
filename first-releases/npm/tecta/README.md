# tecta

Small local memory for tools and agents: save short notes and find them again.

## Install

```bash
npm install -g @sergeiware/tecta
```

## CLI

```bash
tecta add "The deploy key rotates in March" --tag ops
tecta search deploy key
tecta list
```

Notes are kept in one file on your machine, `~/.local/share/tecta/notes.jsonl`. Set `TECTA_STORE` to
use another file. Nothing is sent anywhere.

## Library

```js
import { openStore } from "@sergeiware/tecta";

const store = openStore("./notes.jsonl");
store.add("The deploy key rotates in March", ["ops"]);
console.log(store.search("deploy key"));
```

## License

MIT
