"""Bitrefill's wallet-native API: the wallet signs in once, then orders and pays.

No Bitrefill account and no email: the wallet is the identity. Signing in is a
signed message (free); the only money that moves is the invoice itself, paid
with one x402 authorization for the invoice's exact amount.
"""
from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from . import config, wallet

API = "https://api.bitrefill.com"
CHAIN = "eip155:8453"
USER_AGENT = "lamp-order-agent/0.1"


class ApiError(RuntimeError):
    pass


@dataclass
class Invoice:
    invoice_id: str
    price_atomic: int   # USDC has 6 decimals: 2250000 is 2.25 USDC
    expires_minutes: int
    raw: dict = field(repr=False, default_factory=dict)

    @property
    def price_usdc(self) -> float:
        return self.price_atomic / 1_000_000


@dataclass
class Status:
    payment_status: str
    delivery_status: str
    codes: list[str]
    raw: dict = field(repr=False, default_factory=dict)

    @property
    def problem(self) -> str:
        """Why delivery failed, in the shop's own words, when it did."""
        reasons = []
        info = self.raw.get("redemption_info") or {}
        for order in info.get("orders", []) if isinstance(info, dict) else []:
            reason = (order.get("failure_reason") or {}).get("message")
            if reason:
                reasons.append(f"{order.get('status', 'failed')}: {reason}")
        return "; ".join(reasons)

    @property
    def delivered(self) -> bool:
        return self.delivery_status == "all_delivered"

    @property
    def failed(self) -> bool:
        return (self.delivery_status in {"all_error", "partial_delivery"}
                or self.payment_status in {"denied", "payment_error", "blocked", "expired"})


