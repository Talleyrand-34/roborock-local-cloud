#!/usr/bin/env python3
"""Our own map server for the Roborock vacuum.

Why this exists
---------------
Home Assistant's official ``roborock`` integration serves the vacuum's map
image from the vendor cloud: the vacuum only ever hands the map over MQTT to
``ssl://mqtt-eu-5.roborock.com:8883`` and the cloud relays it to the app and
to the integration. The local protocol on TCP 58867 has no map geometry at
all -- ``GET_MAP_V1`` is acknowledged with ``"ok"`` and the image follows
afterwards over MQTT.

This service is our own consumer of that MQTT stream. It speaks the Roborock
protocol with the same ``roborock`` library Home Assistant uses, asks the
vacuum for its map, renders the PNG and serves it from our own address. The
Lovelace dashboard points at this service instead of at the cloud entity.

It is deliberately *not* a Home Assistant integration: the map stays ours and
keeps working even if the cloud integration is removed.

The broker
----------
The vacuum talks to a local Roborock Local Server, so the broker is ours
too. The account in ``config.json`` already names it; to point the service
somewhere else, set ``ROBOROCK_MQTT_HOST`` (and ``_PORT``, ``_TLS``,
``_CA``, ``_NO_VERIFY``). Unset, the service uses the broker the account
names.

Endpoints
---------
``GET /map/<flag>.png``  the rendered map of one floor (``0``, ``1``, ...)
``GET /map/current.png`` the map of the floor the robot is on
``GET /status.json``     what we know: flags, timestamps, errors
``GET /robot.json``      where the robot is, right now
``GET /refresh``         ask the robot for a fresh map right now (also POST)

Configuration
-------------
A JSON file (see ``config.example.json``) holding the account data that the
library needs. It contains the account tokens, so it must stay readable only
by the service account.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from aiohttp import web

from roborock.data import HomeData, UserData
from roborock.data.v1.v1_code_mappings import RoborockStateCode
from roborock.devices.cache import DeviceCache, InMemoryCache
from roborock.devices.device_manager import UserParams, create_web_api_wrapper
from roborock.devices.rpc.v1_channel import create_v1_channel
from roborock.devices.traits import v1
from roborock.exceptions import RoborockException
from roborock.map.map_parser import MapParser, MapParserConfig
from roborock.mqtt.roborock_session import create_lazy_mqtt_session
from roborock.protocol import create_mqtt_params

LOG = logging.getLogger("roborock-map")

CONFIG_PATH = os.environ.get("ROBOROCK_MAP_CONFIG", "/opt/roborock-map/config.json")
OUTPUT_DIR = Path(os.environ.get("ROBOROCK_MAP_DIR", "/opt/roborock-map/maps"))
HTTP_PORT = int(os.environ.get("ROBOROCK_MAP_PORT", "8099"))
REFRESH_INTERVAL = int(os.environ.get("ROBOROCK_MAP_REFRESH", "300"))
# Where the Roborock Local Server keeps its last-known state, one JSON file
# per robot. Empty disables the reader; the map server then falls back to the
# pose in the map blob.
LAST_KNOWN_DIR = os.environ.get("ROBOROCK_LAST_KNOWN_DIR", "")

# The broker to talk to. Empty means "the one the account points at" (the
# vendor cloud). Set them to talk to our own broker instead.
MQTT_HOST = os.environ.get("ROBOROCK_MQTT_HOST", "")
MQTT_PORT = int(os.environ.get("ROBOROCK_MQTT_PORT", "0")) or None
MQTT_TLS = os.environ.get("ROBOROCK_MQTT_TLS", "").lower() in ("1", "true", "yes")
# A CA bundle for a broker whose certificate is not publicly trusted - ours.
MQTT_CA = os.environ.get("ROBOROCK_MQTT_CA", "")
MQTT_NO_VERIFY = os.environ.get("ROBOROCK_MQTT_NO_VERIFY", "").lower() in ("1", "true", "yes")


class MapServer:
    """Keeps the rendered maps on disk and serves them over HTTP."""

    def __init__(self, config: dict[str, Any]) -> None:
        """Load the configuration and remember where the maps live."""
        self._config = config
        self._duid: str = config["duid"]
        self._output = OUTPUT_DIR
        self._output.mkdir(parents=True, exist_ok=True)
        self._maps: dict[int, dict[str, Any]] = {}
        self._current_flag: int | None = None
        self._last_error: str | None = None
        self._last_attempt: float | None = None
        self._traits: Any = None
        self._refresh_lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Roborock plumbing
    # ------------------------------------------------------------------

    async def async_setup(self) -> None:
        """Build the Roborock traits for our device."""
        user_data = UserData.from_dict(self._config["user_data"])
        home_data = HomeData.from_dict(self._config["home_data"])

        device = next(d for d in home_data.devices if d.duid == self._duid)
        product = next(p for p in home_data.products if p.id == device.product_id)

        user_params = UserParams(
            username=self._config["username"],
            user_data=user_data,
            base_url=self._config["base_url"],
        )
        mqtt_params = create_mqtt_params(user_data.rriot)
        if MQTT_HOST:
            # Our own broker instead of the vendor's.
            mqtt_params.host = MQTT_HOST
            mqtt_params.port = MQTT_PORT or 8883
            mqtt_params.tls = MQTT_TLS
            mqtt_params.verify_tls = not MQTT_NO_VERIFY
            LOG.info("using our own broker %s:%s", mqtt_params.host, mqtt_params.port)
        mqtt_session = await create_lazy_mqtt_session(mqtt_params)

        cache = InMemoryCache()
        device_cache = DeviceCache(device.duid, cache)
        channel = create_v1_channel(
            user_data, mqtt_params, mqtt_session, device, device_cache
        )
        web_api = create_web_api_wrapper(user_params, cache=cache)

        self._traits = v1.create(
            device.duid,
            product,
            home_data,
            channel.rpc_channel,
            channel.mqtt_rpc_channel,
            channel.map_rpc_channel,
            channel.blob_rpc_channel,
            channel.add_dps_listener,
            web_api,
            device_cache=device_cache,
            map_parser_config=MapParserConfig(),
        )
        LOG.info("traits ready for %s (%s)", device.name, product.model)

    def _describe(self, content: Any) -> dict[str, Any]:
        """Describe what the robot told us about itself on this map."""
        data = getattr(content, "map_data", None)
        if data is None:
            return {}
        position = getattr(data, "vacuum_position", None)
        charger = getattr(data, "charger", None)
        path = getattr(data, "path", None)
        # `path` is a Path object with a list of points, not a plain list.
        points = getattr(path, "points", None)
        return {
            "position": position.as_dict() if position else None,
            "room": getattr(data, "vacuum_room", None),
            "room_name": getattr(data, "vacuum_room_name", None),
            "charger": charger.as_dict() if charger else None,
            "path_points": len(points) if points else 0,
            "map_name": getattr(data, "map_name", None),
        }

    def _restore_maps(self) -> int:
        """Put the maps we already have on disk back into the index.

        Without this a restart empties the index, and the map entities stay
        empty until the next refresh -- up to five minutes, and longer when
        the robot is asleep and does not answer. The raw blob of every map is
        on disk, so it can be parsed again at startup.
        """
        restored = 0
        for raw_path in sorted(self._output.glob("map-*.bin")):
            flag = raw_path.stem.split("-")[-1]
            if not flag.isdigit():
                continue
            png_path = self._output / f"map-{flag}.png"
            if not png_path.exists():
                continue
            try:
                parsed = MapParser(MapParserConfig()).parse(raw_path.read_bytes())
            except Exception as err:  # noqa: BLE001 - a bad blob must not stop the server
                LOG.warning("could not restore map %s: %s", flag, err)
                continue
            if parsed is None:
                continue
            self._maps[int(flag)] = {
                "flag": int(flag),
                "bytes": png_path.stat().st_size,
                "updated": png_path.stat().st_mtime,
                "path": str(png_path),
                "raw_path": str(raw_path),
                **self._describe(parsed),
            }
            restored += 1
        if restored:
            LOG.info("restored %d map(s) from disk: %s", restored, sorted(self._maps))
        return restored

    async def async_refresh(self) -> bool:
        """Ask the robot for its maps and render them. Returns True on success."""
        async with self._refresh_lock:
            self._last_attempt = time.time()
            try:
                home = self._traits.home
                # The maps trait derives the active map from the status
                # trait, so the status has to be current before anything else.
                await self._traits.status.refresh()
                try:
                    await home.discover_home()
                except RoborockException as err:
                    # discover_home() switches maps, which the robot refuses
                    # while it is busy. The current map can still be refreshed.
                    LOG.info("discover_home failed (%s), refreshing current map only", err)
                await home.refresh()
            except Exception as err:  # noqa: BLE001 - we want to survive anything
                self._last_error = f"{type(err).__name__}: {err}"
                LOG.warning("map refresh failed: %s", self._last_error, exc_info=True)
                return False

            contents = home.home_map_content or {}
            current = home.current_map_data
            self._current_flag = getattr(current, "map_flag", None)
            if self._current_flag is None:
                self._current_flag = home._maps_trait.current_map  # noqa: SLF001
            LOG.info(
                "home refresh done: map_info=%s current_map=%s content_flags=%s",
                sorted((home.home_map_info or {}).keys()),
                self._current_flag,
                sorted(contents),
            )
            for flag, content in contents.items():
                LOG.info(
                    "  map %s: image=%s raw=%s",
                    flag,
                    len(content.image_content) if content.image_content else None,
                    len(content.raw_api_response) if content.raw_api_response else None,
                )

            changed = False
            for flag, content in contents.items():
                image = content.image_content
                if not image:
                    continue
                path = self._output / f"map-{flag}.png"
                raw_path = self._output / f"map-{flag}.bin"
                if content.raw_api_response and (
                    not raw_path.exists()
                    or raw_path.read_bytes() != content.raw_api_response
                ):
                    raw_path.write_bytes(content.raw_api_response)
                # Keep the timestamp of the last *change*, so the consumers do
                # not re-download an unchanged map on every refresh.
                if not path.exists() or path.read_bytes() != image:
                    path.write_bytes(image)
                    changed = True
                    stamp = time.time()
                else:
                    stamp = self._maps.get(int(flag), {}).get("updated", time.time())
                self._maps[int(flag)] = {
                    "flag": int(flag),
                    "bytes": len(image),
                    "updated": stamp,
                    "path": str(path),
                    "raw_path": str(self._output / f"map-{flag}.bin"),
                    **self._describe(content),
                }
            if changed:
                LOG.info("rendered %d map(s): %s", len(self._maps), sorted(self._maps))
            self._last_error = None
            return True

    def _robot_state(self) -> dict[str, Any]:
        """Where the robot is right now: its state and the floor it is on."""
        status = getattr(self._traits, "status", None)
        floor = self._current_flag
        names = self._config.get("map_names") or []
        floor_name = names[floor] if isinstance(floor, int) and 0 <= floor < len(names) else None
        state = getattr(status, "state", None)
        state_name = None
        if isinstance(state, RoborockStateCode):
            state_name = state.name
            state = state.value
        elif isinstance(state, int):
            try:
                state_name = RoborockStateCode(state).name
            except ValueError:
                state_name = None
        return {
            "state": state,
            "state_name": state_name,
            "battery": getattr(status, "battery", None),
            "in_cleaning": getattr(status, "in_cleaning", None),
            "map_present": getattr(status, "map_present", None),
            "map_status": getattr(status, "map_status", None),
            "charge_status": getattr(status, "charge_status", None),
            "clean_percent": getattr(status, "clean_percent", None),
            "dock_error_status": getattr(status, "dock_error_status", None),
            "floor": floor,
            "floor_name": floor_name,
        }

    async def async_loop(self) -> None:
        """Refresh the maps periodically."""
        while True:
            try:
                await self.async_refresh()
            except Exception as err:  # noqa: BLE001 - the loop must not die
                LOG.warning("refresh loop error: %s", err)
            await asyncio.sleep(REFRESH_INTERVAL)

    # ------------------------------------------------------------------
    # HTTP
    # ------------------------------------------------------------------

    def _current_map(self) -> dict[str, Any] | None:
        if self._current_flag is None:
            return None
        return self._maps.get(self._current_flag)

    async def handle_robot(self, _: web.Request) -> web.Response:
        """Where the robot is: its pose, the room and the floor it is on."""
        robot = self._robot_state()
        current = self._maps.get(self._current_flag) or {}
        robot["position"] = current.get("position")
        robot["room"] = current.get("room")
        robot["room_name"] = current.get("room_name")
        robot["charger"] = current.get("charger")
        robot["map_url"] = f"/map/{self._current_flag}.png" if self._current_flag is not None else None
        robot["updated"] = current.get("updated")
        # The stack keeps a last-known state per robot and refreshes it on
        # every status push; the map blob only carries a pose that is as old
        # as the last map update. Prefer the live one.
        live = self._last_known()
        if live:
            robot["position"] = live.get("position", robot["position"])
            robot["charger"] = live.get("charger", robot["charger"])
            robot["last_seen_at"] = live.get("last_seen_at")
            robot["offline_at"] = live.get("offline_at")
            robot["position_source"] = "stack"
        else:
            robot["position_source"] = "map"
        return web.json_response(robot)

    def _last_known(self) -> dict[str, Any]:
        """The stack's last-known state for this robot, if it is there.

        The Roborock Local Server writes one JSON file per robot under its
        runtime directory. It is written by the stack, so this reader stays
        tolerant: a missing file, a truncated file or a changed shape must
        never take the map server down.
        """
        if not LAST_KNOWN_DIR:
            return {}
        path = Path(LAST_KNOWN_DIR) / f"{self._duid}.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        position = data.get("position") or {}
        robot_pose = position.get("robot") or {}
        charger_pose = position.get("charger") or {}
        out: dict[str, Any] = {
            "last_seen_at": data.get("last_seen_at"),
            "offline_at": data.get("offline_at"),
        }
        if robot_pose:
            out["position"] = {
                "x": robot_pose.get("x"),
                "y": robot_pose.get("y"),
                "a": robot_pose.get("angle"),
            }
        if charger_pose:
            out["charger"] = {
                "x": charger_pose.get("x"),
                "y": charger_pose.get("y"),
                "a": charger_pose.get("angle"),
            }
        return out

    async def handle_status(self, _: web.Request) -> web.Response:
        """Return what we know about the maps."""
        return web.json_response(
            {
                "duid": self._duid,
                "maps": sorted(self._maps.values(), key=lambda m: m["flag"]),
                "current_map": self._current_flag,
                "robot": self._robot_state(),
                "last_refresh": self._last_attempt,
                "last_error": self._last_error,
                "refresh_interval": REFRESH_INTERVAL,
            }
        )

    async def handle_map(self, request: web.Request) -> web.Response:
        """Serve one rendered map."""
        raw = request.match_info.get("flag", "current")
        if raw == "current":
            current = self._current_map()
            if current is None:
                return web.Response(status=404, text="no current map\n")
            path = Path(current["path"])
        else:
            try:
                flag = int(raw)
            except ValueError:
                return web.Response(status=400, text="flag must be an integer\n")
            entry = self._maps.get(flag)
            if entry is None:
                return web.Response(status=404, text=f"no map {flag}\n")
            path = Path(entry["path"])

        if not path.exists():
            return web.Response(status=404, text="map file missing\n")
        return web.Response(
            body=path.read_bytes(),
            content_type="image/png",
            headers={"Cache-Control": "no-cache"},
        )

    async def handle_refresh(self, _: web.Request) -> web.Response:
        """Force a refresh and report the outcome."""
        ok = await self.async_refresh()
        return web.json_response(
            {"ok": ok, "maps": sorted(self._maps), "error": self._last_error},
            status=200 if ok else 502,
        )

    def build_app(self) -> web.Application:
        """Build the aiohttp application."""
        app = web.Application()
        app.router.add_get("/status.json", self.handle_status)
        app.router.add_get("/robot.json", self.handle_robot)
        app.router.add_get("/map/{flag}.png", self.handle_map)
        app.router.add_get("/map/current.png", self.handle_map)
        app.router.add_get("/refresh", self.handle_refresh)
        app.router.add_post("/refresh", self.handle_refresh)
        return app


async def async_main() -> None:
    """Run the map server."""
    logging.basicConfig(
        level=os.environ.get("ROBOROCK_MAP_LOGLEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    with open(CONFIG_PATH, encoding="utf-8") as handle:
        config = json.load(handle)

    server = MapServer(config)
    await server.async_setup()
    # Serve what we already have while the first refresh is still running.
    server._restore_maps()  # noqa: SLF001 - same class, deliberate

    runner = web.AppRunner(server.build_app())
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", HTTP_PORT)
    await site.start()
    LOG.info("serving maps on http://0.0.0.0:%s/map/current.png", HTTP_PORT)

    await server.async_loop()


if __name__ == "__main__":
    try:
        asyncio.run(async_main())
    except KeyboardInterrupt:
        pass
