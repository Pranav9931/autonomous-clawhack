"""Bitrefill's MCP server, as a guest (no Bitrefill account).

Used only to find products and prices: its read tools are free and need no
account. They answer in TOON text; only the fields this project needs are parsed.
Ordering and paying go through x402api.py.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from . import config

MCP_URL = "https://api.bitrefill.com/mcp"
TOKEN_URL = "https://api.bitrefill.com/oauth/mcp/token"
REGISTER_URL = "https://api.bitrefill.com/oauth/mcp/register"
USER_AGENT = "lamp-order-agent/0.1"


class BitrefillError(RuntimeError):
    pass


@dataclass
class Product:
    slug: str
    name: str
    in_stock: bool


@dataclass
class Package:
    value: str          # the denomination, exactly as Bitrefill names it
    currency: str       # the card's own currency, e.g. CNY
    price_usd: float    # what it costs to buy


@dataclass
class Details:
    slug: str
    name: str
    in_stock: bool
    packages: list[Package]
    payment_methods: set[str]
    instructions: str = ""


# ---- transport -------------------------------------------------------------

def _post(url: str, *, data: bytes, headers: dict[str, str], timeout: float = 60) -> tuple[int, str]:
    request = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT, **headers})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode(errors="replace")
    except (urllib.error.URLError, TimeoutError) as error:
        raise BitrefillError(f"cannot reach Bitrefill: {error}") from error


def _client() -> dict:
    """The guest client registered for this checkout; registered once, then reused."""
    path = config.cache_file("bitrefill_client.json")
    if path.exists():
        return json.loads(path.read_text())
    body = {
        "client_name": "lamp-order-agent",
        "redirect_uris": ["http://127.0.0.1:8765/callback"],
        "grant_types": ["client_credentials", "authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "client_secret_post",
        "scope": "mcp",
    }
    status, text = _post(REGISTER_URL, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    if status not in (200, 201):
        raise BitrefillError(f"guest registration refused ({status}): {text[:300]}")
    config.write_private(path, text)
    return json.loads(text)


def _token() -> str:
    path = config.cache_file("bitrefill_token.json")
    if path.exists():
        cached = json.loads(path.read_text())
        if cached.get("expires_at", 0) > time.time() + 120:
            return cached["access_token"]
    client = _client()
    form = {"grant_type": "client_credentials", "client_id": client["client_id"], "scope": "mcp",
            "resource": MCP_URL}
    if client.get("client_secret"):
        form["client_secret"] = client["client_secret"]
    status, text = _post(TOKEN_URL, data=urllib.parse.urlencode(form).encode(),
                         headers={"Content-Type": "application/x-www-form-urlencoded"})
    if status != 200:
        raise BitrefillError(f"guest token refused ({status}): {text[:300]}")
    token = json.loads(text)
    token["expires_at"] = time.time() + int(token.get("expires_in", 3600))
    config.write_private(path, json.dumps(token))
    return token["access_token"]


def call(tool: str, arguments: dict) -> str:
    """Call one MCP tool and return its text. Raises BitrefillError on any refusal."""
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
    status, text = _post(MCP_URL, data=json.dumps(body).encode(), headers={
        "Authorization": f"Bearer {_token()}", "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream"})
    if status == 401:
        config.cache_file("bitrefill_token.json").unlink(missing_ok=True)
        raise BitrefillError("Bitrefill rejected the guest token; run the command again")
    if status == 429:
        raise BitrefillError("Bitrefill rate limit reached; wait a minute")
    if status != 200:
        raise BitrefillError(f"{tool} failed ({status}): {text[:300]}")
    if not text.lstrip().startswith("{"):
        lines = [line[5:] for line in text.splitlines() if line.startswith("data:")]
        text = lines[-1] if lines else "{}"
    answer = json.loads(text)
    if "error" in answer:
        raise BitrefillError(f"{tool}: {answer['error'].get('message', answer['error'])}")
    result = answer.get("result", {})
    out = "\n".join(part.get("text", "") for part in result.get("content", []) if part.get("type") == "text")
    if result.get("isError"):
        raise BitrefillError(f"{tool}: {out[:400]}")
    return out


# ---- TOON parsing (only what is needed) ------------------------------------

def _scalar(text: str, key: str) -> str | None:
    match = re.search(rf"^\s*{re.escape(key)}:\s*(.+?)\s*$", text, re.MULTILINE)
    return match.group(1).strip().strip('"').strip() if match else None


def parse_search(text: str) -> list[Product]:
    products = []
    for block in re.split(r"^\s*-\s+(?=_id:)", text, flags=re.MULTILINE)[1:]:
        slug = _scalar(block, "slug") or _scalar(block, "_id")
        if slug:
            products.append(Product(slug=slug, name=_scalar(block, "name") or slug,
                                    in_stock=_scalar(block, "in_stock") == "true"))
    return products


def _split_row(row: str) -> list[str]:
    return [cell.strip().strip('"') for cell in re.findall(r'"[^"]*"|[^,]+', row)]


def parse_details(text: str) -> Details:
    packages: list[Package] = []
    header = re.search(r"^packages\[\d+\]\{([^}]*)\}:\s*$", text, re.MULTILINE)
    if header:
        columns = [name.strip() for name in header.group(1).split(",")]
        for line in text[header.end():].splitlines():
            if not line.startswith("  ") or not line.strip():
                if line.strip():
                    break
                continue
            row = dict(zip(columns, _split_row(line.strip())))
            try:
                packages.append(Package(value=row["package_value"], currency=row.get("package_currency", ""),
                                        price_usd=float(row["payment_price"])))
            except (KeyError, ValueError):
                continue
    methods: set[str] = set()
    for group in re.findall(r"^\s+(?:address_based|link_only|balance)\[\d+\]:\s*(.+)$", text, re.MULTILINE):
        methods.update(name.strip() for name in group.split(","))
    instructions = re.sub(r"<[^>]+>", " ", _scalar(text, "instructions") or "")
    return Details(slug=_scalar(text, "id") or "", name=_scalar(text, "name") or "",
                   in_stock=_scalar(text, "in_stock") == "true", packages=packages, payment_methods=methods,
                   instructions=re.sub(r'[\\"]+', '"', re.sub(r"\s+", " ", instructions)).strip())


# ---- the two calls ---------------------------------------------------------

def search(query: str, country: str, *, intent: str = "buy a small treat") -> list[Product]:
    return parse_search(call("search-products", {"query": query, "country": country, "intent": intent,
                                                 "in_stock": False}))


def details(slug: str) -> Details:
    return parse_details(call("get-product-details", {"product_id": slug, "currency": "USD"}))
