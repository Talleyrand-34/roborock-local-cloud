#!/usr/bin/env python3
"""roborock exporter — the vacuum's own cloud as Prometheus metrics.

The vacuum talks to nobody but the local Roborock stack, and the stack talks
to nobody but the vacuum. If either one dies, the robot is deaf and nobody
notices until someone tries to clean. This exporter watches the whole chain
and publishes the result:

    stack      the HTTPS API of the Roborock Local Server (:555)
    mqtt       the MQTT/TLS listener of the stack (:8881)
    map        our own map server (:8099) — it is what Home Assistant reads

and, from the map server's answer, the robot itself:

    connected  whether the stack still hears from the robot
    battery    the battery the robot reports
    state      the robot's state (2 = on the dock, 5 = cleaning, ...)
    last_seen  how long ago the robot last spoke

It also reports **when the certificate expires**. That is the deadline that
takes the vacuum offline: the robot validates the chain against the trust
store in its firmware, so an expired certificate means a deaf robot and a
re-onboarding by hand.

Nothing here needs a credential. The stack's bootstrap route answers without
a token, the certificate is public, and the map server is unauthenticated on
the LAN. Stdlib only, like the other collectors in this repository.

Usage:
    ./collector.py [--listen 0.0.0.0:9996] [--interval 30] [--once]
"""
import argparse
import calendar
import datetime
import json
import os
import socket
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_LISTEN = "0.0.0.0:9995"
DEFAULT_INTERVAL = 30

# The stack and the map server, as they are reachable from the monitoring
# host. The stack's name is a real DNS name because the certificate is
# checked against the name it was issued for.
STACK_HOST = os.environ.get("ROBOROCK_STACK_HOST", "api-vacuum.example.com")
STACK_PORT = int(os.environ.get("ROBOROCK_STACK_PORT", "555"))
MQTT_PORT = int(os.environ.get("ROBOROCK_MQTT_PORT", "8881"))
MAP_SERVER = os.environ.get("ROBOROCK_MAP_SERVER", "http://127.0.0.1:8099")
# The stack lives on a container whose disk is shared with a Ceph recovery,
# and a TLS handshake there can take longer than the eight seconds that are
# usual for a local service. A timeout that is too short turns a slow stack
# into a "the stack is down" alert, which is worse than no alert.
TIMEOUT = float(os.environ.get("ROBOROCK_TIMEOUT", "25"))

ROBOT_STATE_NAMES = {
    0: "unknown",
    1: "starting",
    2: "charger_disconnected",
    3: "charging",
    4: "charging_problem",
    5: "cleaning",
    6: "returning_home",
    7: "manual_mode",
    8: "charging_paused",
    9: "spot_cleaning",
    10: "error",
    11: "shutting_down",
    12: "updating",
    13: "docking",
    14: "going_to_target",
    15: "zoned_cleaning",
    22: "segment_cleaning",
    23: "washing_mop",
    26: "going_to_wash_towel",
}


