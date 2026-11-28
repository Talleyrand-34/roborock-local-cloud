# roborock-local-cloud

**A vacuum that talks to nobody but you.**

This is a self-hosted Roborock cloud: an HTTPS API, an MQTT broker and the
account and device model that a Roborock vacuum expects to find at
`api-<region>.roborock.com`. A vacuum re-onboarded against this stack never
talks to the vendor again — no map relay, no account, no telemetry. It also
has no route to the internet, so it *cannot*.

```
 vacuum (its own VLAN, no internet)
   │  MQTT/TLS + HTTPS, our own certificate
   ▼
 api-vacuum.example.com  →  the stack
   │  Roborock Local Server: the HTTPS API + the MQTT broker + the topic bridge
   ▼
 the map server  →  http://map-server.example.com:8099/map/current.png
   │
   ▼
 Home Assistant: the map entities, from our own server
```

Everything above the vacuum is ours: the stack mints **its own** account
(`rriot.u/k/s`), its own MQTT credentials and its own per-device local key.
Nothing of the vendor's is involved.

The stack itself is the [Roborock Local Server](https://github.com/Python-roborock/local_roborock_server)
— **vendored and pinned** in [`server/`](server/), so a deployment is
reproducible. See [`server/VENDORED.md`](server/VENDORED.md).

---

## What is in here

| Directory | What |
|---|---|
| [`server/`](server/) | **the stack** — a vendored snapshot of the [Roborock Local Server](https://github.com/Python-roborock/local_roborock_server), pinned. See [`server/VENDORED.md`](server/VENDORED.md) |
| [`cloud/`](cloud/) | the deploy scripts: fetch the tree, install the certificate, write `config.toml`, install the systemd unit |
| [`map/`](map/) | our own map server, and the Home Assistant image platform that mirrors it |
| [`backup/`](backup/) | the nightly backup of the stack's state — the difference between "the robot comes back" and "the robot has to be re-onboarded by hand" |
| [`monitoring/`](monitoring/) | an exporter that watches the stack, the broker, the robot and **the certificate expiry** — the deadline that takes the vacuum offline |
| [`docs/decloud.md`](docs/decloud.md) | how a vacuum gets off the vendor cloud, and what it takes |

The **structure of the server itself** — the modules, the route table, the
MQTT topics, the bootstrap crypto, every key of `config.toml`, the data
directory, the CLI — is documented in
[`server/src/roborock_local_server/README.md`](server/src/roborock_local_server/README.md).
Read that one for the code; read this one for the deployment.

---

## Why it works

The robot speaks three protocols and the stack speaks all three: **REST**
(onboarding, region, firmware check), **MQTT** (state, commands, the map) and
**TCP** (the local transport to the phone app).

The hard part was the **bootstrap**. The robot signs its `/region` request
with its own RSA private key and expects the answer encrypted to a public
key only Roborock has. The stack recovered that key by taking the **GCD of
two signature residuals** — `sig^e - pad(SHA256(msg))` is a multiple of the
RSA modulus for every signed request, and the GCD of two of them is the
modulus. From there the stack can encrypt the answer itself, and the robot
accepts our address.

The full story, with the operational detail, is in
[`docs/decloud.md`](docs/decloud.md).

---

## Deploying it

You need three things, and the robot is strict about all of them:

| Requirement | Why |
|---|---|
| a name that starts with **`api-`** | the robot strips the prefix; the rest must fit in **32 characters** |
| a **publicly trusted** certificate | the robot validates the chain against the trust store in its firmware (`tlsv1 alert unknown ca` otherwise) |
| the robot **cannot** reach the internet | otherwise it keeps talking to the vendor cloud and never accepts our address |

A wildcard certificate covers both names and is the only kind that can be
issued over DNS-01. **The issuer is a compatibility decision**: several
firmwares reject some chains — see the upstream
[compatibility reports](server/docs/compatibility_reports.md) for which
models are proven with which issuer.

### The stack

```sh
sh cloud/deploy-stack.sh <host> <stack-fqdn> <cert.crt> <cert.key>
```

The script is idempotent — it is also how the certificate is refreshed. It
installs the tree from `server/` when it is there, and only falls back to
cloning upstream when it is not.

**Renew the certificate automatically.** A certificate that expires takes the
vacuum offline, and nobody notices until the robot goes quiet. The stack can
do it itself with Cloudflare DNS-01:

```sh
sh cloud/enable-acme.sh <host> <base-domain> <email> <cloudflare-token-file> \
                        [acme-server] [stack-dir]
```

It installs **acme.sh** at `/opt/acme.sh` (the server shells out to it), puts
the Cloudflare token where the server expects it (root only), rewrites the
`[tls]` section of `config.toml` and restarts the stack — which then issues
the certificate and reloads its TLS listeners without a restart.

```toml
[tls]
mode = "cloudflare_acme"
base_domain = "example.com"          # the wildcard is base_domain + *.base_domain
email = "you@example.com"
cloudflare_token_file = "/etc/roborock-cloud/cloudflare-token"
acme_server = "letsencrypt"           # pick the issuer the model is proven with
renew_days_before = 30
renew_check_seconds = 43200
```

The token needs `Zone → DNS → Edit` and `Zone → Zone → Read` on the zone,
nothing more, and it stays in a file — the server hands it to the ACME
client through the environment and redacts it from its own log.

⚠️ **The issuer is a compatibility decision.** Several firmwares reject some
chains — see the upstream
[compatibility reports](server/docs/compatibility_reports.md) for which
models are proven with which issuer. The upstream server only ships
ZeroSSL and Actalis; **Let's Encrypt is a local patch**
([`server/VENDORED.md`](server/VENDORED.md) explains it) and it is the
issuer the Qrevo 2 Pro is proven with.

### The map server

```sh
python3 -m venv /opt/roborock-map/venv
/opt/roborock-map/venv/bin/pip install "python-roborock==7.12.0" "vacuum-map-parser-roborock==0.1.5"
install -m 644 map/roborock-map-server.py /opt/roborock-map/
install -m 600 map/config.json /opt/roborock-map/config.json   # from map/config.example.json
```

It serves `/map/<flag>.png`, `/map/current.png`, `/status.json`,
`/robot.json` and `/refresh`. See [`map/README.md`](map/README.md).

### Home Assistant

The official `roborock` integration points at the stack with the **local**
`user_data` (the stack's own `rriot`, obtained with the protocol login:
e-mail plus the six-digit PIN). The `roborock_local` custom component points
at the robot with the local key the stack minted.

[`map/deploy-ha-image-platform.sh`](map/deploy-ha-image-platform.sh) installs
the `image` platform that mirrors the map server into Home Assistant.

### The state backup

The stack's state is small, and it is the difference between "the robot
comes back" and "the robot has to be re-onboarded by hand": the recovered
RSA public key of the robot, the device model, the MQTT credentials, the
admin hash and the protocol PIN.

```sh
sh backup/install.sh <host> [ssh-key]
```

It writes an archive at 04:30 and keeps 14 of them under
`/opt/roborock-cloud/backups/` (root only — the archive holds the account
tokens). To restore:

```sh
tar -xzf /opt/roborock-cloud/backups/stack-state-<stamp>.tar.gz -C /
systemctl restart roborock-local-server.service
```

---

## Onboarding a vacuum

The robot forgets its cloud configuration with a **Wi-Fi reset** — hold the
two dock buttons, or the left and right buttons on the robot, for 3–5
seconds. *Not* a factory reset; a factory reset wipes the map too.

Then a second machine joins the robot's own hotspot and sends the `cfgwifi`
packet:

```sh
cd server
uv run start_onboarding.py --server api-vacuum.example.com \
    --ssid YOUR_SSID --password YOUR_PASSWORD \
    --timezone Europe/Madrid --cst CET-1CEST,M3.5.0,M10.5.0/3 \
    --country-domain eu
```

**Arm the driver before the reset** — the robot's AP window is short — and
expect **two to four cycles**: each one ends when the robot leaves AP mode,
and each needs a fresh Wi-Fi reset. The robot's public key has to be
recovered before it will connect, and that takes samples from more than one
request.

---

## Traps

* **The 48-hour trap.** On server 1.2.0 the a294 started rejecting requests
  with `-10002 rrcheck access denied` about 48 hours after connecting.
  1.2.1 fixed it, but only after the robot made a fresh `POST /f/c` — a
  quick power cycle does not trigger one, **leaving it off for about an
  hour does**.
* **The public DNS bypass.** Some models try `8.8.8.8` directly and never
  reach the local server until the WAN access is blocked.
* **The clock.** The router has to serve NTP to the robot's VLAN, or its
  signatures are rejected.
* **The robot is busy.** While it charges or washes the mop it refuses map
  switches with `-10007 invalid status`, and the official integration's
  setup fails until it is charging.
* **`charger_disconnected` while it is charging.** A known Roborock quirk:
  the robot reports the charger as disconnected even when it is parked on
  it — and that is also what makes it refuse to switch maps.
* **2.4 GHz only.** The robot does not join a 5 GHz SSID.
* **Back up `data/state/`.** Losing `device_key_state.json` means the next
  onboarding has to recover the device key again.

---

## Documentation

| | |
|---|---|
| [the stack's own guide](server/src/roborock_local_server/README.md) | the module map, the route table, the config, the CLI |
| [upstream's docs](server/docs/) | installation, onboarding, camera, known limitations, compatibility reports, the technical writeup |
| [declouding a vacuum](docs/decloud.md) | the story, the maths, the operational shape |
| [`server/VENDORED.md`](server/VENDORED.md) | how the vendored tree is pinned and updated |

## License

**AGPL-3.0** — see [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE).

The `server/` tree is upstream's work (MIT, © 2026 Luke Lashley) and is
vendored, not forked: **nothing in `server/` is relicensed**, and its MIT
license stays where it is. Everything else — the deploy scripts, the map
server, the Home Assistant platform, the exporter and the documentation —
is ours, under the AGPL.

The AGPL is the license that fits a server: it says that a modified version
offered over a network has to offer its source too.
