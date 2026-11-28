# `cloud/` — deploying the stack

The scripts that put the Roborock Local Server on a host.

| File | What |
|---|---|
| `deploy-stack.sh` | installs the stack: the tree, the certificate, `config.toml`, the systemd unit |
| `mosquitto-cloud.conf` | a standalone broker with TLS, for the development setups |
| `device-simulator.py` | a stand-in robot, so the protocol can be exercised without the hardware |

## `deploy-stack.sh`

```sh
sh deploy-stack.sh <host> <stack-fqdn> <cert.crt> <cert.key>
```

| Argument | Meaning |
|---|---|
| `host` | the machine to deploy on |
| `stack-fqdn` | the name the stack is served under — **it must start with `api-`**: the robot strips that prefix before the name is handed to it, and what is left has to fit in 32 characters (`api-vacuum.example.com` → `vacuum.example.com:555/`) |
| `cert.crt` | the full chain for that name, publicly trusted. The Qrevo 2 Pro (`roborock.vacuum.a294`) accepts Let's Encrypt |
| `cert.key` | the matching private key |

What it does, in order:

1. installs the tree — **from `../server`** when it is there (the pinned
   snapshot), and only falls back to cloning upstream when it is not;
2. installs `uv` if it is missing and syncs the virtualenv;
3. installs the certificate into `data/certs/`;
4. writes `config.toml` — the password hashes and the session secret are
   generated, never taken from a file that is in git;
5. writes and starts the systemd unit;
6. prints the split-horizon DNS record to add.

**It is idempotent**: running it again is how the certificate is refreshed.
The secrets it reads live outside the repository:

```
/opt/roborock-cloud/admin-password.txt     the dashboard password
/opt/roborock-cloud/protocol-pin.txt        the six-digit protocol PIN
/opt/roborock-cloud/protocol-login-email.txt the account e-mail
```

## The certificate

The script takes a **provided** certificate. That works, but it is a
**deadline**: when it expires, the robot rejects the chain and the vacuum
goes offline until somebody notices and renews it.

The stack can renew it itself — see the `[tls]` section of
[`../server/config.example.toml`](../server/config.example.toml) and the
upstream [custom certificate management](../server/docs/custom_cert_management.md).
`mode = "cloudflare_acme"` issues the wildcard with Cloudflare DNS-01 and
renews it inside the server. It needs **acme.sh at `/opt/acme.sh/acme.sh`**
on the host.

Pick the issuer the model is *proven* with — several firmwares reject some
chains, and the upstream
[compatibility reports](../server/docs/compatibility_reports.md) say which.

## The name and the DNS

The name has to resolve, and it has to resolve **from the robot's VLAN**.
Some models try `8.8.8.8` directly and never reach the local server until
the WAN access is blocked.

Both names need a record — the one with the `api-` prefix and the one
without — and the certificate has to cover both. A wildcard does.

## The unit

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

## The dashboard

`https://<stack-fqdn>:555/admin` — the status of every service, the
vacuums, the protocol auth, the onboarding sessions and the cloud import.

The password is in `/opt/roborock-cloud/admin-password.txt`.

## The development broker

`mosquitto-cloud.conf` is a standalone mosquitto with TLS on 8884, our own
CA and the device's derived credentials in the password file. It is what the
protocol work was done against, before the robot was moved onto the stack.

`device-simulator.py` is a stand-in for the vacuum: the same V1 protocol,
the same topics, the same framing, the same encryption with the device key.
It answers `get_status`, `get_multi_maps_list`, `get_room_mapping`,
`get_map_v1`, `get_consumable` and `get_clean_summary`, so the whole path
— broker → stack → map renderer → Home Assistant — can be exercised without
the hardware.
