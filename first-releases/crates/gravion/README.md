# gravion

Manifest schema and validator for modular tool and agent packages.

## Install

```bash
cargo install gravion
```

## CLI

```bash
gravion init my-module > gravion.conf
gravion check gravion.conf
gravion schema
```

## Library

```rust
use gravion::Manifest;

let manifest = Manifest::starter("my-module");
assert!(manifest.validate().is_empty());
```

## License

MIT
