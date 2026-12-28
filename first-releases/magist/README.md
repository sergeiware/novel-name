# magist

magist is a task board for [Beads](https://github.com/steveyegge/beads) issues. This first release prints the board in the terminal from a Beads export. The web app lives in [sergeiware/magist](https://github.com/sergeiware/magist).

```sh
pip install magist
bd export -o .beads/issues.jsonl
magist
magist --closed --limit 50
```

Pre-alpha: names and formats can change.
