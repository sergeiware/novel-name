# mezzi

mezzi is a command-line tool for research and development work with AI agents. This first release holds its step runner: it puts steps in the right order, runs them, stops at the first failure and resumes there. The agent workflows follow in later releases.

```toml
[step.test]
run = ["pytest", "-q"]

[step.build]
run = ["python", "-m", "build"]
needs = ["test"]
```

```sh
pip install mezzi
mezzi plan flow.toml
mezzi run flow.toml
```

A workflow file runs commands on your computer, so run only files you trust. Pre-alpha: names and formats can change.
