"""The agent's wallet: USDC on Base, spent only through x402 payments it signs itself.

x402 "exact" on EVM is an EIP-3009 transferWithAuthorization: the wallet signs
a one-time permission for an exact amount to an exact address, and the seller's
facilitator submits it. The wallet needs USDC but no ETH for gas.
"""
from __future__ import annotations

import json
import secrets
import time
import urllib.request
from dataclasses import dataclass

from eth_account import Account
from eth_account.messages import encode_defunct

USER_AGENT = "lamp-order-agent/0.1"


@dataclass(frozen=True)
class Network:
    key: str
    label: str
    caip: str          # the network's name in x402 offers
    chain_id: int
    usdc: str          # the USDC contract there
    usdc_name: str     # the token's name in its signing domain (differs between networks)
    rpcs: tuple[str, ...]
    explorer: str
    real_money: bool


BASE = Network("base", "Base", "eip155:8453", 8453, "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", "USD Coin",
               ("https://mainnet.base.org", "https://base-rpc.publicnode.com"), "https://basescan.org", True)
BASE_SEPOLIA = Network("base-sepolia", "Base Sepolia (testnet)", "eip155:84532", 84532,
                       "0x036CbD53842c5426634e7929541eC2318f3dCF7e", "USDC",
                       ("https://sepolia.base.org", "https://base-sepolia-rpc.publicnode.com"),
                       "https://sepolia.basescan.org", False)

# Kept for callers that mean "the real network".
BASE_NETWORK, BASE_CHAIN_ID, USDC_BASE = BASE.caip, BASE.chain_id, BASE.usdc


class WalletError(RuntimeError):
    pass


@dataclass
class Payment:
    amount_usdc: float
    pay_to: str
    transaction: str | None
    raw: dict
    network: Network = BASE

    @property
    def transaction_url(self) -> str | None:
        if isinstance(self.transaction, str) and self.transaction.startswith("0x") and len(self.transaction) == 66:
            return f"{self.network.explorer}/tx/{self.transaction}"
        return None


_local_accounts: dict[str, object] = {}


def account(key_or_signer):
    """Whoever signs for the wallet.

    A private key held on this computer becomes an eth-account account. Anything else is taken to
    be a signer already: an object with `address`, `sign_message`, `sign_typed_data` and
    `sign_transaction`, such as cdp_wallet.CdpWallet, where the key stays with Coinbase. Every
    function below takes either, so the rest of the program never needs to know which it has.
    """
    if key_or_signer is None:
        raise WalletError("no wallet is set up")
    if isinstance(key_or_signer, str):
        if key_or_signer not in _local_accounts:
            _local_accounts[key_or_signer] = Account.from_key(key_or_signer)
        return _local_accounts[key_or_signer]
    return key_or_signer


def backend(key_or_signer) -> str:
    """"local" for a key held here, or the signer's own kind, such as "cdp"."""
    return "local" if isinstance(key_or_signer, str) else getattr(key_or_signer, "kind", "signer")


def address(private_key) -> str:
    return account(private_key).address


def sign_text(private_key, text: str) -> str:
    """Sign a plain message (EIP-191), as wallet sign-ins ask for. Returns the signature as 0x hex."""
    signature = account(private_key).sign_message(encode_defunct(text=text)).signature.hex()
    return signature if signature.startswith("0x") else "0x" + signature


def request_test_funds(private_key, network: Network, needed: float, *, wait_seconds: float = 45) -> bool:
    """On a test network, ask the wallet's faucet for test USDC when it is short. True once it holds enough.

    Only a wallet that has a faucet can (a Coinbase server wallet does); a plain key returns False.
    """
    signer = account(private_key)
    if network.real_money or not hasattr(signer, "request_faucet"):
        return False
    try:
        signer.request_faucet(network.key, "usdc")
    except WalletError:
        return False
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if usdc_balance(signer.address, network) >= needed:
            return True
        time.sleep(3)
    return usdc_balance(signer.address, network) >= needed


def rpc(network: Network, method: str, params: list):
    """One JSON-RPC call to the network, trying each public endpoint in turn."""
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    last: Exception | None = None
    for url in network.rpcs:
        try:
            request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json",
                                                                      "User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=15) as response:
                answer = json.loads(response.read())
            if "error" in answer:
                raise WalletError(str(answer["error"].get("message", answer["error"]))[:200])
            return answer["result"]
        except Exception as error:  # try the next RPC
            last = error
    raise WalletError(f"{network.label} did not answer {method}: {last}")


def usdc_balance(owner: str, network: Network = BASE) -> float:
    """USDC held on the network, read from a public RPC."""
    data = "0x70a08231" + owner[2:].lower().rjust(64, "0")
    try:
        return int(rpc(network, "eth_call", [{"to": network.usdc, "data": data}, "latest"]), 16) / 1e6
    except WalletError as error:
        raise WalletError(f"cannot read the wallet's balance from {network.label}: {error}") from error


