# `roborock_local_server`

**A self-hosted re-implementation of the Roborock cloud** — the HTTPS API,
the MQTT broker and the account/device model that a Roborock vacuum expects
to find at `api-<region>.roborock.com`. A vacuum re-onboarded against this
stack never talks to the vendor again.

This package is the whole server. It runs as **one process** that owns four
listeners, and it ships the vendor's wire protocol in two halves: a
FastAPI application that answers the REST endpoints, and an MQTT broker with
a topic bridge that lets the stock Roborock app and the stock Home
Assistant integration talk to a device they cannot see.

---

## Contents

| What | Where |
|---|---|
| [The shape of the stack](#the-shape-of-the-stack) | the processes, the ports, the data flow |
| [Package layout](#package-layout) | what each module in this package does |
| [The bundled backend](#the-bundled-backend) | the protocol implementation |
| [The HTTP surface](#the-http-surface) | the route table |
| [The MQTT surface](#the-mqtt-surface) | the four topics and the bridge |
| [Bootstrap crypto](#bootstrap-crypto) | why the robot accepts us at all |
| [Configuration](#configuration) | every key of `config.toml` |
| [The data directory](#the-data-directory) | what is written where |
| [The CLI](#the-cli) | `serve`, `configure`, `hash-password`, … |
| [The admin dashboard](#the-admin-dashboard) | `/admin` and its JSON API |
| [Deploying it](#deploying-it) | the unit, the certificate, the DNS |
| [Where to change things](#where-to-change-things) | task → file |
| [Version, upstream, license](#version-upstream-license) | |
| [Sharp edges](#sharp-edges) | the traps that cost us a weekend |

> The upstream project ships its own documentation in [`docs/`](../../docs/)
> (mkdocs: `mkdocs serve`), including the per-model compatibility reports
> and the onboarding guide. **This README is the map of the code**; the
> upstream docs are the manual. Where they disagree, the upstream docs are
> about the upstream project and this file is about the tree in front of you.

---

## The shape of the stack

```
                     ┌──────────────────────────────────────────┐
   robot ── MQTT/TLS│  roborock_local_server (one process)     │
   app    ── HTTPS  │                                          │
                     │  :555   FastAPI        vendor REST API    │
                     │  :8881  TLS proxy     vendor MQTT front  │
                     │         └─ 127.0.0.1:18830  mosquitto   │
                     │              └─ topic bridge rr/m ⇄ rr/d │
                     │  /admin  dashboard                       │
                     └──────────────────────────────────────────┘
```

| Listener | Default | Who talks to it |
|---|---|---|
| HTTPS API | `555` | the robot (bootstrap, firmware checks), the app, Home Assistant |
| MQTT over TLS | `8881` | the robot, the app |
| MQTT backend | `127.0.0.1:18830` | internal only — the broker the TLS proxy fronts |
| Admin dashboard | on the HTTPS port | a browser |

`ReleaseSupervisor` (`server.py`) starts and supervises all of it: the
FastAPI app on a worker thread, the broker as a **child `mosquitto`
process**, the TLS proxy in front of it, and the topic bridge as an asyncio
task. `mode = "disabled"` on `[turn]` keeps the optional coturn relay for
camera streams out of the picture.

Two things are **not** the vendor's and never leave the box: the account
(`rriot.u/k/s`), the MQTT credentials, and the per-device local key. The
stack mints them itself.

---

## Package layout

Everything in this package is the "release" layer: a stable, thin surface
over the protocol implementation in `bundled_backend/`.

| Module | What it does |
|---|---|
| `__init__.py` | the release surface |
| `__main__.py` | the CLI entry point — `serve`, `configure`, `hash-password`, `generate-secret`, `repair-identities` |
| `server.py` | **`ReleaseSupervisor`** — owns the lifecycle, builds the FastAPI app, starts the broker, the TLS proxy and the bridge, renews certificates, backs up the runtime state |
| `config.py` | the frozen dataclasses (`NetworkConfig`, `BrokerConfig`, `StorageConfig`, `LoggingConfig`, `TlsConfig`, `AdminConfig`, `TurnConfig`), `load_config()` and `resolve_paths()` |
| `backend.py` | puts `bundled_backend/` on `sys.path` and re-exports the backend API as flat names, so the release layer never imports the internals by path |
| `certs.py` | certificate provisioning and renewal — a provided pair, or ACME with a Cloudflare DNS-01 token |
| `cloud.py` | **cloud import** — pulls rooms, scenes and schedules out of the vendor cloud once, so the stack can serve them afterwards |
| `inventory.py` | the device inventory: what is known about the vacuum, merged from onboarding and from the cloud import |
| `security.py` | admin password hashing and the signed session cookies |
| `log_retention.py` | the bounded rotating log handlers and the JSONL trace writers |
| `product_registry.py` | the product/model catalog (`product_catalog.json`) and the metadata lookup per model |
| `standalone_admin.py` | the `/admin` dashboard and its JSON API |
| `turn_relay.py` | the optional coturn relay, advertised to the robot for camera sessions |
| `configure.py` | a PEP 723 script that writes a `config.toml` interactively |
| `container_entrypoint.py` | the entry point for the Docker Compose and the Home Assistant app images |
| `ha_addon.py` | turns the Home Assistant app options into a `config.toml` |

---

## The bundled backend

`bundled_backend/` is the protocol implementation. It is deliberately kept
apart from the release layer: it is code that was written against captured
traffic, and it changes on a different rhythm than the packaging around it.

### `https_server/`

`endpoint_rules.py` is the route table. Every entry is a named triple —
**matcher, response factory, name** — and `resolve_route()` walks the list
in priority order; the first match wins and `catchall` is the floor. That
is why the file is 648 lines of rules and not a table of strings.

The handlers live under `routes/`, grouped the way the vendor groups them:

| Group | What is in it |
|---|---|
| `bootstrap/` | `region`, `nc_prepare`, `time`, `location`, `device_info`, `service`, `catchall` — what the robot asks for in the first ninety seconds |
| `fw/` | `fw_check`, `fw_createca` — the firmware check and the CA request |
| `auth/` | the login endpoints and the service-token exchange |
| `user/` | devices, homes, rooms, scenes, schedules, the inbox and device sharing |
| `api/v1…v5/` | the app-config, agreement, country, plugin and product endpoints, **per API version** — the app and the robot use different generations of the same call |
| `plugin/` | the category list, the dispatch of the plugin payloads and the proxy |

### `mqtt_broker_server/`

`server.py` starts the broker (embedded `mosquitto` on a private port) and
`topic_bridge.py` implements the mapping between the two topic families —
see [the MQTT surface](#the-mqtt-surface).

### `mqtt_tls_proxy_server/`

`server.py` terminates TLS for the robot and pipes it into the plaintext
broker; `command_handlers.py` answers the MQTT commands that arrive on the
wire (the protocol login, the credential checks).

### `shared/`

The common library both the HTTP and the MQTT halves use.

| Module | What it does |
|---|---|
| `context.py` | **`ServerContext`** — the api/mqtt/wood URLs, the did/pid extraction, the `/nc` payload, the device keys and the resolved local key |
| `bootstrap_crypto.py` | encrypts the `/region` and `/nc` answers to the robot's public key |
| `device_key_recovery.py` | persists the device key so a restart does not have to recover it again |
| `protocol_auth.py` | the protocol login: e-mail plus a six-digit PIN |
| `runtime_credentials.py` | the account credentials and the **per-device local keys** |
| `runtime_state.py` | the thread-safe runtime state the dashboard reads |
| `device_snapshot_store.py` | the **last-known state** of every robot: status, battery, position, map, room table, last seen, offline at — written under `data/state/device_snapshots/` |
| `routine_runner.py` | executes saved routines over the local broker |
| `schedule_runner.py` | the **schedule runner**: evaluates each job's cron in the robot's timezone and fires it the way the cloud does |
| `schedule_store.py` | the per-device jobs (create/update/delete), shared by the routes, the runner and the dashboard |
| `timer_rpc.py` | the `get/set/upd/del_server_timer` interception, merged with the robot's own timers |
| `native_schedule_sync.py` | keeps the store in step with the robot's native timers, with a back-off when a robot is unreachable |
| `native_timers.py` | parses the two timer layouts the firmware uses (a list, or one string) |
| `zone_ranges_store.py` | the zone coordinates of the scenes |
| `decoder.py` | the Roborock message decoding |
| `data_helpers.py` | tolerant field lookups — the vendor renames fields between API versions — and `default_timezone()` |
| `http_helpers.py` | host classification and `strip_roborock_prefix()` |
| `inventory_io.py` | atomic JSON read/write for the inventory |
| `io_utils.py` | the JSONL append helpers |
| `constants.py` | the default product schema, the product-id overrides, the region table, the MQTT types and the DNS overrides |

---

## The HTTP surface

The route names, grouped by what they are for. The full list with the
matchers is in `endpoint_rules.py`; `default_endpoint_rules()` returns them
in priority order.

| Group | Routes |
|---|---|
| Bootstrap | `region`, `nc_prepare`, `time`, `location`, `device_info`, `service`, `catchall` |
| Firmware | `fw_check`, `fw_createca` |
| Login | `login_ml_c_v1`, `login_key_sign_v3`, `login_key_captcha_v4`, `login_email_code_send_v1/v4/v5`, `login_sms_code_send_v1/v3/v4/v5`, `login_code_validate_v1/v4/v5`, `login_code_submit_v1/v4/v5`, `login_password_submit_v1/v3/v5`, `login_password_reset_v5` |
| Account | `get_url_by_email`, `logout`, `user_info`, `user_roles`, `post_app_info`, `get_inbox_latest` |
| Home | `get_home_detail`, `get_home_data`, `get_home_rooms`, `post_home_rooms`, `home_devices_order` |
| Devices | `get_device`, `get_device_extra`, `put_device`, `add_device`, `get_received_devices`, `get_shared_device_rooms`, `get_device_last_known` |
| Scenes | `get_scenes`, `get_home_scenes`, `get_scene_order`, `post_scene_create`, `put_scene_name`, `put_scene_param`, `put_scene_validity`, `execute_scene`, `delete_scene` |
| Schedules | `get_schedules`, `create_schedule`, `update_schedule`, `delete_schedule` |
| App config | `app_config`, `app_config_v2`, `app_feature_plugin`, `check_app_agreement_v1`, `agreement_latest_v4`, `product_agreement_and_policy_v1`, `country_list`, `country_version` |
| Products | `get_products_v4`, `get_products_v5` |
| Plugins | `download_code`, `download_category_code` |

The **catchall** matters: an unknown path is not a 404, it is a plausible
answer. A robot that asks for an endpoint the stack has never heard of must
still get a well-formed response, or it refuses to continue.

---

## The last-known state

`shared/device_snapshot_store.py` keeps, per robot, what it last said: the
status, the battery, the error, **the position**, the map it was on, **the
room table with the names**, and when it last spoke and when it went
offline. It is fed by the MQTT proxy (status pushes, `get_status` answers,
the map reply) and it survives a restart.

It is served at:

```
GET /user/devices/{duid}/last_known          → status, position, last_seen_at, offline_at
GET /user/devices/{duid}/last_known?map=1    → the same, plus the last map the robot sent
```

The point is the **offline** case: a robot that dies or loses Wi-Fi stops
answering, and this is what is left to say where it was. On startup the
store is seeded from the decoded MQTT log, so a robot that went quiet before
the store existed is not lost.

---

## The schedules

With the vacuum pointed at this server, the cloud no longer fires
`server_scheduled_start` — so an imported schedule did nothing. Now it does:

* `shared/schedule_store.py` holds the per-device jobs (the create, update
  and delete the routes use).
* `shared/schedule_runner.py` evaluates each enabled job's **cron in the
  robot's own timezone** and hands the due ones to the routine runner,
  carrying `fan_power`, `water_box_mode` and `mop_mode`, so a
  vac-only and a vac+mop schedule behave as configured. A one-shot job
  disables itself after firing.
* `shared/timer_rpc.py` intercepts `get/set/upd/del_server_timer`. The
  robot's **own** timers are answered by the robot; the store's are merged
  into the reply, and a write the robot refuses is reported as an error
  rather than silently dropped.
* `shared/native_schedule_sync.py` keeps the store in step with the robot's
  native timers, with a back-off (30 s, 60 s, 120 s …) when a robot cannot
  be read.

The timezone is the part that bites: it is `network.timezone` if set, else
the **region's** zone, else `America/New_York`. A server in the `eu` region
that does not set it evaluates `08:00` in Berlin.

---

## The MQTT surface

Four topics per device. `did` and `duid` are two different identifiers for
the same vacuum.

| Topic | Direction |
|---|---|
| `rr/d/i/{did}/{mqtt_user}` | device → server |
| `rr/d/o/{did}/{mqtt_user}` | server → device |
| `rr/m/i/{user}/{userid}/{duid}` | app → server |
| `rr/m/o/{user}/{userid}/{duid}` | server → app |

The **topic bridge** (`mqtt_broker_server/topic_bridge.py`) is what makes
this work: it republishes `rr/d/i` → `rr/m/o` and `rr/m/i` → `rr/d/o`, so
the stock app and the stock Home Assistant integration can talk to a device
they have never heard of. The mapping is resolved through the inventory —
`duid → did` — and the bridge logs a warning instead of guessing when more
than one device is present.

---

## Bootstrap crypto

This is the part that took the actual reverse engineering.

The robot signs its `/region` request with **its own RSA private key**, and
expects the answer to be encrypted to a public key that only Roborock has.
The public key is not exposed by any API.

It does not need to be. RSA PKCS#1 v1.5 signing is
`sig = pad(SHA256(msg))^d mod n`, and verification checks
`sig^e mod n == pad(SHA256(msg))`. So for two different signed requests:

```
(sig₁^e - pad(msg₁))  and  (sig₂^e - pad(msg₂))  are  both multiples of n
```

The **GCD of the two is `n`** (times a small cofactor, which is divided out
and then verified against every captured signature). With `n` and `e` in
hand the stack can rebuild the public key and encrypt the bootstrap answer
itself.

* `shared/bootstrap_crypto.py` — the encryption
* `shared/device_key_recovery.py` — the recovery, persisted so a restart
  does not have to do it again
* `gmpy2` is a hard dependency: 2048-bit arithmetic in plain Python is
  unusably slow

---

## Configuration

`config.toml`, in the working directory of the service. Every section maps
onto one dataclass in `config.py`.

### `[network]`

| Key | Meaning |
|---|---|
| `stack_fqdn` | the name the stack is served under. **It must start with `api-`** — the robot strips that prefix before it is handed to the vacuum, and the remainder must fit in **32 characters** |
| `bind_host` | the address to listen on (`0.0.0.0`) |
| `https_port` / `mqtt_tls_port` | the public ports |
| `advertised_https_port` / `advertised_mqtt_tls_port` | the ports the robot is *told* about, when they differ from the real ones (a reverse proxy) |
| `region` | `eu`, `us`, … — the region the robot asks for |
| `timezone` | the timezone the robot is configured with |
| `trusted_proxies` | proxies whose `X-Forwarded-For` is believed |

### `[broker]`

| Key | Meaning |
|---|---|
| `mode` | `embedded` runs mosquitto as a child process; `external` uses a broker that is already there |
| `host`, `port` | the backend broker (kept on `127.0.0.1` — it is not exposed) |
| `mosquitto_binary` | the mosquitto to run |
| `enable_topic_bridge` | the `rr/m ⇄ rr/d` mapping; off means a dumb broker |

### `[storage]`, `[logging]`

`data_dir` is the root of everything that is written. `max_size_mb` and
`backup_count` bound the service logs and the JSONL traces — the traces grow
fast on a busy robot.

### `[tls]`

| `mode` | What |
|---|---|
| `provided` | uses `cert_file` / `key_file` as they are — you renew them yourself |
| `cloudflare_acme` | provisions **and renews** a wildcard through Cloudflare DNS-01 |
| `acme` | the same, without pinning the DNS provider |

`cloudflare_acme` needs **acme.sh at `/opt/acme.sh/acme.sh`** on the host —
the server shells out to it, so the script has to be installed there. The
token goes in `cloudflare_token_file` and is handed over in the environment
as `CF_Token`; it never appears in a command line, and the server redacts
it from the log output.

| Key | Meaning |
|---|---|
| `base_domain` | the domain the wildcard is issued for — it gets `base_domain` **and** `*.base_domain` |
| `email` | the ACME account e-mail |
| `cloudflare_token_file` | the Cloudflare API token, with `Zone → DNS → Edit` and `Zone → Zone → Read` on the zone |
| `acme_server` | which CA: `letsencrypt`, `zerossl`, `actalis` — **pick one the robot's firmware accepts** |
| `renew_days_before` | renew when the certificate is older than this |
| `renew_check_seconds` | how often the renewal is checked |
| `acme_eab_kid_file`, `acme_eab_hmac_key_file` | external account binding, when the CA asks for it |

The renewal loop runs inside the server: it checks every
`renew_check_seconds`, and when the certificate is renewed the TLS
listeners are reloaded without a restart.

> ⚠️ **The issuer is a compatibility decision, not a preference.** Several
> firmwares reject some chains. Pick the CA the model is *proven* with, and
> automate that one — do not let a default change it.

### `[admin]`

| Key | Meaning |
|---|---|
| `password_hash` | `pbkdf2_sha256` hash of the dashboard password |
| `session_secret` | the signing secret of the admin session |
| `session_ttl_seconds` | how long a dashboard session lives |
| `protocol_auth_enabled` | the e-mail + PIN protocol login |
| `new_connections_enabled` | whether new devices may register |
| `protocol_login_email` | the account e-mail the robot and the app log in with |
| `protocol_login_pin_hash` | hash of the six-digit PIN |

### `[turn]`

`mode = "disabled" | "provided" | "external"` — the TURN/STUN relay
advertised to the robot for the camera stream. `disabled` leaves the camera
route on the catchall.

---

## The data directory

```
data/
├── certs/          the certificate pair in use
├── acme/           acme.sh's own state, when ACME is in use
├── runtime/        everything that is *observed*
│   ├── api_server.log          the HTTPS log
│   ├── mqtt_server.log         the MQTT log
│   ├── decompiled_http.jsonl   every request, decoded
│   ├── decompiled_mqtt.jsonl   every MQTT message, decoded
│   ├── runtime_credentials.json
│   └── web_api_inventory.json  the device model
└── state/          everything that is *remembered*
    ├── mqtt_broker/mosquitto.conf    generated for the embedded broker
    ├── protocol_auth_sessions.json
    ├── device_key_state.json         the recovered device keys
    └── device_snapshots/             the last-known state of each robot
```

`runtime/` can be deleted; the stack rebuilds it — but **not** the
`runtime_credentials.json` and `web_api_inventory.json` in it, which are
state that happens to live there. `state/` is the durable part: losing
`device_key_state.json` means the next onboarding has to recover the device
key again.

---

## The CLI

```
roborock-local-server serve            [--config config.toml] [--core-only]
roborock-local-server configure         [--config config.toml] [--force]
roborock-local-server hash-password     [--password ...]
roborock-local-server generate-secret   [--bytes 32]
roborock-local-server repair-identities [--config ...] [--link DID=DUID]
```

* `serve` — run the stack. `--core-only` drops the dashboard and the admin
  routes and leaves the protocol runtime alone.
* `configure` — write a `config.toml` interactively; `--force` overwrites.
* `hash-password` — print a `pbkdf2_sha256` hash for `[admin] password_hash`.
* `generate-secret` — print a random session secret.
* `repair-identities` — adopt an existing runtime DID into a known cloud
  DUID, for when a device is re-registered under a new account.

---

## The admin dashboard

`https://<stack_fqdn>:<https_port>/admin` — login, the status of every
service, the vacuums, the protocol auth, the onboarding sessions and the
cloud import.

| Route | What |
|---|---|
| `GET /admin` | the dashboard |
| `POST /admin/api/login`, `POST /admin/api/logout` | the session |
| `GET /admin/api/status` | the state of the four services |
| `GET /admin/api/vacuums` | the known devices |
| `GET`/`POST /admin/api/auth` | the protocol auth (e-mail + PIN) |
| `GET /admin/api/onboarding/devices` | the devices seen during onboarding |
| `POST /admin/api/onboarding/sessions`, `GET …/sessions/{id}` | the onboarding sessions |
| `POST /admin/api/cloud/request-code`, `POST /admin/api/cloud/submit-code` | the cloud import (the code Roborock sends) |
| `GET /admin/api/cloud/plugins` | the stored plugin catalogs, without asking the cloud |
| `POST /admin/api/cloud/refresh-plugins` | re-read the catalogs with the stored cloud login |

---

## Deploying it

The unit, the certificate and the DNS. See
[`../../../cloud/deploy-stack.sh`](../../../cloud/deploy-stack.sh)
for the script that does all three.

```ini
[Unit]
Description=Roborock Local Server - our own cloud for the vacuum
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/local_roborock_server
ExecStart=/opt/local_roborock_server/.venv/bin/roborock-local-server serve
Restart=always
RestartSec=5
Environment=PATH=/usr/sbin:/usr/bin:/sbin:/bin

[Install]
WantedBy=multi-user.target
```

Three things have to line up, and the robot is strict about all of them:

1. **The name.** `api-<something>` — the prefix is stripped for the robot,
   the remainder must fit in 32 characters, and the certificate must cover
   the name *and* be publicly trusted.
2. **The certificate.** The robot validates it against its own trust store.
   A self-signed one is rejected with `tlsv1 alert unknown ca`.
3. **The isolation.** The robot only accepts our address if it **cannot**
   reach the vendor cloud. Block the egress; do not just point the DNS.

---

## Where to change things

| I want to… | Touch |
|---|---|
| add a REST endpoint | `bundled_backend/https_server/routes/` + a rule in `endpoint_rules.py` |
| change what a device answers | the matching module under `routes/user/`, `routes/bootstrap/`, … |
| change the MQTT mapping | `bundled_backend/mqtt_broker_server/topic_bridge.py` |
| add a product or a model | `product_registry.py` / `product_catalog.json` |
| change the ports or the name | `[network]` in `config.toml` |
| change the MQTT credentials or the local key | `bundled_backend/shared/runtime_credentials.py` |
| change what the stack remembers about a robot | `bundled_backend/shared/device_snapshot_store.py` |
| change when a schedule fires | `bundled_backend/shared/schedule_runner.py` and `schedule_store.py` |
| change the encryption of the bootstrap answer | `bundled_backend/shared/bootstrap_crypto.py` |
| change the dashboard | `standalone_admin.py` |
| change what is written to disk | `config.py` (`AppPaths`) + `log_retention.py` |

---

## Version, upstream, license

| | |
|---|---|
| Package version | **1.2.1** — upstream does not tag releases; the version string has not moved |
| Upstream | <https://github.com/Python-roborock/local_roborock_server> |
| Pinned commit | `1d437e2740f0dd379d67a316e1a5e0aefcc199e8` (2026-11-28) |
| Python | `>=3.11,<3.14` |
| License | MIT — © 2026 Luke Lashley (the upstream package; this file and the one-line patch to `config.py` are ours) |
| Dependencies | `aiohttp`, `cryptography`, `fastapi`, `gmpy2`, `Pillow`, `pycryptodome`, `python-roborock==4.20.0`, `python-multipart`, `uvicorn` |

`gmpy2` is not optional decoration — it is what makes the RSA modulus
recovery finish in seconds instead of hours.

**The version string lies about the age.** Upstream ships no tags, so
"1.2.1" is what `main` has said for months while the commits kept coming —
the pin, not the version, is what says what is running. Bump the pin
deliberately and run the test suite (`uv run pytest`) before it goes near
a robot.

---

## Sharp edges

* **The 48-hour trap.** On server 1.2.0 the a294 started rejecting requests
  with `-10002 rrcheck access denied` about 48 hours after connecting.
  1.2.1 fixed it, but only once the robot made a fresh `POST /f/c` — a
  quick power cycle does not trigger one, **leaving it off for about an
  hour does**.
* **The public DNS bypass.** Some models try `8.8.8.8` directly and never
  reach the local server until the WAN access is blocked.
* **The 32-character limit** on the `host[:port]/` that is sent to the robot.
* **`api-` is mandatory**, and the name has to be resolvable *and* covered
  by the certificate — both the `api-` name and the stripped one.
* **2.4 GHz only.** The robot does not join a 5 GHz SSID.
* **The catchall is load-bearing.** A missing endpoint has to answer
  something well-formed.
* **The bridge does not guess.** With more than one device on the broker it
  logs and drops the message instead of misrouting it.
