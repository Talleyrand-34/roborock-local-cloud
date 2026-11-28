# Contributing

Thanks for looking at this. It is a small project with three parts.

## What is in here

| Directory | What |
|---|---|
| `server/` | the **Roborock Local Server** — a vendored snapshot of an upstream project. See [`server/VENDORED.md`](server/VENDORED.md) before you touch it |
| `cloud/` | the deploy scripts: fetch the tree, install the certificate, write `config.toml`, install the systemd unit |
| `map/` | our own map server, and the Home Assistant image platform that mirrors it |
| `docs/` | how it works, and how to get a robot onto it |

## Ground rules

**Do not patch `server/` casually.** It is a vendored snapshot; every change
there has to survive the next upstream bump, and the diff has to stay
readable. The one exception is
[`server/src/roborock_local_server/README.md`](server/src/roborock_local_server/README.md),
which is ours. If you find a bug in the upstream code, please report it
upstream — and say so in the pull request.

**Never commit a secret.** The `config.toml` of a deployment, the Cloudflare
token, the admin password, the MQTT credentials and the account tokens are
all secrets. The example files in this repository contain placeholders only.

**Keep the deploy scripts idempotent.** `cloud/deploy-stack.sh` is also the
certificate renewal path — it gets run again, on a live server, with people
watching.

## Before you open a pull request

```sh
cd server
uv sync --extra dev
uv run pytest -q          # the upstream suite, 841 tests
```

and, for the shell scripts:

```sh
shellcheck cloud/*.sh map/*.sh
sh -n cloud/deploy-stack.sh
```

If you changed the server tree, update
[`server/src/roborock_local_server/README.md`](server/src/roborock_local_server/README.md)
in the same pull request — it is the map of the code, and a new module that
is not in it is invisible.

## Style

The code follows the upstream project's style: type hints, `from __future__
import annotations`, docstrings that say *why* rather than *what*, and a
comment on the line that would otherwise puzzle a reader. The shell scripts
are POSIX `sh` with `set -eu`.

## Reporting a security problem

Please do not open a public issue for it — see [SECURITY.md](SECURITY.md).