def gas_balance(owner: str, network: Network = BASE) -> float:
    """ETH held on the network, which pays for transactions the wallet sends itself."""
    return int(rpc(network, "eth_getBalance", [owner, "latest"]), 16) / 1e18


def transfer_data(to: str, atomic: int) -> str:
    """The call data of USDC's transfer(to, amount)."""
    return "0xa9059cbb" + to[2:].lower().rjust(64, "0") + hex(atomic)[2:].rjust(64, "0")


def send_usdc(private_key, to: str, atomic: int, network: Network = BASE, *, wait_seconds: int = 45) -> str:
    """Send USDC with an ordinary transaction, paid for with the wallet's own ETH. Returns its hash."""
    signer = account(private_key)
    call = {"from": signer.address, "to": network.usdc, "data": transfer_data(to, atomic)}
    gas = int(rpc(network, "eth_estimateGas", [call]), 16)          # fails here if the transfer would revert
    base_fee = int(rpc(network, "eth_getBlockByNumber", ["latest", False])["baseFeePerGas"], 16)
    try:
        priority = int(rpc(network, "eth_maxPriorityFeePerGas", []), 16)
    except WalletError:
        priority = 1_000_000
    signed = signer.sign_transaction({
        "type": 2, "chainId": network.chain_id, "to": network.usdc, "value": 0, "data": call["data"],
        "nonce": int(rpc(network, "eth_getTransactionCount", [signer.address, "pending"]), 16),
        "gas": int(gas * 1.3) + 5_000, "maxPriorityFeePerGas": priority, "maxFeePerGas": base_fee * 2 + priority,
    })
    raw = signed.raw_transaction.hex()
    sent = rpc(network, "eth_sendRawTransaction", [raw if raw.startswith("0x") else "0x" + raw])
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        try:
            receipt = rpc(network, "eth_getTransactionReceipt", [sent])
        except WalletError:
            receipt = None
        if receipt:
            if int(receipt["status"], 16) != 1:
                raise WalletError(f"the transfer {sent} was mined but failed")
            return sent
        time.sleep(2)
    return sent  # sent, not yet confirmed: the hash can be followed on the explorer


def choose_option(requirements: dict, network: Network = BASE) -> dict:
    """The one offer this wallet will pay: exact USDC on the named network. Anything else is refused."""
    for option in requirements.get("accepts", []):
        if (option.get("scheme") == "exact" and option.get("network") == network.caip
                and str(option.get("asset", "")).lower() == network.usdc.lower()):
            return option
    offered = [(o.get("scheme"), o.get("network")) for o in requirements.get("accepts", [])]
    raise WalletError(f"the seller did not offer exact USDC on {network.label} (offered: {offered})")


def sign_payment(private_key, requirements: dict, option: dict, network: Network = BASE) -> dict:
    """The x402 payment payload: a signed, one-time authorization for exactly option['amount']."""
    if option.get("network") != network.caip or str(option.get("asset", "")).lower() != network.usdc.lower():
        raise WalletError(f"refusing to sign: the offer is not USDC on {network.label}")
    signer = account(private_key)
    amount = int(option["amount"])
    now = int(time.time())
    authorization = {
        "from": signer.address, "to": option["payTo"], "value": str(amount),
        "validAfter": str(now - 600), "validBefore": str(now + int(option.get("maxTimeoutSeconds", 300))),
        "nonce": "0x" + secrets.token_hex(32),
    }
    extra = option.get("extra") or {}
    signed = signer.sign_typed_data(
        domain_data={"name": extra.get("name", network.usdc_name), "version": extra.get("version", "2"),
                     "chainId": network.chain_id, "verifyingContract": network.usdc},
        message_types={"TransferWithAuthorization": [
            {"name": "from", "type": "address"}, {"name": "to", "type": "address"},
            {"name": "value", "type": "uint256"}, {"name": "validAfter", "type": "uint256"},
            {"name": "validBefore", "type": "uint256"}, {"name": "nonce", "type": "bytes32"}]},
        message_data={"from": authorization["from"], "to": authorization["to"], "value": amount,
                      "validAfter": int(authorization["validAfter"]),
                      "validBefore": int(authorization["validBefore"]),
                      "nonce": bytes.fromhex(authorization["nonce"][2:])},
    )
    signature = signed.signature.hex()
    if not signature.startswith("0x"):
        signature = "0x" + signature
    return {"x402Version": requirements.get("x402Version", 2), "resource": requirements.get("resource"),
            "accepted": option, "payload": {"signature": signature, "authorization": authorization}}
