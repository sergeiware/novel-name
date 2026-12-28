# binto

binto puts your self-hosted web apps behind one door. This first release holds the app list: one YAML file, a check for mistakes and a health check of each app. The portal itself follows in later releases.

```yaml
- id: notes
  title: Notes
  path: /notes
  upstream: http://127.0.0.1:8100
  kind: portal
  health: /healthz
```

```sh
pip install binto
binto check apps.yaml
binto health apps.yaml
```

`binto health` ends with exit code 1 when an app is down. Pre-alpha: names and formats can change.
