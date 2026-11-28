#!/usr/bin/env python3
"""A stand-in for the Roborock vacuum, for developing our own cloud.

The real robot cannot talk to our broker yet: it validates the broker
certificate against the trust store inside its firmware and rejects ours
with ``tlsv1 alert unknown ca``. That is what the firmware overwrite is for.

This simulator closes the loop in the meantime. It speaks the same V1
protocol as the robot - same topics, same framing, same encryption with the
device key - and answers the requests our cloud service makes, so the whole
path (our broker -> our cloud service -> the map renderer -> Home Assistant)
can be exercised without the robot.

It answers:

============================  ==========================================
``get_status``               the battery, the state, ``map_status`` …
``get_multi_maps_list``      the map list with its floors and rooms
``get_room_mapping``         the rooms of the active map
``get_map_v1``               a real map blob (the one the robot produced)
``get_consumable``           the brush/filter hours
``get_clean_summary``        the lifetime counters
============================  ==========================================

Usage::

    ROS_MQTT_HOST=127.0.0.1 ROS_MQTT_PORT=8884 \
    ROS_MQTT_TLS=1 ROS_MQTT_NO_VERIFY=1 \
    ROS_CONFIG=/opt/roborock-cloud/config.json \
    ./device-simulator.py
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import json
import os
import struct
import time
from typing import Any

from roborock.protocol import Utils, create_mqtt_decoder, create_mqtt_encoder
from roborock.roborock_message import RoborockMessage, RoborockMessageProtocol

CONFIG_PATH = os.environ.get("ROS_CONFIG", "/opt/roborock-cloud/config.json")
MQTT_HOST = os.environ.get("ROS_MQTT_HOST", "127.0.0.1")
MQTT_PORT = int(os.environ.get("ROS_MQTT_PORT", "8884"))
MQTT_TLS = os.environ.get("ROS_MQTT_TLS", "0") == "1"
MQTT_USER = os.environ.get("ROS_MQTT_USER", "")
MQTT_PASS = os.environ.get("ROS_MQTT_PASS", "")


def md5hex(value: str) -> str:
    """Return the hex md5 of a string."""
    return hashlib.md5(value.encode()).hexdigest()


class Simulator:
    """Answers the requests of our cloud service the way the robot would."""

    def __init__(self, config: dict[str, Any]) -> None:
        """Load the account data and the answers."""
        self._config = config
        rriot = config["user_data"]["rriot"]
        self._u = rriot["u"]
        self._k = rriot["k"]
        self._s = rriot["s"]
        self._duid = config["duid"]
        self._local_key = config["local_key"]
        self._mqtt_user = md5hex(self._u + ":" + self._k)[2:10]
        self._mqtt_pass = md5hex(self._s + ":" + self._k)[16:]
        self._decoder = create_mqtt_decoder(self._local_key)
        self._encoder = create_mqtt_encoder(self._local_key)
        self._map_blob = base64.b64decode(config["map_blob_base64"]) if config.get("map_blob_base64") else None
        self._topic_in = f"rr/m/i/{self._u}/{self._mqtt_user}/{self._duid}"
        self._topic_out = f"rr/m/o/{self._u}/{self._mqtt_user}/{self._duid}"
        self._state = {
            "msg_ver": 2,
            "msg_seq": int(time.time() * 1000) % 10**13,
            "state": 8,
            "battery": 87,
            "clean_time": 5959,
            "clean_area": 77340000,
            "error_code": 0,
            "map_present": 1,
            "in_cleaning": 0,
            "in_returning": 0,
            "in_fresh_state": 1,
            "map_status": 3,
            "charge_status": 1,
            "fan_power": 102,
            "water_box_mode": 235,
            "dock_type": 41,
        }

    # -- the answers ----------------------------------------------------

    def _answer(self, method: str) -> Any:
        """Return the result of a request."""
        if method == "get_status":
            return [dict(self._state)]
        if method == "get_multi_maps_list":
            return [
                {
                    "max_multi_map": 4,
                    "max_bak_map": 1,
                    "multi_map_count": 1,
                    "map_info": [
                        {
                            "mapFlag": 0,
                            "add_time": int(time.time()),
                            "length": 0,
                            "name": "",
                            "remind": 1,
                            "bak_maps": [],
                            "rooms": [
                                {"id": 1, "tag": -1, "iot_name_id": "", "iot_name": "Room"},
                                {"id": 2, "tag": -1, "iot_name_id": "", "iot_name": "Room"},
                            ],
                            "furnitures": [],
                        }
                    ],
                }
            ]
        if method == "get_room_mapping":
            # The format is a list of [segment_id, iot_id] pairs. The real robot
            # answers with an empty list and takes the room names from the map
            # list instead.
            return []
        if method == "get_consumable":
            return [{"main_brush_work_time": 120, "side_brush_work_time": 90, "filter_work_time": 60}]
        if method == "get_clean_summary":
            return [{"clean_time": 5959, "clean_area": 77340000, "clean_count": 42}]
        if method == "get_map_v1":
            return self._map_blob if self._map_blob else ["ok"]
        return []

    def _reply(self, request: dict[str, Any]) -> bytes | None:
        """Build the answer to a request."""
        request_id = request.get("id")
        method = request.get("method") or request.get("cmd") or ""
        if request_id is None:
            return None
        security = request.get("security") or {}
        if method == "get_map_v1" and self._map_blob:
            return self._map_reply(request_id, security)
        result = self._answer(method)
        payload = {
            "t": int(time.time()),
            "dps": {"102": json.dumps({"id": request_id, "result": result})},
        }
        message = RoborockMessage(
            protocol=RoborockMessageProtocol.RPC_RESPONSE,
            payload=json.dumps(payload).encode(),
            seq=1,
        )
        return self._encoder(message)

    def _map_reply(self, request_id: int, security: dict[str, Any]) -> bytes | None:
        """Build the binary map answer.

        The map does not travel as JSON: the answer is a 24 byte header
        followed by the gzip-compressed and AES-CBC encrypted map blob. The
        header carries the endpoint (the one the request used) and the
        request id.
        """
        endpoint = security.get("endpoint")
        nonce = security.get("nonce")
        if not endpoint or not nonce:
            print("map request without a security envelope, answering ok", flush=True)
            return self._reply_json(request_id, ["ok"])
        try:
            token = bytes.fromhex(nonce)
            body = Utils.encrypt_cbc(gzip.compress(self._map_blob), token)
        except Exception as err:  # noqa: BLE001
            print(f"could not encrypt the map: {err}", flush=True)
            return None
        header = struct.pack("<8s8sH6s", endpoint.encode(), b"\x00" * 8, request_id, b"\x00" * 6)
        message = RoborockMessage(
            protocol=RoborockMessageProtocol.MAP_RESPONSE,
            payload=header + body,
            seq=1,
        )
        return self._encoder(message)

    def _reply_json(self, request_id: int, result: Any) -> bytes:
        """Build a plain JSON answer."""
        payload = {
            "t": int(time.time()),
            "dps": {"102": json.dumps({"id": request_id, "result": result})},
        }
        message = RoborockMessage(
            protocol=RoborockMessageProtocol.RPC_RESPONSE,
            payload=json.dumps(payload).encode(),
            seq=1,
        )
        return self._encoder(message)

    # -- the loop -------------------------------------------------------

    async def run(self) -> None:
        """Connect to the broker and answer forever."""
        import aiomqtt

        tls_params = None
        if MQTT_TLS:
            import ssl

            from aiomqtt.client import TLSParameters

            tls_params = TLSParameters(cert_reqs=ssl.CERT_NONE)

        async with aiomqtt.Client(
            hostname=MQTT_HOST,
            port=MQTT_PORT,
            username=MQTT_USER or self._mqtt_user,
            password=MQTT_PASS or self._mqtt_pass,
            protocol=aiomqtt.ProtocolVersion.V5,
            tls_params=tls_params,
        ) as client:
            await client.subscribe(self._topic_in)
            print(f"simulator connected, answering on {self._topic_out}", flush=True)
            async for message in client.messages:
                try:
                    decoded = self._decoder(message.payload)
                except Exception as err:  # noqa: BLE001
                    print(f"could not decode a message: {err}", flush=True)
                    continue
                for msg in decoded:
                    try:
                        request = json.loads(msg.payload)
                    except Exception:
                        continue
                    # The cloud wraps the actual request in dps.
                    for raw in (request.get("dps") or {}).values():
                        try:
                            inner = json.loads(raw)
                        except Exception:
                            continue
                        if isinstance(inner, str):
                            try:
                                inner = json.loads(inner)
                            except Exception:
                                continue
                        if not isinstance(inner, dict):
                            continue
                        method = inner.get("method") or inner.get("cmd") or ""
                        print(f"request {inner.get('id')}: {method}", flush=True)
                        answer = self._reply(inner)
                        if answer is not None:
                            await client.publish(self._topic_out, answer)


async def main() -> None:
    """Run the simulator."""
    with open(CONFIG_PATH, encoding="utf-8") as handle:
        config = json.load(handle)
    await Simulator(config).run()


if __name__ == "__main__":
    asyncio.run(main())
