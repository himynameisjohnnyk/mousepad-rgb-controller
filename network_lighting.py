"""Lighting controllers on the local network (Wi-Fi or Ethernet).

Supports WLED, the open-source firmware for ESP32/ESP8266 LED controllers, using
its documented interfaces:

* discovery  - an mDNS query for the "_wled._tcp" service WLED advertises
* identity   - GET /json/info  (must report brand "WLED")
* solid fill - POST /json/state
* frames     - UDP realtime, DRGB / DNRGB (WLED docs: "UDP Realtime")

Nothing here scans the network address by address.  Only hosts that answer the
WLED service query, or that the user typed in, are ever contacted.
"""
from __future__ import annotations

import json
import logging
import select
import socket
import struct
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

log = logging.getLogger("mprgb.network")

PROTOCOL = "wled"
MDNS_GROUP, MDNS_PORT = "224.0.0.251", 5353
SERVICE = "_wled._tcp.local"

DRGB, DNRGB = 2, 4
DRGB_MAX_LEDS = 490
DNRGB_MAX_PER_PACKET = 489
REALTIME_TIMEOUT_S = 2        # WLED returns to its own state this long after we stop

RGB = tuple[int, int, int]

# Requests go straight to the device, never through a system proxy.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class NetworkLightError(OSError):
    pass


@dataclass
class WledInfo:
    host: str
    name: str = "WLED"
    version: str = ""
    mac: str = ""
    led_count: int = 0
    udp_port: int = 21324
    arch: str = ""

    @property
    def key(self) -> str:
        return f"wled:{self.mac or self.host}"


def local_ipv4_addresses() -> list[str]:
    found: list[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(info[4][0])
    except OSError:
        pass
    try:  # the address used for the default route; connect() on UDP sends nothing
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            found.append(s.getsockname()[0])
    except OSError:
        pass
    unique: list[str] = []
    for ip in found:
        if ip not in unique and not ip.startswith("127.") and ip != "0.0.0.0":
            unique.append(ip)
    return unique


def mdns_query(service: str = SERVICE) -> bytes:
    """A one-question mDNS query asking for unicast replies (RFC 6762 section 5.4)."""
    header = struct.pack("!HHHHHH", 0, 0, 1, 0, 0, 0)
    name = b"".join(bytes([len(label)]) + label.encode("ascii")
                    for label in service.split(".")) + b"\x00"
    return header + name + struct.pack("!HH", 12, 0x8001)   # PTR, class IN + unicast-response


def discover_hosts(timeout: float = 2.5) -> list[str]:
    """IP addresses that answered the WLED service query."""
    query = mdns_query()
    sockets: list[socket.socket] = []
    for ip in local_ipv4_addresses():
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.bind((ip, 0))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(ip))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
            s.setblocking(False)
            sockets.append(s)
        except OSError as exc:
            log.info("Network discovery skipped on %s: %s", ip, exc)
    hosts: list[str] = []
    try:
        deadline = time.monotonic() + timeout
        next_send = 0.0
        while sockets and time.monotonic() < deadline:
            now = time.monotonic()
            if now >= next_send:
                for s in sockets:
                    try:
                        s.sendto(query, (MDNS_GROUP, MDNS_PORT))
                    except OSError:
                        pass
                next_send = now + 0.8
            readable, _, _ = select.select(sockets, [], [], 0.2)
            for s in readable:
                try:
                    data, (addr, _port) = s.recvfrom(4096)
                except OSError:
                    continue
                is_response = len(data) >= 12 and data[2] & 0x80
                if is_response and addr not in hosts:
                    hosts.append(addr)
    finally:
        for s in sockets:
            s.close()
    return hosts


def _http_json(host: str, path: str, payload: dict | None = None, timeout: float = 2.0):
    url = f"http://{host}{path}"
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    if data:
        request.add_header("Content-Type", "application/json")
    try:
        with _opener.open(request, timeout=timeout) as response:
            body = response.read(262144)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise NetworkLightError(f"No answer from {host}: {exc}") from exc
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except ValueError as exc:
        raise NetworkLightError(f"{host} did not answer with JSON.") from exc