def _request(method: str, path: str, body: dict | None = None, headers: dict[str, str] | None = None
             ) -> tuple[int, dict, str]:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(API + path, data=data, method=method, headers={
        "Content-Type": "application/json", "Accept": "application/json", "User-Agent": USER_AGENT,
        **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.status, dict(response.headers), response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers), error.read().decode(errors="replace")
    except (urllib.error.URLError, TimeoutError) as error:
        raise ApiError(f"cannot reach Bitrefill: {error}") from error


def _json(text: str) -> dict:
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else {"value": value}
    except ValueError:
        return {"body": text[:400]}


# ---- sign in with the wallet ----------------------------------------------

def siwe_message(info: dict, address: str) -> str:
    """The EIP-4361 text Bitrefill's challenge asks the wallet to sign."""
    head = f"{info['domain']} wants you to sign in with your Ethereum account:\n{address}"
    if info.get("statement"):
        head += "\n\n" + info["statement"]
    lines = [f"URI: {info['uri']}", f"Version: {info['version']}", f"Chain ID: {CHAIN.split(':')[1]}",
             f"Nonce: {info['nonce']}", f"Issued At: {info['issuedAt']}"]
    if info.get("expirationTime"):
        lines.append(f"Expiration Time: {info['expirationTime']}")
    if info.get("notBefore"):
        lines.append(f"Not Before: {info['notBefore']}")
    if info.get("requestId"):
        lines.append(f"Request ID: {info['requestId']}")
    if info.get("resources"):
        lines.append("\n".join(["Resources:", *[f"- {r}" for r in info["resources"]]]))
    return head + "\n\n" + "\n".join(lines)


def _sign_in_header(private_key: str, challenge: dict) -> str:
    try:
        info = challenge["extensions"]["sign-in-with-x"]["info"]
    except (KeyError, TypeError) as error:
        raise ApiError("Bitrefill sent no sign-in challenge") from error
    owner = wallet.address(private_key)
    signature = wallet.sign_text(private_key, siwe_message(info, owner))
    payload = {"domain": info["domain"], "address": owner, "statement": info.get("statement"),
               "uri": info["uri"], "version": info["version"], "chainId": CHAIN, "type": "eip191",
               "nonce": info["nonce"], "issuedAt": info["issuedAt"], "expirationTime": info.get("expirationTime"),
               "resources": info.get("resources"),
               "signature": signature if signature.startswith("0x") else "0x" + signature}
    for key in ("notBefore", "requestId"):
        if info.get(key):
            payload[key] = info[key]
    return base64.b64encode(json.dumps(payload).encode()).decode()


def token(private_key: str) -> str:
    """A session token for this wallet, signed in once and reused until it expires."""
    owner = wallet.address(private_key)
    path = config.cache_file("x402_session.json")
    if path.exists():
        cached = json.loads(path.read_text())
        if cached.get("address") == owner and cached.get("expires_at", 0) > time.time() + 120:
            return cached["token"]
    status, _, text = _request("POST", "/x402/connect", {})
    if status != 402:
        raise ApiError(f"expected a sign-in challenge, got HTTP {status}: {text[:200]}")
    status, _, text = _request("POST", "/x402/connect", {},
                               {"sign-in-with-x": _sign_in_header(private_key, _json(text))})
    answer = _json(text)
    if status != 200 or not answer.get("token"):
        raise ApiError(f"wallet sign-in refused (HTTP {status}): {text[:300]}")
    config.write_private(path, json.dumps({"address": owner, "token": answer["token"],
                                           "expires_at": time.time() + int(answer.get("expires_in", 7200))}))
    return answer["token"]


def _authed(method: str, path: str, private_key: str, body: dict | None = None) -> dict:
    for attempt in (1, 2):
        status, _, text = _request(method, path, body, {"X-Access-Token": token(private_key)})
        if status in (401, 402) and attempt == 1:  # the session ended: sign in again, once
            config.cache_file("x402_session.json").unlink(missing_ok=True)
            continue
        break
    if status == 429:
        raise ApiError("Bitrefill rate limit reached; wait a minute")
    if status != 200:
        raise ApiError(f"{path.split('?')[0]} failed (HTTP {status}): {text[:300]}")
    return _json(text)


# ---- order, pay, follow ----------------------------------------------------

def create_invoice(private_key: str, slug: str, package_value: str) -> Invoice:
    answer = _authed("POST", "/x402/invoice/create", private_key,
                     {"items": [{"product_id": slug, "package_value": package_value}]})
    try:
        # price_usdc is in atomic units (6 decimals); price_usd is the same amount in dollars
        atomic = int(answer["price_usdc"])
        if abs(atomic / 1_000_000 - float(answer["price_usd"])) > 0.011:
            raise ApiError(f"the order's two prices disagree: {answer['price_usdc']} vs {answer['price_usd']}")
        return Invoice(invoice_id=answer["invoice_id"], price_atomic=atomic,
                       expires_minutes=int(answer.get("expires_in_minutes", 15)), raw=answer)
    except (KeyError, TypeError, ValueError) as error:
        raise ApiError(f"unexpected invoice answer: {json.dumps(answer)[:300]}") from error


def payment_request(invoice_id: str) -> dict:
    """What the seller asks for this invoice, before anything is signed."""
    status, headers, text = _request("POST", "/x402/invoice/pay", {"invoice_id": invoice_id})
    if status != 402:
        raise ApiError(f"expected a payment request, got HTTP {status}: {text[:300]}")
    encoded = next((v for k, v in headers.items() if k.lower() == "payment-required"), None)
    try:
        return json.loads(base64.b64decode(encoded)) if encoded else json.loads(text)
    except ValueError as error:
        raise ApiError(f"unreadable payment request: {text[:300]}") from error


def pay(private_key: str, invoice: Invoice) -> wallet.Payment:
    """Pay the invoice: only if the seller asks exactly the invoice's price, and the wallet holds it."""
    requirements = payment_request(invoice.invoice_id)
    option = wallet.choose_option(requirements)
    asked = int(option["amount"])
    if asked != invoice.price_atomic:
        raise ApiError(f"the seller asks {asked / 1e6:.6f} USDC but the order is {invoice.price_usdc:.6f}; "
                       "nothing was paid")
    owner = wallet.address(private_key)
    balance = wallet.usdc_balance(owner)
    if balance * 1_000_000 + 0.5 < asked:
        raise ApiError(f"the wallet holds {balance:.2f} USDC and the order costs {asked / 1e6:.2f}")
    payload = wallet.sign_payment(private_key, requirements, option)
    signature = base64.b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode()
    status, headers, text = _request("POST", "/x402/invoice/pay", {"invoice_id": invoice.invoice_id},
                                     {"PAYMENT-SIGNATURE": signature})
    answer = _json(text)
    if status != 200:
        raise ApiError(f"payment refused (HTTP {status}): {answer.get('error') or text[:300]}")
    transaction = answer.get("transaction")
    settled = next((v for k, v in headers.items() if k.lower() == "payment-response"), None)
    if settled and not transaction:
        try:
            transaction = json.loads(base64.b64decode(settled)).get("transaction")
        except ValueError:
            pass
    if isinstance(transaction, dict):
        transaction = transaction.get("hash") or transaction.get("transaction") or json.dumps(transaction)
    return wallet.Payment(amount_usdc=asked / 1e6, pay_to=option["payTo"], transaction=transaction, raw=answer)


def _codes(answer: dict) -> list[str]:
    lines = []
    info = answer.get("redemption_info") or {}
    for order in info.get("orders", []) if isinstance(info, dict) else []:
        detail = order.get("redemption_info") or {}
        name = order.get("product_name") or order.get("name") or ""
        for key in ("code", "pin", "link", "url"):
            if detail.get(key):
                lines.append(f"{name + ' ' if name else ''}{key}: {detail[key]}")
        for extra, value in (detail.get("extra_fields") or {}).items():
            lines.append(f"{extra}: {value}")
    return lines


def status(private_key: str, invoice_id: str) -> Status:
    """Where the order stands. Bitrefill answers 403 until this wallet's payment is registered."""
    path = "/x402/invoice/status?invoice_id=" + urllib.parse.quote(invoice_id)
    code, _, text = _request("GET", path, None, {"X-Access-Token": token(private_key)})
    if code == 403:
        return Status(payment_status="not_paid_by_this_wallet", delivery_status="not_delivered", codes=[])
    if code != 200:
        raise ApiError(f"status failed (HTTP {code}): {text[:300]}")
    answer = _json(text)
    return Status(payment_status=str(answer.get("status") or answer.get("invoice_status") or "unknown"),
                  delivery_status=str(answer.get("delivery_status") or answer.get("orders_delivery_status")
                                      or "unknown"),
                  codes=_codes(answer), raw=answer)
