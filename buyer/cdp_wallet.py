"""The agent's wallet held by Coinbase (a CDP server wallet), not as a key in .env.

With WALLET_BACKEND=cdp the private key never exists on this computer: Coinbase
keeps it, and this program asks for a signature each time it needs one. The rest
of the code can't tell the difference, because the object here answers the same
four questions an eth-account key does: its address, sign a message, sign typed
data, sign a transaction.

The cdp-sdk package is imported only when this backend is used.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import time

from . import config, wallet

NETWORK_NAMES = {"base": "base", "base-sepolia": "base-sepolia"}   # ours -> Coinbase's
FACILITATOR_HOST = "api.cdp.coinbase.com"      # as in the SDK: cdp.x402.x402.COINBASE_FACILITATOR_BASE_URL
FACILITATOR_ROUTE = "/platform/v2/x402"        # and COINBASE_FACILITATOR_V2_ROUTE


class CdpError(wallet.WalletError):
    pass


def _run(make_coroutine):
    """Run one async SDK call from this synchronous, threaded program, on a loop of its own."""
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(make_coroutine())).result(timeout=90)


class CdpWallet:
    """A Coinbase server wallet, connected on first use."""

    kind = "cdp"

    def __init__(self, api_key_id: str, api_key_secret: str, wallet_secret: str, name: str = "lamp-agent"):
        self.api_key_id, self.api_key_secret, self.wallet_secret, self.name = (
            api_key_id, api_key_secret, wallet_secret, name)
        self._account = None
        self._address: str | None = None

    # ---- connecting ---------------------------------------------------------

    def _client(self):
        try:
            from cdp import CdpClient
        except ImportError as error:
            raise CdpError("the Coinbase SDK is not installed: pip install cdp-sdk") from error
        return CdpClient(api_key_id=self.api_key_id, api_key_secret=self.api_key_secret,
                         wallet_secret=self.wallet_secret)

    def _connect(self):
        """The wallet's account at Coinbase, made the first time under this name, found again after."""
        from cdp import EvmLocalAccount

        async def find():
            async with self._client() as cdp:
                server_account = await cdp.evm.get_or_create_account(name=self.name)
                return EvmLocalAccount(server_account)   # a synchronous signer for that account
        try:
            return _run(find)
        except CdpError:
            raise
        except Exception as error:
            raise CdpError(f"Coinbase did not return the wallet '{self.name}': {str(error)[:200]}") from error

    def account(self):
        if self._account is None:
            self._account = self._connect()
            self._address = self._account.address
            config.write_private(config.cache_file("cdp_account.json"),
                                 json.dumps({"key": self.api_key_id, "name": self.name, "address": self._address}))
        return self._account

    @property
    def address(self) -> str:
        """The wallet's address. Remembered between runs, so pages that only show it don't call Coinbase."""
        if self._address is None:
            path = config.cache_file("cdp_account.json")
            if path.exists():
                try:
                    kept = json.loads(path.read_text())
                    if kept.get("key") == self.api_key_id and kept.get("name") == self.name:
                        self._address = kept["address"]
                except (ValueError, KeyError):
                    pass
        return self._address or self.account().address

    # ---- the three signatures, as eth-account names them --------------------

    def _ask(self, what: str, call):
        try:
            return call(self.account())
        except CdpError:
            raise
        except Exception as error:
            raise CdpError(f"Coinbase refused to {what}: {str(error)[:240]}") from error

    def sign_message(self, signable_message):
        """Sign an EIP-191 message.

        The SDK adapter's own sign_message sends the message as hex digits and Coinbase signs those
        digits as text (seen with cdp-sdk 1.53: the signature recovers to the wallet only for the hex
        string, not for the message). So the message is hashed here, as EIP-191 says, and that hash
        is signed: the same call the adapter itself uses for typed data.
        """
        from eth_account.messages import _hash_eip191_message

        return self._ask("sign the message",
                         lambda a: a.unsafe_sign_hash(_hash_eip191_message(signable_message)))

    def sign_typed_data(self, domain_data=None, message_types=None, message_data=None, full_message=None):
        return self._ask("sign the payment", lambda a: a.sign_typed_data(
            domain_data=domain_data, message_types=message_types, message_data=message_data,
            full_message=full_message))

    def sign_transaction(self, transaction_dict):
        return self._ask("sign the transaction", lambda a: a.sign_transaction(transaction_dict))

    # ---- extras a Coinbase wallet has ---------------------------------------

    def request_faucet(self, network_key: str, token: str = "usdc") -> str:
        """Ask Coinbase's faucet for test tokens on a test network. Returns the faucet's transaction hash."""
        if network_key != "base-sepolia":
            raise CdpError("the faucet only gives test tokens, on Base Sepolia")
        owner = self.address

        async def ask():
            async with self._client() as cdp:
                return await cdp.evm.request_faucet(address=owner, network=NETWORK_NAMES[network_key], token=token)
        try:
            return _run(ask)
        except Exception as error:
            raise CdpError(f"the faucet refused: {str(error)[:200]}") from error

    def facilitator(self) -> tuple[str, dict[str, str]]:
        """Coinbase's own x402 facilitator and the headers that authorise one /settle call to it."""
        # Built the way the SDK's own x402 helper builds them, without importing that module
        # (importing it prints a terms notice about a search feature this program does not use).
        from cdp.auth.utils.http import GetAuthHeadersOptions, get_auth_headers

        headers = get_auth_headers(GetAuthHeadersOptions(
            api_key_id=self.api_key_id, api_key_secret=self.api_key_secret, request_host=FACILITATOR_HOST,
            request_path=FACILITATOR_ROUTE + "/settle", request_method="POST"))
        return f"https://{FACILITATOR_HOST}{FACILITATOR_ROUTE}", dict(headers)


def from_settings(env: dict) -> CdpWallet | None:
    """The Coinbase wallet the settings describe, or None when a setting is missing."""
    key_id, secret, wallet_secret = (env.get("CDP_API_KEY_ID"), env.get("CDP_API_KEY_SECRET"),
                                     env.get("CDP_WALLET_SECRET"))
    if not (key_id and secret and wallet_secret):
        return None
    return CdpWallet(key_id, secret.replace("\\n", "\n"), wallet_secret, env.get("CDP_ACCOUNT_NAME") or "lamp-agent")


def wait_for(check, seconds: float = 45, every: float = 3) -> bool:
    """Poll until check() is true, or the time is up."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(every)
    return check()
