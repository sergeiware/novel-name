# magist

`magist` is a task board for [Beads](https://github.com/steveyegge/beads) issues. This first release reads a Beads JSONL export and prints a prioritized terminal board or JSON summary.

## Usage

```sh
npm install -g magist
magist .beads/issues.jsonl
magist .beads/issues.jsonl --closed --limit 50 --json
```

Pre-alpha: names and formats can change.
