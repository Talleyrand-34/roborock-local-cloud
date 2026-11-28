# Declouding a vacuum, and what it takes

This is the story of moving a Roborock vacuum off the vendor cloud and onto
the stack in [`server/`](../server). It is written to be read before you
start: every step below is a step that cost somebody an evening.

The technical detail of the protocol — the reverse engineering, the capture
method, the maths behind the key recovery — is upstream's own write-up:
[the technical writeup in `server/docs/technical_writeup.md`](../server/docs/technical_writeup.md).
This page is about **the operational shape** of the job.

---

## The shape of the problem

A Roborock vacuum talks to three things:

1. **REST** — onboarding, region, firmware check, device info.
2. **MQTT** — everything else: state, commands, and the map.
3. **TCP** — the local transport to the phone app, on the robot's own AP.

The vendor cloud is in the middle of all of it. The vacuum hands its map
over MQTT to `ssl://mqtt-eu-5.roborock.com:8883`, and the cloud relays it
to the app and to Home Assistant. Kill the cloud and the map is gone.

## Step one — the bootstrap

The robot signs its `/region` request with **its own RSA private key** and
expects the answer encrypted to a public key that only Roborock has. That
public key is not exposed by any API.

It does not have to be. For RSA PKCS#1 v1.5, `sig = pad(SHA256(msg))^d mod n`,
so for any two different signed requests:

```
(sig₁^e - pad(msg₁))  and  (sig₂^e - pad(msg₂))  are  both multiples of n
```

The **GCD of the two is `n`** (times a small cofactor, which is divided out
and then verified against every captured signature). With `n` and `e` you
can rebuild the public key and encrypt the bootstrap answer yourself. The
padding is deterministic, which is what makes this work at all — with random
padding it would be impossible.

The implementation is in `server/src/roborock_local_server/bundled_backend/shared/`
(`bootstrap_crypto.py` and `device_key_recovery.py`). It needs **two**
signature samples from the same robot, and `gmpy2` — plain Python is
unusably slow at 2048-bit arithmetic.

## Step two — the name

The robot builds the API URL from the **region** it was configured with. If
the region is `us`, it goes to `api-us.roborock.com`. During onboarding the
region string is injected into a URL template, and the vacuum accepts a
name that is not the vendor's.

Two rules fall out of it:

* the name has to start with **`api-`** — the robot strips that prefix
  before the name is handed to it, and what is left has to fit in **32
  characters**;
* the certificate has to cover **both** names — the one with the prefix and
  the one without — and it has to be **publicly trusted**. The robot
  validates the chain against the trust store inside its firmware and
  rejects anything else with `tlsv1 alert unknown ca`.

A wildcard (`*.example.com`) covers both, and it is the only kind of
certificate that can be issued over DNS-01.

## Step three — the isolation

**The robot only accepts your address if it cannot reach the vendor cloud.**
This is the part that is not in any manual: if the vacuum can still open a
connection to `mqtt-eu-5.roborock.com`, it keeps going there, and your
server never sees a packet.

So the egress has to be blocked at the firewall, not just redirected in DNS.
Some models also try `8.8.8.8` directly and never reach the local server
until the WAN path is closed.

The router still has to serve NTP to that VLAN, or the robot's clock drifts
and its signatures are rejected.

## Step four — the onboarding

The robot forgets its cloud configuration with a **Wi-Fi reset** — hold the
two dock buttons, or the left and right buttons on the robot, for 3–5
seconds. *Not* a factory reset; a factory reset wipes the map too.

Then a second machine joins the robot's own hotspot and sends the
`cfgwifi` packet:

```sh
uv run start_onboarding.py --server api-vacuum.example.com \
    --ssid YOUR_SSID --password YOUR_PASSWORD \
    --timezone Europe/Madrid --cst CET-1CEST,M3.5.0,M10.5.0/3 \
    --country-domain eu
```

**Arm the driver before the reset** — the robot's AP window is short. And
expect **two to four cycles**: each cycle ends when the robot leaves AP
mode, and each one needs a fresh Wi-Fi reset. The robot's public key has to
be recovered before it will connect, and that takes samples from more than
one request.

What it does on a successful cycle, from the robot's own point of view:

```
GET  /region                      ← "where do I go?"
POST /nc                (nc_prepare) ← registers with our stack
POST /devices/<duid>/info
GET  /location
POST /f/c               (fw_check)
MQTT PUBLISH rr/d/i/<duid>/…  proto=rpc_response(102)
```

## Step five — the MQTT mapping

Four topics per device:

| Topic | Direction |
|---|---|
| `rr/d/i/{did}/{mqtt_user}` | device → server |
| `rr/d/o/{did}/{mqtt_user}` | server → device |
| `rr/m/i/{user}/{userid}/{duid}` | app → server |
| `rr/m/o/{user}/{userid}/{duid}` | server → app |

The bridge republishes `rr/d/i` → `rr/m/o` and `rr/m/i` → `rr/d/o`. That is
the whole trick: it lets the stock Roborock app and the stock Home
Assistant integration talk to a device they have never heard of.

---

## What is left afterwards

The stack mints **its own** account (`rriot.u/k/s`), its own MQTT
credentials and its own per-device local key. Nothing of the vendor's is
involved — not the map, not the account, not the credentials.

What you give up, and what you get:

| You give up | You get |
|---|---|
| the cloud's map relay | the map from the robot itself, over your own MQTT |
| the cloud's schedules | schedules that the **server** fires (see the schedule runner) |
| the cloud's firmware updates | nothing — firmware updates are not implemented |
| the cloud's camera relay | the camera, if you run a TURN relay |

And what you take on:

| You take on | Why |
|---|---|
| a name and a certificate | the robot validates both, strictly |
| the firewall rule that blocks the egress | without it the robot ignores you |
| the clock | the router has to serve NTP to that VLAN |
| a backup of `data/state/` | losing the device keys means re-onboarding by hand |
| watching the certificate | it expires, and nobody notices until the robot goes quiet |

---

## Read next

* [`server/docs/onboarding.md`](../server/docs/onboarding.md) — upstream's onboarding guide
* [`server/docs/installation.md`](../server/docs/installation.md) — the network requirements
* [`server/docs/known_limitations.md`](../server/docs/known_limitations.md) — what does **not** work
* [`server/docs/compatibility_reports.md`](../server/docs/compatibility_reports.md) — which models are proven with which certificate
* [`server/docs/technical_writeup.md`](../server/docs/technical_writeup.md) — the reverse engineering
