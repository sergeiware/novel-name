# name-gen (`ng`)

A modular, open-source **Programmatic and Agentic Naming Engine**.

Instead of burning LLM tokens brainstorming names that fail a 200ms `404` check, `novel-name` inverts the funnel:

1. **Stage 1 — Programmatic Generation (0 LLM tokens):** Walk Open English WordNet synsets (`wordnet_walker`), scan CMUdict's 134k ARPAbet entries by length/syllables/stress (`phonetic_synth`), and permute roots/affixes/blends/wildcards (`combinatorial_permuter`).
2. **Stage 2 — Deterministic Pre-Filtering:** Prune prior rejections/skips, POSIX CLI binaries, banned prefixes/suffixes, regex taste rules, non-dictionary spellings, and compute phonetic punch/ergonomics scores.
3. **Stage 3 — Async Bulk Collision Verification + Global TTL Cache:** Check `homebrew`, `crates.io`, `PyPI`, `npm`, and `GitHub` with tiered early-exit, token-bucket rate limiting, exponential backoff, and a persistent SQLite (or Postgres) TTL cache.
4. **Stage 4 — Agentic Ranking & Human Taste Loop:** Export only the collision-free survivors alongside calibrated taste context (`liked`, `shortlisted`, `locked`, `rejected`, `batch_skipped` + reason tags + notes) for your coding agent or headless scorer.

## Quickstart

```bash
uv sync --extra dev
ng init --project my-tool --profile oss-package --seeds "relay,inbox,mail,dispatch"
ng generate --project my-tool --limit 1000
ng verify --project my-tool --limit 100
ng survivors --project my-tool --limit 25
ng review --project my-tool --name relay --verdict liked --tag crisp --note "clear and punchy"
ng export --project my-tool --output survivors.json
```

## Storage Backends

- **SQLite (default):** Zero-config local database at `$XDG_DATA_HOME/naming-engine/naming.db` (or `--db sqlite:///path/to/naming.db`).
- **Postgres:** Set `NAMING_DB_URL=postgresql+psycopg://...` and `NAMING_DB_SCHEMA=naming` (install with `uv sync --extra postgres`).

## License

MIT
