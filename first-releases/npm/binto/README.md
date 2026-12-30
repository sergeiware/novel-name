# binto

`binto` puts your self-hosted web apps behind one door. This first release validates an app registry JSON file and checks each app's health endpoint.

## Usage

```sh
npm install -g @sergeiware/binto
binto check apps.json
binto health apps.json
```

`binto health` exits with code 1 when any app is down. Pre-alpha: names and formats can change.
