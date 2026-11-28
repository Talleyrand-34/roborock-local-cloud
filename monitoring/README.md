# `monitoring/` — watching your own stack

The vacuum talks to nobody but the stack, and the stack talks to nobody but
the vacuum. If either one dies, the robot is deaf — and nobody notices
until someone tries to clean.

This is an exporter that watches the whole chain and publishes it as
Prometheus metrics.

## What it measures

| Metric | What it means |
|---|---|
| `roborock_up{endpoint="stack"}` | the HTTPS API of the stack answers |
| `roborock_up{endpoint="mqtt"}` | the MQTT/TLS listener accepts a connection |
| `roborock_up{endpoint="map"}` | the map server answers |
| `roborock_robot_connected` | the stack still hears from the robot |
| `roborock_robot_battery` | the battery the robot reports |
| `roborock_robot_state{state_name=…}` | the robot's state (2 = on the dock, 5 = cleaning, …) |
| `roborock_robot_last_seen_seconds` | how long ago the robot last spoke |
| `roborock_certificate_expires_in_seconds` | **when the TLS certificate expires** |
| `roborock_maps` | how many floors the map server knows |
| `roborock_map_age_seconds` | how old the newest rendered map is |

The certificate is the deadline that matters: the robot validates the chain
against the trust store in its firmware, so an expired certificate means a
deaf robot and a re-onboarding by hand.

**No credential is needed.** The stack's bootstrap route answers without a
token, the certificate is public, and the map server is unauthenticated on
the LAN.

## Configuration

| Variable | Default | What |
|---|---|---|
| `ROBOROCK_STACK_HOST` | `api-vacuum.example.com` | the name the stack is served under — **the real one**, the certificate is checked against it |
| `ROBOROCK_STACK_PORT` | `555` | the HTTPS port |
| `ROBOROCK_MQTT_PORT` | `8881` | the MQTT/TLS port |
| `ROBOROCK_MAP_SERVER` | `http://127.0.0.1:8099` | the map server |
| `ROBOROCK_TIMEOUT` | `25` | seconds per probe |
| `ROBOROCK_LISTEN` | `0.0.0.0:9995` | where to serve the metrics |

The timeout is generous on purpose: the stack often lives on a container
whose disk is shared with something else, and a TLS handshake there can take
longer than the eight seconds that are usual for a local service. A timeout
that is too short turns a slow stack into a "the stack is down" alert.

## Deploying it

```sh
sh monitoring/deploy.sh <host> [ssh-key]
```

Stdlib only — no pip, no virtualenv.

The scrape goes into Alloy (or Prometheus):

```
prometheus.scrape "roborock" {
  targets         = [{ "__address__" = "localhost:9995", instance = "vacuum" }]
  metrics_path    = "/metrics"
  job_name        = "roborock"
  scrape_interval = "30s"
  scrape_timeout  = "15s"
  forward_to      = [prometheus.remote_write.mimir.receiver]
}
```

## The alerts worth having

| Rule | Fires when |
|---|---|
| the stack is down | `roborock_up{endpoint=~"stack|map"} == 0` for 10 minutes |
| the robot is silent | `roborock_robot_last_seen_seconds > 21600` |
| **the certificate expires** | `roborock_certificate_expires_in_seconds < 1814400` (21 days) |

The third one is the one that saves an afternoon: it is the difference
between "renew the certificate" and "the vacuum is deaf and nobody knows
why".
