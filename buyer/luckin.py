"""Luckin Coffee's own server for AI agents: used here only to find the nearest store.

Optional, and NOT YET TESTED against the live server: it needs a personal token
from https://open.lkcoffee.com/mcp (a mainland phone login), set as
LUCKIN_MCP_TOKEN in .env. Without one, everything else works and this is skipped.
Tool names and answer shapes are taken from Luckin's published tool docs.
"""
from __future__ import annotations

import json
import math
import urllib.error
import urllib.request
from dataclasses import dataclass

from . import config

MCP_URL = "https://gwmcp.lkcoffee.com/order/user/mcp"
USER_AGENT = "lamp-order-agent/0.1"


class LuckinError(RuntimeError):
    pass


@dataclass
class Store:
    store_id: int
    name: str
    address: str
    distance_km: float
    hours: str


# ---- coordinates -----------------------------------------------------------
# Maps in mainland China use GCJ-02, shifted a few hundred metres from GPS (WGS-84).

_A, _EE = 6378245.0, 0.00669342162296594323


def _lat_shift(x: float, y: float) -> float:
    r = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
    r += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    r += (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
    r += (160.0 * math.sin(y / 12.0 * math.pi) + 320 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
    return r


def _lon_shift(x: float, y: float) -> float:
    r = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
    r += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    r += (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
    r += (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
    return r


def wgs84_to_gcj02(lat: float, lon: float) -> tuple[float, float]:
    d_lat, d_lon = _lat_shift(lon - 105.0, lat - 35.0), _lon_shift(lon - 105.0, lat - 35.0)
    rad = lat / 180.0 * math.pi
    magic = 1 - _EE * math.sin(rad) ** 2
    root = math.sqrt(magic)
    d_lat = (d_lat * 180.0) / ((_A * (1 - _EE)) / (magic * root) * math.pi)
    d_lon = (d_lon * 180.0) / (_A / root * math.cos(rad) * math.pi)
    return lat + d_lat, lon + d_lon


# ---- the one call ----------------------------------------------------------

def _call(token: str, tool: str, arguments: dict):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": tool, "arguments": arguments}}).encode()
    request = urllib.request.Request(MCP_URL, data=body, headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream", "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            text = response.read().decode()
    except urllib.error.HTTPError as error:
        raise LuckinError(f"Luckin refused {tool} (HTTP {error.code}): {error.read().decode(errors='replace')[:200]}")
    except (urllib.error.URLError, TimeoutError) as error:
        raise LuckinError(f"cannot reach Luckin: {error}") from error
    if not text.lstrip().startswith("{"):
        lines = [line[5:] for line in text.splitlines() if line.startswith("data:")]
        text = lines[-1] if lines else "{}"
    answer = json.loads(text)
    if "error" in answer:
        raise LuckinError(f"{tool}: {answer['error']}")
    result = answer.get("result", {})
    payload = result.get("structuredContent")
    if payload is None:
        joined = "".join(part.get("text", "") for part in result.get("content", []) if part.get("type") == "text")
        try:
            payload = json.loads(joined)
        except ValueError as error:
            raise LuckinError(f"{tool}: unreadable answer: {joined[:200]}") from error
    if isinstance(payload, dict) and payload.get("success") is False:
        raise LuckinError(f"{tool}: {payload.get('msg')}")
    return payload.get("data") if isinstance(payload, dict) and "data" in payload else payload


def nearest_stores(cfg: config.Config, count: int = 3) -> list[Store]:
    """The Luckin stores nearest the order's place, nearest first."""
    if not cfg.luckin_token:
        raise LuckinError("LUCKIN_MCP_TOKEN is not set")
    lat, lon = wgs84_to_gcj02(cfg.place.lat, cfg.place.lon)
    rows = _call(cfg.luckin_token, "queryShopList", {"longitude": round(lon, 6), "latitude": round(lat, 6)}) or []
    stores = [Store(store_id=int(row.get("deptId", 0)), name=str(row.get("deptName", "")),
                    address=str(row.get("address", "")), distance_km=float(row.get("distance") or 0),
                    hours=f"{row.get('workTimeStart', '')}–{row.get('workTimeEnd', '')}".strip("–"))
              for row in rows if isinstance(row, dict)]
    return sorted(stores, key=lambda store: store.distance_km)[:count]
