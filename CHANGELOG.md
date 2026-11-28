# Changelog

## Unreleased

The first public shape of this project.

### The stack

* The Roborock Local Server is **vendored and pinned** at upstream
  `1d437e2740f0dd379d67a316e1a5e0aefcc199e8` (2026-11-28), version string
  `1.2.1`. Upstream ships no tags, so the pin — not the version — is what
  says what is running. See [`server/VENDORED.md`](server/VENDORED.md).
* The vendored tree is installed from this repository by
  `cloud/deploy-stack.sh`, so a deployment is reproducible. It falls back to
  cloning upstream at the same pin only when the vendored tree is absent.
* A **guide to the package** was added next to the code:
  [`server/src/roborock_local_server/README.md`](server/src/roborock_local_server/README.md)
  — the module map, the route table, the MQTT topics, the bootstrap crypto,
  every key of `config.toml`, the data directory, the CLI and the sharp
  edges. It is the only file in the vendored tree that is ours.

### The map server

* The **live position** now comes from the stack's last-known state instead
  of the map blob, so `/robot.json` is seconds old rather than as old as the
  last map update. Set `ROBOROCK_LAST_KNOWN_DIR` to the stack's
  `device_snapshots` directory; without it the server falls back to the
  pose in the blob.
* The maps are **restored from disk at startup**, so a restart does not
  leave the map entities empty until the next refresh — up to five minutes,
  and longer when the robot is asleep.
* The stale docstring (it still described the vendor cloud and the splice)
  was rewritten, and `config.example.json` was added — it was referenced but
  did not exist.

### The certificate

* The stack now **renews its own certificate** with Cloudflare DNS-01:
  `[tls] mode = "cloudflare_acme"`, acme.sh at `/opt/acme.sh`, the token in
  a root-only file. `cloud/enable-acme.sh` does the switch.
* ⚠️ **Let's Encrypt is a local patch to the vendored tree.** Upstream only
  ships ZeroSSL and Actalis, because those are the chains they verified
  against the vacuum firmware. The Qrevo 2 Pro is proven with Let's
  Encrypt — that is the chain our robot runs — and acme.sh supports it
  natively. The patch is one line in `config.py` and the upstream test
  suite still passes. See [`server/VENDORED.md`](server/VENDORED.md).

### The state

* A **nightly backup** of the stack's state: the recovered RSA public key of
  the robot, the device model, the MQTT credentials, the admin hash and the
  protocol PIN. `backup/` keeps 14 archives under
  `/opt/roborock-cloud/backups/` (root only — the archive holds the account
  tokens). Losing that state means re-onboarding the robot by hand, with
  the dock buttons held down.
* An **exporter** that watches the stack, the broker, the map server, the
  robot and the certificate, with three alert rules. The
  certificate-expiry metric is the one that matters: it is the difference
  between "renew the certificate" and "the vacuum is deaf and nobody knows
  why".

### The repository

* `LICENSE` (AGPL-3.0 for our code), `NOTICE` (the license split: ours is
  AGPL, the vendored `server/` tree stays MIT),
  `CONTRIBUTING.md`, `SECURITY.md`, `.gitignore` and a GitHub Actions
  workflow that runs the upstream test suite, `shellcheck` over the scripts
  and a scan for credentials in the tree.
* Everything site-specific was removed: names, addresses, device ids, the
  account, the firewall rules. The examples use `example.com`.

## The traps, written down

* **The 48-hour trap.** On server 1.2.0 the a294 started rejecting requests
  with `-10002 rrcheck access denied` about 48 hours after connecting.
  1.2.1 fixed it, but only after the robot made a fresh `POST /f/c` — a
  quick power cycle does not trigger one, **leaving it off for about an
  hour does**.
* **A restart locks the robot out for about ten minutes.** It reconnects on
  its own backoff, and until it publishes again the app→device half of the
  topic bridge has no device topic to map to and drops the messages.
* **The public DNS bypass.** Some models try `8.8.8.8` directly and never
  reach the local server until the WAN access is blocked.
* **The clock.** The router has to serve NTP to the robot's VLAN, or its
  signatures are rejected.
* **The certificate is a deadline.** The robot validates the chain against
  the trust store in its firmware; an expired certificate means a deaf robot
  and a re-onboarding by hand.
* **Back up `data/state/`.** Losing `device_key_state.json` means the next
  onboarding has to recover the device key again.