def probe(url, timeout=None, expect_status=None):
    """Return (ok, status_code, duration_seconds, error, body)."""
    timeout = TIMEOUT if timeout is None else timeout
    started = time.monotonic()
    req = urllib.request.Request(url, headers={"User-Agent": "roborock-exporter/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(65536).decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as exc:
        # An HTTP error is still an answer: the service is up.
        status = exc.code
        body = ""
    except Exception as exc:  # timeout, conn refused, DNS, TLS
        return False, 0, time.monotonic() - started, str(exc)[:160], ""
    duration = time.monotonic() - started
    ok = True if expect_status is None else (status == expect_status)
    return ok, status, duration, "", body


def probe_tcp(host, port, timeout=10):
    """Return (ok, error) for a plain TCP connect."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, ""
    except Exception as exc:
        return False, str(exc)[:160]


def _der_time(der: bytes, tag: int):
    """The timestamp of the first DER element with the given tag.

    The certificate is parsed by hand because the handshake is made without
    verification, and OpenSSL then refuses to hand out the text form.
    """
    found = []

    def read_len(i):
        first = der[i]
        i += 1
        if first & 0x80:
            n = first & 0x7F
            return int.from_bytes(der[i:i + n], "big"), i + n
        return first, i

    def walk(i, end, depth=0):
        while i < end and depth < 8:
            element_tag = der[i]
            i += 1
            ln, i = read_len(i)
            content_end = i + ln
            if element_tag == 0x30:  # SEQUENCE
                i = walk(i, content_end, depth + 1)
            elif element_tag == tag:
                found.append((element_tag, der[i:content_end]))
                return content_end
            i = content_end
        return i

    try:
        walk(0, len(der))
    except Exception:
        return None
    return found[0][1] if found else None


def _not_after_from_pem(pem: str):
    """The notAfter date of a PEM certificate, as a unix timestamp.

    OpenSSL's own decoder is used when it is available: it understands every
    certificate, and a hand-written ASN.1 walk does not -- it finds the
    timestamps inside the extensions (the SCT list has its own) before it
    finds the validity.
    """
    decode = getattr(ssl, "_ssl", None)
    test_decode = getattr(decode, "_test_decode_cert", None)
    if test_decode is not None:
        import tempfile

        with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as handle:
            handle.write(pem)
            path = handle.name
        try:
            info = test_decode(path)
        except Exception:
            info = None
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        if info:
            raw = info.get("notAfter")
            if raw:
                try:
                    parsed = time.strptime(raw, "%b %d %H:%M:%S %Y %Z")
                    return calendar.timegm(parsed)
                except ValueError:
                    pass
    return None


def certificate_expiry(host, port, timeout=None):
    """Return (seconds_until_expiry, error).

    The certificate is fetched with `ssl.get_server_certificate()`, which
    returns the PEM regardless of whether the chain is trusted -- the point
    here is the date, and whether the robot accepts the chain is a separate
    question.
    """
    timeout = TIMEOUT if timeout is None else timeout
    try:
        pem = ssl.get_server_certificate((host, port), timeout=timeout)
    except Exception as exc:
        return 0.0, str(exc)[:160]

    stamp = _not_after_from_pem(pem)
    if stamp is None:
        # The fallback: the raw DER.
        try:
            der = ssl.PEM_cert_to_DER_cert(pem)
        except Exception as exc:
            return 0.0, str(exc)[:160]
        raw = _der_time(der, 0x17)  # GeneralizedTime
        if raw is None:
            raw = _der_time(der, 0x18)  # UTCTime
        if raw is None:
            return 0.0, "no validity in the certificate"
        value = raw.decode("ascii", "replace")
        try:
            if len(value) == 15:
                stamp = datetime.datetime(
                    int(value[0:4]), int(value[4:6]), int(value[6:8]),
                    int(value[8:10]), int(value[10:12]), int(value[12:14]),
                    tzinfo=datetime.timezone.utc,
                ).timestamp()
            else:
                year = int(value[0:2])
                year += 2000 if year < 50 else 1900
                stamp = datetime.datetime(
                    year, int(value[2:4]), int(value[4:6]), int(value[6:8]),
                    int(value[8:10]), int(value[10:12]), tzinfo=datetime.timezone.utc,
                ).timestamp()
        except (ValueError, IndexError):
            return 0.0, "unreadable validity"
    return max(0.0, stamp - time.time()), ""


def _parse_iso(stamp):
    """Seconds since the epoch for an ISO timestamp, or None."""
    if not stamp:
        return None
    text = str(stamp).replace("Z", "+00:00")
    try:
        parsed = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.timestamp()


def collect():
    """Gather everything into a flat dictionary."""
    out = {
        "stack_up": 0, "stack_status": 0, "stack_duration": 0.0, "stack_error": "",
        "mqtt_up": 0, "mqtt_error": "",
        "map_up": 0, "map_status": 0, "map_duration": 0.0, "map_error": "",
        "robot_connected": 0, "robot_battery": -1, "robot_state": -1,
        "robot_state_name": "unknown", "robot_last_seen_seconds": -1,
        "certificate_expires_in_seconds": 0.0, "certificate_error": "",
        "maps": 0, "map_age_seconds": -1, "timestamp": time.time(),
    }

    # --- the stack's HTTPS API ------------------------------------------------
    url = f"https://{STACK_HOST}:{STACK_PORT}/region?did=0&pid=roborock.vacuum.a294"
    ok, status, duration, err, _body = probe(url, expect_status=200)
    out["stack_up"] = 1 if ok else 0
    out["stack_status"] = status
    out["stack_duration"] = duration
    out["stack_error"] = err

    # --- the stack's MQTT/TLS listener ---------------------------------------
    mqtt_ok, mqtt_err = probe_tcp(STACK_HOST, MQTT_PORT)
    out["mqtt_up"] = 1 if mqtt_ok else 0
    out["mqtt_error"] = mqtt_err

    # --- the certificate ------------------------------------------------------
    expires, cert_err = certificate_expiry(STACK_HOST, STACK_PORT)
    out["certificate_expires_in_seconds"] = expires
    out["certificate_error"] = cert_err

    # --- our map server -------------------------------------------------------
    ok, status, duration, err, body = probe(f"{MAP_SERVER}/robot.json", expect_status=200)
    out["map_up"] = 1 if ok else 0
    out["map_status"] = status
    out["map_duration"] = duration
    out["map_error"] = err
    if ok:
        try:
            robot = json.loads(body)
            state = robot.get("state")
            out["robot_state"] = int(state) if state is not None else -1
            out["robot_state_name"] = ROBOT_STATE_NAMES.get(out["robot_state"], "unknown")
            battery = robot.get("battery")
            out["robot_battery"] = int(battery) if battery is not None else -1
            if robot.get("offline_at"):
                out["robot_connected"] = 0
            else:
                seen = _parse_iso(robot.get("last_seen_at"))
                out["robot_connected"] = 1
                out["robot_last_seen_seconds"] = max(0.0, time.time() - seen) if seen else -1
        except Exception:
            pass

    # --- the maps -------------------------------------------------------------
    ok, _status, _duration, _err, body = probe(f"{MAP_SERVER}/status.json", expect_status=200)
    if ok:
        try:
            maps = json.loads(body).get("maps") or []
            out["maps"] = len(maps)
            stamps = [float(m.get("updated") or 0) for m in maps]
            if stamps and max(stamps):
                out["map_age_seconds"] = max(0.0, time.time() - max(stamps))
        except Exception:
            pass

    return out


def render(r):
    lines = [
        "# HELP roborock_up Whether the endpoint answered (1 = up).",
        "# TYPE roborock_up gauge",
        f'roborock_up{{endpoint="stack"}} {r["stack_up"]}',
        f'roborock_up{{endpoint="mqtt"}} {r["mqtt_up"]}',
        f'roborock_up{{endpoint="map"}} {r["map_up"]}',
        "# HELP roborock_http_status_code Last HTTP status seen (0 = no answer).",
        "# TYPE roborock_http_status_code gauge",
        f'roborock_http_status_code{{endpoint="stack"}} {r["stack_status"]}',
        f'roborock_http_status_code{{endpoint="map"}} {r["map_status"]}',
        "# HELP roborock_probe_error Last probe error, empty when the probe worked.",
        "# TYPE roborock_probe_error gauge",
        f'roborock_probe_error{{endpoint="stack",error="{r["stack_error"] or "none"}"}} 1',
        f'roborock_probe_error{{endpoint="mqtt",error="{r["mqtt_error"] or "none"}"}} 1',
        f'roborock_probe_error{{endpoint="map",error="{r["map_error"] or "none"}"}} 1',
        "# HELP roborock_scrape_duration_seconds Seconds the probe took.",
        "# TYPE roborock_scrape_duration_seconds gauge",
        f'roborock_scrape_duration_seconds{{endpoint="stack"}} {r["stack_duration"]:.4f}',
        f'roborock_scrape_duration_seconds{{endpoint="map"}} {r["map_duration"]:.4f}',
        "# HELP roborock_robot_connected Whether the stack still hears from the robot (1 = connected).",
        "# TYPE roborock_robot_connected gauge",
        f'roborock_robot_connected {r["robot_connected"]}',
        "# HELP roborock_robot_battery The battery the robot reports, in percent.",
        "# TYPE roborock_robot_battery gauge",
        f'roborock_robot_battery {r["robot_battery"]}',
        "# HELP roborock_robot_state The robot's state code.",
        "# TYPE roborock_robot_state gauge",
        f'roborock_robot_state{{state_name="{r["robot_state_name"]}"}} {r["robot_state"]}',
        "# HELP roborock_robot_last_seen_seconds How long ago the robot last spoke (-1 = unknown).",
        "# TYPE roborock_robot_last_seen_seconds gauge",
        f'roborock_robot_last_seen_seconds {r["robot_last_seen_seconds"]:.1f}',
        "# HELP roborock_certificate_expires_in_seconds Seconds until the TLS certificate expires.",
        "# TYPE roborock_certificate_expires_in_seconds gauge",
        f'roborock_certificate_expires_in_seconds {r["certificate_expires_in_seconds"]:.1f}',
        "# HELP roborock_certificate_error Last certificate error, empty when it worked.",
        "# TYPE roborock_certificate_error gauge",
        f'roborock_certificate_error{{error="{r["certificate_error"] or "none"}"}} 1',
        "# HELP roborock_maps How many floors the map server knows.",
        "# TYPE roborock_maps gauge",
        f'roborock_maps {r["maps"]}',
        "# HELP roborock_map_age_seconds How old the newest rendered map is.",
        "# TYPE roborock_map_age_seconds gauge",
        f'roborock_map_age_seconds {r["map_age_seconds"]:.1f}',
        "# HELP roborock_scrape_timestamp_seconds Unix time of the last collection.",
        "# TYPE roborock_scrape_timestamp_seconds gauge",
        f'roborock_scrape_timestamp_seconds {r["timestamp"]:.3f}',
    ]
    return "\n".join(lines) + "\n"


class Handler(BaseHTTPRequestHandler):
    results = {}

    def do_GET(self):  # noqa: N802
        if self.path.split("?")[0] not in ("/metrics", "/"):
            self.send_error(404)
            return
        body = render(self.results).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--listen", default=os.environ.get("ROBOROCK_LISTEN", DEFAULT_LISTEN))
    ap.add_argument("--interval", type=int, default=int(os.environ.get("ROBOROCK_INTERVAL", DEFAULT_INTERVAL)))
    ap.add_argument("--once", action="store_true", help="print the metrics once and exit")
    args = ap.parse_args()

    if args.once:
        print(render(collect()), end="")
        return 0

    host, _, port = args.listen.rpartition(":")
    Handler.results = collect()

    def loop():
        while True:
            Handler.results = collect()
            time.sleep(args.interval)

    threading.Thread(target=loop, daemon=True).start()
    srv = ThreadingHTTPServer((host or "0.0.0.0", int(port)), Handler)
    srv.daemon_threads = True
    print(f"roborock exporter listening on {args.listen}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
