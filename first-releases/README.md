# First releases

Names found with novel-name, each built as a small working first version that does one useful thing. Each package moves to its own repository with its first full release; its folder here goes away then.

## PyPI

- [binto](binto/README.md)
- [gravion](gravion/README.md)
- [magist](magist/README.md)
- [mezzi](mezzi/README.md)

Workflow: `.github/workflows/first-releases.yml` (publishes one package per run via PyPI Trusted Publishing).

## npm

- [binto](npm/binto/README.md)
- [gravion](npm/gravion/README.md)
- [magist](npm/magist/README.md)
- [mezzi](npm/mezzi/README.md)
- [novel-name](npm/novel-name/README.md)
- [tecta](npm/tecta/README.md)

Workflow: `.github/workflows/first-releases-npm.yml` (publishes one package per run via npm Trusted Publishing once the initial `0.0.1` package exists on npm).

## crates.io

- [flok](crates/flok/README.md)
- [gravion](crates/gravion/README.md)

Workflow: `.github/workflows/first-releases-crates.yml` (publishes one crate per run via crates.io Trusted Publishing once the initial `0.1.0` crate exists on crates.io).
