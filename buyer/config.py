"""Settings: read from .env at the repo root, then the process environment."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / ".cache"   # disposable: sessions, tokens, the status page's live state
DATA = ROOT / "data"      # kept: the record of every order (git-ignored, owner-only, never a code)

# Where orders are for, unless .env says otherwise. Coordinates are OpenStreetMap's
# (WGS-84) for the restaurant "pLeace" on Wenchang Street, OCT-LOFT, looked up 5 Dec 2026.
DEFAULT_PLACE = {
    "name": "pLeace Loft",
    "address": "C3-101B, North Zone, OCT-LOFT Creative Culture Park, Wenchang Street, Nanshan, Shenzhen",
    "address_local": "深圳市南山区华侨城创意文化园北区C3栋101B（B10现场旁）",
    "lat": 22.5430151,
    "lon": 113.9876468,
}


# A tip can follow every purchase the agent makes. Who receives it is set in .env (TIP_ADDRESS,
# TIP_NAME, TIP_USDC), never here: with no TIP_ADDRESS there is no tip.
DEFAULT_TIP_USDC = 0.10


def _read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


@dataclass(frozen=True)
class Place:
    name: str
    address: str
    address_local: str
    lat: float
    lon: float


@dataclass(frozen=True)
class Config:
    wallet_key: object | None   # a private key (str), or a signer such as cdp_wallet.CdpWallet
    country: str
    max_usd_per_order: float
    max_usd_per_day: float
    lamp: str | None
    place: Place = Place(**DEFAULT_PLACE)
    luckin_token: str | None = None
    tip_usdc: float = 0.0              # 0 means no tip: the default until .env names who receives it
    tip_name: str = ""
    tip_address: str = ""
    contact_name: str | None = None    # who the order is for; kept on this computer only
    contact_phone: str | None = None
    wallet_backend: str = "local"      # "local": the key is in .env; "cdp": Coinbase holds it
    coffee_cooldown_minutes: float = 180   # how long after a coffee before the next one; 0 turns it off
    person_tip_usdc: float = 0.10          # what "send a tip to Rahul" sends

    def missing_for_purchase(self) -> list[str]:
        if self.wallet_key:
            return []
        if self.wallet_backend == "cdp":
            return ["CDP_API_KEY_ID, CDP_API_KEY_SECRET and CDP_WALLET_SECRET in .env (WALLET_BACKEND=cdp)"]
        return ["AGENT_WALLET_PRIVATE_KEY (or TEST_PAYER_PRIVATE_KEY) in .env"]


def load() -> Config:
    env = {**_read_env_file(ROOT / ".env"), **os.environ}
    place = Place(
        name=env.get("ORDER_PLACE_NAME") or DEFAULT_PLACE["name"],
        address=env.get("ORDER_PLACE_ADDRESS") or DEFAULT_PLACE["address"],
        address_local=env.get("ORDER_PLACE_ADDRESS_LOCAL") or DEFAULT_PLACE["address_local"],
        lat=float(env.get("ORDER_PLACE_LAT") or DEFAULT_PLACE["lat"]),
        lon=float(env.get("ORDER_PLACE_LON") or DEFAULT_PLACE["lon"]),
    )
    backend = (env.get("WALLET_BACKEND") or "local").strip().lower()
    if backend == "cdp":
        from . import cdp_wallet   # only this backend needs the Coinbase SDK
        signer = cdp_wallet.from_settings(env)
    else:
        backend, signer = "local", env.get("AGENT_WALLET_PRIVATE_KEY") or env.get("TEST_PAYER_PRIVATE_KEY") or None
    tip_address = (env.get("TIP_ADDRESS") or "").strip()
    tip_usdc = float(env["TIP_USDC"]) if env.get("TIP_USDC") not in (None, "") else DEFAULT_TIP_USDC
    if not tip_address:
        tip_usdc = 0.0   # nobody to tip
    return Config(
        wallet_key=signer,
        wallet_backend=backend,
        country=(env.get("ORDER_COUNTRY") or "CN").upper(),
        max_usd_per_order=float(env.get("MAX_USD_PER_ORDER") or 5),
        max_usd_per_day=float(env.get("MAX_USD_PER_DAY") or 10),
        lamp=env.get("LAMP") or None,
        place=place,
        luckin_token=env.get("LUCKIN_MCP_TOKEN") or None,
        tip_usdc=tip_usdc,
        person_tip_usdc=float(env["PERSON_TIP_USDC"]) if env.get("PERSON_TIP_USDC") not in (None, "") else 0.10,
        coffee_cooldown_minutes=(float(env["COFFEE_COOLDOWN_MINUTES"])
                                 if env.get("COFFEE_COOLDOWN_MINUTES") not in (None, "") else 180),
        tip_name=env.get("TIP_NAME") or tip_address,
        tip_address=tip_address,
        contact_name=env.get("ORDER_CONTACT_NAME") or None,
        contact_phone=env.get("ORDER_CONTACT_PHONE") or None,
    )


def cache_file(name: str) -> Path:
    """A private file under .cache/ (git-ignored, owner-only)."""
    CACHE.mkdir(mode=0o700, exist_ok=True)
    return CACHE / name


def data_file(name: str) -> Path:
    """A private file under data/: the records worth keeping after today."""
    DATA.mkdir(mode=0o700, exist_ok=True)
    return DATA / name


def write_private(path: Path, text: str) -> None:
    """Write owner-only, and whole: a reader never sees half a file."""
    temporary = path.with_name(path.name + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
    os.replace(temporary, path)
