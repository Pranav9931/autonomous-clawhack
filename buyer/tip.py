"""The tip: a fixed amount of USDC to a named wallet, after every payment the agent makes.

Sent on the same network as the payment: real USDC on Base after a real order,
test USDC on Base Sepolia after a rehearsal. Two ways to send it:

- an ordinary USDC transfer, when the wallet holds a little ETH for gas;
- otherwise gasless: the wallet signs a one-time authorization for exactly the
  tip to exactly the recipient, and a public x402 facilitator submits it. The
  facilitator cannot change the amount or the recipient: the signature fixes both.

The recipient's address is pinned in settings. Its ENS name is looked up only to
check that the pinned address is still what the name points to.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

from eth_utils import keccak, to_checksum_address

from . import config, wallet

ENS_REGISTRY = "0x00000000000C2E074eC69A0dFb2997BA6C7d2e1e"
ETHEREUM_RPCS = ("https://ethereum-rpc.publicnode.com", "https://eth.drpc.org", "https://ethereum.publicnode.com")
FACILITATORS = {  # who will submit a signed authorization, per network
    wallet.BASE_SEPOLIA.key: ("https://x402.org/facilitator", "https://facilitator.payai.network"),
    wallet.BASE.key: ("https://facilitator.payai.network",),
}
GAS_NEEDED = 0.00002  # ETH; a USDC transfer on Base costs far less


class TipError(RuntimeError):
    pass


def atomic(cfg: config.Config) -> int:
    return round(cfg.tip_usdc * 1_000_000)


def _ethereum(method: str, params: list):
    last: Exception | None = None
    for url in ETHEREUM_RPCS:
        try:
            body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
            request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json",
                                                                      "User-Agent": wallet.USER_AGENT})
            with urllib.request.urlopen(request, timeout=15) as response:
                answer = json.loads(response.read())
            if "result" in answer:
                return answer["result"]
            last = TipError(str(answer.get("error"))[:120])
        except Exception as error:
            last = error
    raise TipError(f"Ethereum did not answer: {last}")


def namehash(name: str) -> str:
    node = b"\x00" * 32
    for label in reversed(name.lower().split(".")):
        node = keccak(node + keccak(text=label))
    return node.hex()


def resolve_ens(name: str) -> str:
    """The address an ENS name points to today, read from Ethereum."""
    node = namehash(name)
    resolver = "0x" + _ethereum("eth_call", [{"to": ENS_REGISTRY, "data": "0x0178b8bf" + node}, "latest"])[-40:]
    if int(resolver, 16) == 0:
        raise TipError(f"{name} has no resolver")
    found = _ethereum("eth_call", [{"to": resolver, "data": "0x3b3b57de" + node}, "latest"])
    if not found or int(found, 16) == 0:
        raise TipError(f"{name} points to no address")
    return to_checksum_address("0x" + found[-40:])


def _authorize(private_key: str, to: str, amount: int, network: wallet.Network) -> tuple[dict, dict]:
    """Sign the tip once. Its one-time nonce means it can settle once only, whoever submits it."""
    requirements = {"scheme": "exact", "network": network.caip, "amount": str(amount), "asset": network.usdc,
                    "payTo": to, "maxTimeoutSeconds": 300,
                    "extra": {"name": network.usdc_name, "version": "2"}}
    resource = {"url": "https://tip.invalid/", "description": "tip", "mimeType": "application/json"}
    return wallet.sign_payment(private_key, {"x402Version": 2, "resource": resource}, requirements, network), requirements


def _settle(base: str, payload: dict, requirements: dict, headers: dict | None = None) -> str:
    """Have one facilitator submit the signed authorization. Returns the transaction hash."""
    body = json.dumps({"x402Version": 2, "paymentPayload": payload, "paymentRequirements": requirements}).encode()
    request = urllib.request.Request(base + "/settle", data=body, headers={
        "Content-Type": "application/json", "User-Agent": wallet.USER_AGENT, **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            answer = json.loads(response.read())
    except urllib.error.HTTPError as error:
        raise TipError(f"HTTP {error.code}: {error.read().decode(errors='replace')[:160]}") from error
    except (urllib.error.URLError, TimeoutError, ValueError) as error:
        raise TipError(str(error)[:160]) from error
    if not answer.get("success") or not answer.get("transaction"):
        raise TipError(str(answer.get("errorReason") or answer.get("error") or answer)[:160])
    return answer["transaction"]


def send(private_key: str, cfg: config.Config, network: wallet.Network) -> wallet.Payment:
    """Send the tip on the given network. Raises TipError if no way of sending it works."""
    amount, to = atomic(cfg), cfg.tip_address
    if amount <= 0 or not to:
        raise TipError("no tip is set")
    return transfer(private_key, to, amount, network)


def transfer(private_key: str, to: str, amount: int, network: wallet.Network) -> wallet.Payment:
    """Send `amount` (in millionths of a USDC) to an address. Raises TipError if no way of sending works."""
    owner = wallet.address(private_key)
    balance = wallet.usdc_balance(owner, network)
    if balance * 1_000_000 + 0.5 < amount and wallet.request_test_funds(private_key, network, amount / 1e6):
        balance = wallet.usdc_balance(owner, network)
    if balance * 1_000_000 + 0.5 < amount:
        raise TipError(f"the wallet holds {balance:.2f} USDC on {network.label}, less than the {amount / 1e6:.2f} to send")
    problems = []
    try:
        has_gas = wallet.gas_balance(owner, network) >= GAS_NEEDED
    except wallet.WalletError:
        has_gas = False
    if has_gas:
        try:
            sent = wallet.send_usdc(private_key, to, amount, network)
            return wallet.Payment(amount / 1e6, to, sent, {"via": "transfer"}, network)
        except wallet.WalletError as error:
            problems.append(f"transfer: {error}")
    payload, requirements = _authorize(private_key, to, amount, network)
    routes: list[tuple[str, dict]] = [(base, {}) for base in FACILITATORS.get(network.key, ())]
    signer = wallet.account(private_key)
    if hasattr(signer, "facilitator"):   # a Coinbase wallet: Coinbase's own facilitator goes first
        try:
            routes.insert(0, signer.facilitator())
        except Exception as error:
            problems.append(f"Coinbase facilitator: {str(error)[:120]}")
    for base, headers in routes:
        try:
            sent = _settle(base, payload, requirements, headers)
            return wallet.Payment(amount / 1e6, to, sent, {"via": base}, network)
        except (TipError, wallet.WalletError) as error:
            problems.append(f"{base.split('//')[1].split('/')[0]}: {error}")
    raise TipError("; ".join(problems) or "no way to send it")
