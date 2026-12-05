"""A rehearsal payment on Base Sepolia: test USDC, no real money.

Bitrefill takes only real USDC, so a real order cannot be paid on a test network.
For a rehearsal, the order is created with Bitrefill at the real price and left
unpaid, and the payment step is run for real against the public x402 test
merchant instead: the same signing code, the same protocol, a real transaction
on the test chain, for 0.01 test USDC.
"""
from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request

from . import wallet

MERCHANT = "https://x402.org/protected"
MOST_USDC = 0.05  # the test merchant asks 0.01; never sign for more than this
NETWORK = wallet.BASE_SEPOLIA


def _get_once(headers: dict[str, str] | None = None) -> tuple[int, dict, str]:
    request = urllib.request.Request(MERCHANT, headers={"User-Agent": wallet.USER_AGENT, **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.status, dict(response.headers), response.read().decode(errors="replace")
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers), error.read().decode(errors="replace")
    except (urllib.error.URLError, TimeoutError) as error:
        raise wallet.WalletError(f"cannot reach the test merchant: {error}") from error


def _get(headers: dict[str, str] | None = None) -> tuple[int, dict, str]:
    """Ask for the payment request, trying again when the public test merchant has a bad moment.

    Only the unsigned first request is retried: a signed payment is sent once.
    """
    if headers:
        return _get_once(headers)
    answer = _get_once()
    for wait in (2, 4, 8):
        if answer[0] < 500:
            break
        time.sleep(wait)
        answer = _get_once()
    return answer


def _header(headers: dict, name: str) -> str | None:
    return next((value for key, value in headers.items() if key.lower() == name), None)


def pay(private_key: str) -> wallet.Payment:
    """Pay the test merchant once, in test USDC on Base Sepolia."""
    status, headers, text = _get()
    if status != 402:
        raise wallet.WalletError(f"the test merchant did not ask for payment (HTTP {status})")
    encoded = _header(headers, "payment-required")
    try:
        requirements = json.loads(base64.b64decode(encoded)) if encoded else json.loads(text)
    except ValueError as error:
        raise wallet.WalletError("unreadable payment request from the test merchant") from error
    option = wallet.choose_option(requirements, NETWORK)
    amount = int(option["amount"]) / 1e6
    if amount > MOST_USDC:
        raise wallet.WalletError(f"the test merchant asks {amount} test USDC, above the {MOST_USDC} allowed")
    owner = wallet.address(private_key)
    balance = wallet.usdc_balance(owner, NETWORK)
    if balance < amount and wallet.request_test_funds(private_key, NETWORK, amount):
        balance = wallet.usdc_balance(owner, NETWORK)
    if balance < amount:
        raise wallet.WalletError(f"the wallet holds {balance:.2f} test USDC on {NETWORK.label}; "
                                 "get some from https://faucet.circle.com")
    payload = wallet.sign_payment(private_key, requirements, option, NETWORK)
    signature = base64.b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode()
    status, headers, text = _get({"PAYMENT-SIGNATURE": signature})
    settled = _header(headers, "payment-response")
    receipt: dict = {}
    if settled:
        try:
            receipt = json.loads(base64.b64decode(settled))
        except ValueError:
            receipt = {}
    if status != 200:
        refusal = _header(headers, "payment-required")
        reason = text[:200]
        if refusal:
            try:
                reason = json.loads(base64.b64decode(refusal)).get("error", reason)
            except ValueError:
                pass
        raise wallet.WalletError(f"the test payment was refused (HTTP {status}): {reason}")
    if receipt.get("success") is False:
        raise wallet.WalletError(f"the test payment did not settle: {receipt.get('errorReason') or receipt}")
    return wallet.Payment(amount_usdc=amount, pay_to=option["payTo"], transaction=receipt.get("transaction"),
                          raw=receipt, network=NETWORK)
