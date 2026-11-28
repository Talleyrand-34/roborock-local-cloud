# `map/` — our own map for the vacuum

The vacuum has no map geometry in its local protocol: `GET_MAP_V1` is
acknowledged with `"ok"` and the image itself arrives over MQTT afterwards.
The official Home Assistant integration therefore serves the map from the
vendor cloud, which relays it.

These files make the map ours: a server that speaks the Roborock protocol
with the same library Home Assistant uses, renders the PNG and serves it.

| File | What it is |
|---|---|
| `roborock-map-server.py` | the map server: talks Roborock over MQTT, renders the PNG, serves it over HTTP |
| `ha-image-platform.py` | the Home Assistant `image` platform that mirrors the server into HA |
| `install-image-platform.sh` | guest-side installer for the platform (it runs inside the HAOS guest) |
| `update-dashboard.sh` | guest-side script that points the Lovelace dashboard at our entities |
| `deploy-ha-image-platform.sh` | the wrapper that pushes all of it into the HAOS guest and restarts Home Assistant |
| `config.example.json` | the shape of the configuration file, with placeholders |
| `roborock-mqtt-splice.py` | ⚠ **the pre-decloud path — do not deploy it.** It forwards the robot's MQTT traffic to the **vendor** broker. It is kept for the record and because it explains why the decloud needed the RSA modulus recovery at all |

## Where it runs

```
roborock-map.service           :8099   the map server
```

The map server talks to the broker the **account** names — which, with the
stack in place, is our own broker. To point it somewhere else, set
`ROBOROCK_MQTT_HOST` (and `_PORT`, `_TLS`, `_CA`, `_NO_VERIFY`).

## The endpoints

```
GET /map/<flag>.png    the rendered map of one floor
GET /map/current.png   the map of the floor the robot is on
GET /status.json       the maps, the robot state and the last error
GET /robot.json        where the robot is, right now
GET /refresh           ask the robot for a fresh map now
```

`/robot.json` is the interesting one:

```json
{"state": 2, "state_name": "charger_disconnected", "battery": 99,
 "floor": 0, "floor_name": "Floor 1", "map_status": 3,
 "position": {"x": 29548, "y": 30743, "a": -86},
 "room": 5, "charger": {"x": 29537, "y": 30920, "a": -87},
 "map_url": "/map/0.png"}
```

### Where the three things come from

| Thing | Where it comes from |
|---|---|
| **the map** | the robot pushes a map blob over MQTT; the server renders it with the library's `MapParser` and refreshes every 5 minutes |
| **the position** | the blob itself carries the robot's pose (`vacuum_position`: x, y, heading) — the renderer draws the robot marker from it, so the marker on the map *is* the position |
| **the floor** | `map_status` in the status: the upper bits are the active map flag (`map_status >> 2`). The robot reports it, so the floor follows the robot automatically. The friendly names come from the `map_names` option |

The raw blob is kept next to the PNG (`maps/map-<flag>.bin`) — it is the
only source of the pose, the room and the cleaned path.

### What is *not* there

* **Room names.** The blob has the room *ids* (`room: 5`) but no names —
  the names live in the cloud. The stack keeps them for the rooms it
  imported, so the robot's segments are still "Room 1..9" until a **cloud
  import** brings the real names.
* **A live position while it cleans.** The pose is a snapshot from the last
  map push, so it moves in the robot's own map-update steps.

  > The stack itself now keeps a **last-known state** per robot — status,
  > battery, position and the room table — and serves it at
  > `/user/devices/<duid>/last_known`. That is the place to read a position
  > from while the robot is moving.

## Setup from scratch

```sh
# 1. the libraries
python3 -m venv /opt/roborock-map/venv
/opt/roborock-map/venv/bin/pip install "python-roborock==7.12.0" "vacuum-map-parser-roborock==0.1.5"

# 2. the configuration (contains the account tokens)
cp config.example.json /opt/roborock-map/config.json && chmod 600 /opt/roborock-map/config.json

# 3. the unit
install -m 644 roborock-map-server.py /opt/roborock-map/
```

`config.json` needs `username`, `base_url`, `user_data` (the account's
`rriot` block), `home_data` (the device list), `duid`, `local_key` and
`product_id`. It is exported out of Home Assistant's own storage; the point
is that the service needs the account's MQTT credentials and the device
list, nothing else.

**It is a secret file** — it holds the account tokens.

## The Home Assistant side

```sh
sh deploy-ha-image-platform.sh ~/.ssh/localinfra <pve-host> http://<map-server>:8099
```

The platform is installed into the `roborock_local` custom component, the
`map_server` option is set, Home Assistant is restarted and the dashboard is
pointed at our own entities.

## Notes

* The upstream broker address is resolved with `1.1.1.1`, not with the local
  DNS, in the old splice setup — our own DNS override pointed the broker
  name at the splicing host, so resolving it locally would have made the
  proxy talk to itself.
* The map server refreshes every five minutes and also on `GET /refresh`.
* `GET /status.json` is the quickest way to see whether the last refresh
  worked.
