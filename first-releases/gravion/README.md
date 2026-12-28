# gravion

gravion is a modular harness for AI coding agents. This first release holds the part that describes a module: a manifest format, a checker and a list of installed modules. The harness itself follows in later releases.

```sh
pip install gravion
gravion manifest schema
gravion manifest validate gravion.module.toml
gravion contract-test gravion.module.toml
gravion modules list --json
```

Pre-alpha: names and formats can change.