def valid_host(host: str) -> bool:
    host = host.strip()
    if not host or len(host) > 253 or any(c in host for c in " /\\@?#"):
        return False
    return all(part and all(ch.isalnum() or ch in "-_" for ch in part)
               for part in host.split("."))


def probe(host: str, timeout: float = 2.0) -> WledInfo | None:
    """Read-only identity check.  Returns None unless the host says it is WLED."""
    if not valid_host(host):
        return None
    try:
        info = _http_json(host, "/json/info", timeout=timeout)
    except NetworkLightError:
        return None
    if not isinstance(info, dict) or info.get("brand") != "WLED":
        return None
    leds = info.get("leds") if isinstance(info.get("leds"), dict) else {}
    try:
        return WledInfo(host=host, name=str(info.get("name") or "WLED"),
                        version=str(info.get("ver", "")), mac=str(info.get("mac", "")),
                        led_count=int(leds.get("count", 0)),
                        udp_port=int(info.get("udpport", 21324)),
                        arch=str(info.get("arch", "")))
    except (TypeError, ValueError):
        return None


def discover(timeout: float = 2.5, extra_hosts: list[str] | None = None) -> list[WledInfo]:
    """Find WLED controllers: mDNS responders plus any hosts the user added by hand."""
    hosts = discover_hosts(timeout)
    for host in extra_hosts or []:
        if host not in hosts:
            hosts.append(host)
    found: dict[str, WledInfo] = {}
    for host in hosts:
        info = probe(host)
        if info is not None:
            found.setdefault(info.key, info)
    return list(found.values())


def realtime_packets(frame: list[RGB], timeout_s: int = REALTIME_TIMEOUT_S) -> list[bytes]:
    """UDP realtime packets for one frame: DRGB when it fits, DNRGB otherwise."""
    flat = bytes(c for rgb in frame for c in rgb)
    if len(frame) <= DRGB_MAX_LEDS:
        return [bytes([DRGB, timeout_s]) + flat]
    packets = []
    for start in range(0, len(frame), DNRGB_MAX_PER_PACKET):
        chunk = flat[3 * start:3 * (start + DNRGB_MAX_PER_PACKET)]
        packets.append(bytes([DNRGB, timeout_s, start >> 8, start & 0xFF]) + chunk)
    return packets


def solid_state(color: RGB) -> dict:
    """JSON state for one steady colour on WLED's first segment, at full device brightness."""
    return {"on": True, "bri": 255,
            "seg": [{"id": 0, "on": True, "fx": 0, "col": [list(color)]}]}


class WledController:
    # Frames sent over UDP must be repeated, or WLED goes back to its own state.
    keepalive_seconds = 1.0

    def __init__(self, host: str):
        self.host = host
        self.info: WledInfo | None = None
        self._sock: socket.socket | None = None
        self.packets_sent = 0

    def open(self) -> WledInfo:
        info = probe(self.host)
        if info is None:
            raise NetworkLightError(f"{self.host} is not answering as a WLED controller.")
        if info.led_count <= 0:
            raise NetworkLightError("WLED reports that no LEDs are configured.")
        self.info = info
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        return info

    def close(self) -> None:
        if self._sock is not None:
            self._sock.close()
            self._sock = None

    def show_solid(self, color: RGB) -> None:
        """Steady colour that WLED keeps showing after this app closes."""
        reply = _http_json(self.host, "/json/state", solid_state(color))
        if isinstance(reply, dict) and reply.get("success") is False:
            raise NetworkLightError("WLED rejected the colour change.")
        self.packets_sent += 1

    def show(self, frame: list[RGB]) -> None:
        if self.info is None or self._sock is None:
            raise NetworkLightError("Not connected to the WLED controller.")
        if len(frame) != self.info.led_count:
            raise ValueError(f"expected {self.info.led_count} colours, got {len(frame)}")
        try:
            for packet in realtime_packets(frame):
                self._sock.sendto(packet, (self.host, self.info.udp_port))
                self.packets_sent += 1
        except OSError as exc:
            raise NetworkLightError(f"Sending to {self.host} failed: {exc}") from exc

    def alive(self) -> bool:
        """UDP gives no acknowledgement, so reachability is checked over HTTP."""
        return probe(self.host, timeout=1.5) is not None
