# flok

Deterministic worker-group lane allocator and member validator.

## Install

```bash
cargo install flok
```

## CLI

```bash
flok assign 2 alpha bravo charlie delta
flok check alpha bravo charlie
```

## Library

```rust
use flok::assign_lanes;

let names = vec!["alpha".into(), "bravo".into(), "charlie".into()];
let lanes = assign_lanes(&names, 2).unwrap();
assert_eq!(lanes.len(), 2);
```

## License

MIT
