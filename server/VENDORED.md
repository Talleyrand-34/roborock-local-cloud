# The vendored tree

`server/` is a **snapshot** of
[Python-roborock/local_roborock_server](https://github.com/Python-roborock/local_roborock_server),
not a fork and not a submodule. It is vendored for one reason: the upstream
project ships **no tags**, so its version string (`1.2.1`) has said the same
thing for months while the commits kept coming. A deployment that follows
`main` changes under you, and it did once — the `1.2.0 → 1.2.1` jump
carried a fix for the `-10002 rrcheck access denied` failure that appears
about 48 hours after a robot connects.

| | |
|---|---|
| Upstream | <https://github.com/Python-roborock/local_roborock_server> |
| Pinned commit | `1d437e2740f0dd379d67a316e1a5e0aefcc199e8` (2026-11-28) |
| Upstream license | MIT — © 2026 Luke Lashley, kept at [`LICENSE`](LICENSE) |
| Upstream version string | `1.2.1` (meaningless as an age marker) |

## What we changed in it

**Two files:**

1. [`src/roborock_local_server/README.md`](src/roborock_local_server/README.md)
   — a guide to the package: the module map, the route table, the MQTT topics,
   the bootstrap crypto, every key of `config.toml`, the data directory, the
   CLI and the sharp edges.
2. [`src/roborock_local_server/config.py`](src/roborock_local_server/config.py)
   — **one patch**: `_normalize_acme_server()` now accepts `letsencrypt`
   next to `zerossl` and `actalis`.

   ```python
   # before
   if normalized not in {"zerossl", "actalis"}:
   # after
   if normalized not in {"zerossl", "actalis", "letsencrypt"}:
   ```

   **Why:** upstream ships only the two CAs whose chains they verified
   against the vacuum firmware. acme.sh supports Let's Encrypt natively
   (`--server letsencrypt`), and the Qrevo 2 Pro (a294) is *proven* with
   Let's Encrypt — the upstream compatibility reports say so, and that is
   the chain our robot runs. With the patch the stack renews its own
   wildcard; without it the certificate is copied in by hand and expires.

   The patch is one line and the upstream test suite still passes
   (`uv run pytest -q` → 841 passed). It is the kind of change to send
   upstream.

Everything else is upstream's, byte for byte.

### Applying the patch after a bump

`rsync --delete` overwrites `config.py`, so re-apply the patch after every
update — or check it with:

```sh
grep -n 'letsencrypt' server/src/roborock_local_server/config.py
```

## Updating it

```sh
git clone --depth 50 https://github.com/Python-roborock/local_roborock_server.git /tmp/lrs
cd /tmp/lrs
git log --oneline <old-pin>..HEAD          # read every commit message
```

Then, in this repository:

```sh
rsync -a --delete \
      --exclude='.git' --exclude='__pycache__' --exclude='.pytest_cache' \
      --exclude='src/roborock_local_server/README.md' \
      /tmp/lrs/ server/
```

The `--exclude` on our README keeps it; **re-read it afterwards** — a new
module or a changed route has to be added to it.

Then prove the tree before it goes near a robot:

```sh
cd server
uv sync --extra dev
uv run pytest -q          # 841 tests at the time of writing
```

And re-read the upstream's own `docs/known_limitations.md` and
`docs/compatibility_reports.md` — they are the only place that says which
models are proven with which certificate.

Finally, update the pin in this file, in
[`src/roborock_local_server/README.md`](src/roborock_local_server/README.md)
and in `cloud/deploy-stack.sh`.

## Deploying the pinned tree

`cloud/deploy-stack.sh` installs **from this directory** when it is there,
and only falls back to cloning upstream (at the same pin) when it is not:

```sh
sh cloud/deploy-stack.sh <host> <stack-fqdn> <cert.crt> <cert.key>
```

The script is idempotent: it is also how the certificate is refreshed.
