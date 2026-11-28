#!/usr/bin/env python3
"""Raw TCP splice proxy for the Roborock vacuum's MQTT uplink.

    ⚠ THIS IS THE PRE-DECLOUD PATH. DO NOT DEPLOY IT.
    ⚠ It forwards the robot's MQTT traffic to the **vendor** broker. It is
    ⚠ kept for the record — it is how the map was fetched before the robot
    ⚠ was re-onboarded onto our own stack — and because it explains *why*
    ⚠ the decloud needed the RSA modulus recovery at all: as long as the
    ⚠ robot talked to Roborock's broker, the map came from Roborock's cloud.
    ⚠ The live setup is the Roborock Local Server in ../server/ and the map
    ⚑ server in this directory; the splice unit was removed on 2026-11-17.

Why this exists
---------------
The Roborock vacuum only ever delivers its map image over MQTT to the vendor
broker (``ssl://mqtt-eu-5.roborock.com:8883``). The local protocol on
TCP 58867 has no map geometry at all -- ``GET_MAP_V1`` is acknowledged with
``"ok"`` and the image is pushed afterwards over MQTT.

The vacuum's internet egress is blocked on purpose, so it cannot reach
that broker. Two ways around it:

* **unblock the egress** -- lets the device talk to the whole internet again,
  which is exactly what the rule is there to prevent;
* **splice it** (this file) -- the device resolves the broker name to *our*
  address and we forward the raw TCP stream to the real broker.

Splicing is deliberately *not* a TLS man-in-the-middle. The vacuum validates
the broker certificate against its own trust store, so a proxy that terminates
TLS gets rejected with ``tlsv1 alert unknown ca`` (verified 2026-11-16).
Splicing keeps the TLS session end-to-end between the vacuum and the real
broker: the vacuum sees the genuine certificate for
``mqtt-eu-5.roborock.com`` and is happy.

The consequence is that the vacuum's *only* reachable address is the one we
give it -- it cannot reach anything else on the internet, and the blocked
egress rule stays untouched.

The upstream address is resolved through an explicit public resolver
(``1.1.1.1``) rather than the local DNS, because our own Pi-hole override
points the broker name at this host. Resolving it locally would make the
proxy connect to itself.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import subprocess

LOG = logging.getLogger("roborock-mqtt-splice")

LISTEN_HOST = os.environ.get("LISTEN_HOST", "0.0.0.0")
LISTEN_PORT = int(os.environ.get("LISTEN_PORT", "8883"))
UPSTREAM_NAME = os.environ.get("UPSTREAM_NAME", "mqtt-eu-5.roborock.com")
UPSTREAM_PORT = int(os.environ.get("UPSTREAM_PORT", "8883"))
RESOLVER = os.environ.get("RESOLVER", "1.1.1.1")
CONNECT_TIMEOUT = float(os.environ.get("CONNECT_TIMEOUT", "10"))


def upstream_addresses() -> list[str]:
    """Return the A records of the upstream broker, via the public resolver."""
    try:
        out = subprocess.run(
            ["dig", "+short", f"@{RESOLVER}", UPSTREAM_NAME],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError) as err:
        LOG.warning("could not run dig: %s", err)
        return []

    addresses = []
    for line in out.splitlines():
        candidate = line.strip()
        if not candidate or candidate.endswith("."):
            # CNAME or empty line
            continue
        try:
            socket.inet_aton(candidate)
        except OSError:
            continue
        addresses.append(candidate)
    return addresses


async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, tag: str) -> None:
    """Forward bytes from one side of the connection to the other."""
    try:
        while True:
            data = await reader.read(65536)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError, OSError):
        pass
    finally:
        try:
            writer.close()
        except OSError:
            pass


async def handle(client_reader, client_writer) -> None:
    """Splice one client connection through to the real broker."""
    peer = client_writer.get_extra_info("peername")
    upstream = None
    for address in upstream_addresses():
        try:
            upstream = await asyncio.wait_for(
                asyncio.open_connection(address, UPSTREAM_PORT), timeout=CONNECT_TIMEOUT
            )
            LOG.info("client %s spliced to %s:%s", peer, address, UPSTREAM_PORT)
            break
        except (OSError, asyncio.TimeoutError) as err:
            LOG.warning("upstream %s:%s unusable: %s", address, UPSTREAM_PORT, err)
    if upstream is None:
        LOG.error("no usable upstream for %s, closing", peer)
        client_writer.close()
        return

    upstream_reader, upstream_writer = upstream
    await asyncio.gather(
        pipe(client_reader, upstream_writer, "client->upstream"),
        pipe(upstream_reader, client_writer, "upstream->client"),
        return_exceptions=True,
    )


async def main() -> None:
    """Run the splice proxy until cancelled."""
    server = await asyncio.start_server(handle, LISTEN_HOST, LISTEN_PORT)
    addresses = ", ".join(upstream_addresses())
    LOG.info(
        "splicing %s:%s -> %s:%s (upstream %s)",
        LISTEN_HOST,
        LISTEN_PORT,
        UPSTREAM_NAME,
        UPSTREAM_PORT,
        addresses or "<unresolved>",
    )
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
