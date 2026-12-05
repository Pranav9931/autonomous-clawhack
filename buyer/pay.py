"""Paying a person: "send 2 USDC to Rahul".

The agent's wallet sends USDC on Base to a person saved under People, and to
nobody else. Every payment is read back and waits for a yes: there is no way to
skip that. The per-payment and per-day limits and the wallet's balance apply too.
"""
from __future__ import annotations

import datetime
import re
from dataclasses import dataclass

from . import config, contacts, events, orders, tip, wallet

VERBS = r"(?:send|pay|transfer|give|wire|tip)"   # "tip Rahul 1 dollar" is a payment of 1 dollar
UNITS = r"(?:usdc|usd|u\.s\.d\.c\.?|dollars?|bucks?|cents?)"
WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
         "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
         "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30,
         "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
NUMBER = r"(?:\$?\d+(?:\.\d+)?|half(?: an?)?|an?|" + "|".join(WORDS) + r")"
AMOUNT = re.compile(rf"\b(?P<number>{NUMBER}(?:[ -](?:{'|'.join(list(WORDS)[1:10])}))?)\s*(?P<unit>{UNITS})?(?=\W|$)",
                    re.IGNORECASE)
SEND = re.compile(rf"\b{VERBS}\b(?P<rest>.+)", re.IGNORECASE)
FILLER = re.compile(r"\b(please|now|right now|thanks|thank you|for me|on base|in usdc|worth of|of)\b", re.IGNORECASE)


# "send a tip to Rahul", "send Rahul a tip", "tip Rahul": a tip with no amount said
TIP_TO = re.compile(r"\b(?:send|give|pay|leave|drop)\s+(?:(?:a|the|my|one)\s+)?(?:small\s+|little\s+|quick\s+)?tip\s+(?:to|for)\s+(?P<who>.+)",
                    re.IGNORECASE)
TIP_AFTER = re.compile(r"\b(?:send|give|pay)\s+(?P<who>.+?)\s+(?:a|the|one)\s+(?:small\s+|little\s+|quick\s+)?tip\b", re.IGNORECASE)
TIP_VERB = re.compile(r"(?:^|\blam[pb]s?\b[\s,]*|\bplease\s+|\bcan you\s+|\bcould you\s+)tip\s+(?P<who>.+)", re.IGNORECASE)


class PayError(RuntimeError):
    pass


@dataclass
class Recipient:
    label: str             # what to call them aloud and on the page
    address: str
    ens: str | None = None
    saved: bool = False    # from the saved people, rather than a name looked up just now

    def spoken(self) -> str:
        name = self.label if self.saved else (self.ens or "that wallet").replace(".", " dot ")
        if self.saved and self.ens:
            name += f", {self.ens.replace('.', ' dot ')}"
        return f"{name}, wallet ending {' '.join(self.address[-4:])}"


@dataclass
class Sent:
    recipient: Recipient
    amount: float
    mode: str                     # "real", "testnet" or "dry_run"
    transaction: str | None = None
    transaction_url: str | None = None
    note: str = ""


def _number(text: str) -> float | None:
    text = text.lower().replace("$", "").strip()
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return float(text)
    if text.startswith("half"):
        return 0.5
    if text in ("a", "an"):
        return 1.0
    total, known = 0, False
    for part in re.split(r"[ -]", text):
        if part in WORDS:
            total, known = total + WORDS[part], True
    return float(total) if known else None


def parse_send(text: str) -> tuple[float, str] | None:
    """(amount in dollars, who it is for as heard), or None when the words aren't a payment request."""
    match = SEND.search(text)
    if not match:
        return None
    rest = match.group("rest")
    found = None
    for candidate in AMOUNT.finditer(rest):
        number, unit = candidate.group("number"), (candidate.group("unit") or "").lower()
        bare_word = not re.search(r"\d", number)
        if bare_word and not unit:
            continue                      # "a", "one" with no unit after it is part of a name or a sentence
        value = _number(number)
        if value is None:
            continue
        if unit.startswith("cent"):
            value /= 100
        found = (value, candidate.span())
        break
    if not found:
        return None
    value, (start, end) = found
    who = FILLER.sub(" ", rest[:start] + " " + rest[end:])
    who = re.sub(r"^\s*(?:to|for)\b", " ", who.strip(), flags=re.IGNORECASE)
    who = re.sub(r"\b(?:to|for)\s*$", " ", who.strip(), flags=re.IGNORECASE)
    after_to = re.search(r"\bto\s+(.+)$", who, re.IGNORECASE)   # "send a payment of 2 usdc to rahul"
    if after_to:
        who = after_to.group(1)
    who = re.sub(r"\s+", " ", who).strip(" .,!?")
    if not who or value <= 0:
        return None
    return round(value, 2), who


def parse_tip(text: str) -> str | None:
    """Who a spoken tip is for ("send a tip to Rahul"), or None when the words aren't a tip with no amount.

    A tip that names its own amount ("send a 2 USDC tip to Rahul") is an ordinary payment: parse_send has it.
    """
    if parse_send(text):
        return None
    for pattern in (TIP_TO, TIP_AFTER, TIP_VERB):
        match = pattern.search(text.strip())
        if match:
            who = FILLER.sub(" ", match.group("who"))
            who = re.sub(r"\s+", " ", who).strip(" .,!?")
            if who and who.lower() not in ("me", "you", "it", "them", "us"):
                return who
    return None


def recipient(who: str) -> Recipient:
    """The saved person a heard or typed name means. Nobody else can be paid.

    A payment goes only to someone saved under People, and only while their ENS name still points
    to the wallet that was shown when they were saved. An unsaved ENS name or a bare wallet address
    is refused, as is a name that fits two saved people, or one whose ENS name can't be checked now.
    """
    who = who.strip()
    try:
        person = contacts.find(who)
    except contacts.ContactError as error:
        raise PayError(f"I'm not sure who you mean: {error}") from error
    if not person:
        raise PayError(f"I only pay people saved under People, and I don't know {who}. "
                       "Add them on the status page first")
    if person.get("ens"):
        try:
            now = tip.resolve_ens(person["ens"])
        except tip.TipError as error:
            raise PayError(f"I couldn't check {person['name']}'s ENS name just now, so I didn't send anything "
                           f"({str(error)[:80]})") from error
        if now.lower() != person["address"].lower():
            raise PayError(f"{person['ens']} now points to a different wallet than when {person['name']} was "
                           "saved; save them again on the status page if that is right")
    return Recipient(person["name"], person["address"], person.get("ens"), saved=True)


def send(to: Recipient, amount: float, cfg: config.Config, *, testnet: bool = False, dry_run: bool = False,
         on_progress=lambda message: None) -> Sent:
    """Send USDC from the agent's wallet to a person, inside the spending limits."""
    missing = cfg.missing_for_purchase()
    if missing:
        raise PayError("not set up to pay yet; missing " + ", ".join(missing))
    if amount < 0.01:
        raise PayError("the smallest payment is one cent")
    # A payment to a person is exactly the amount asked for: no tip is added to it.
    if amount > cfg.max_usd_per_order:
        raise PayError(f"{amount:.2f} dollars is over the limit of {cfg.max_usd_per_order:.2f} for one payment")
    if not testnet and orders.spent_today() + amount > cfg.max_usd_per_day:
        raise PayError(f"this would pass today's limit of {cfg.max_usd_per_day:.2f} dollars "
                       f"({orders.spent_today():.2f} already spent)")
    network = wallet.BASE_SEPOLIA if testnet else wallet.BASE
    unit = "USDC" if network.real_money else "test USDC"
    mode = "dry_run" if dry_run else "testnet" if testnet else "real"
    if dry_run:
        note = f"Dry run: {amount:.2f} {unit} would go to {to.address}. Nothing was sent."
        events.finish("dry_run", note, mode=mode)
        return Sent(to, amount, mode, note=note)

    owner = wallet.address(cfg.wallet_key)
    on_progress(f"sending {amount:.2f} {unit}")
    try:
        paid = tip.transfer(cfg.wallet_key, to.address, round(amount * 1_000_000), network)
    except (tip.TipError, wallet.WalletError) as error:
        raise PayError(f"the payment was not sent: {error}") from error
    day = datetime.date.today().isoformat()
    entry = {"event": "paid" if network.real_money else "paid_testnet", "day": day, "invoice_id": None,
             "kind": "payment", "to": to.address, "name": to.ens or to.label, "transaction": paid.transaction}
    entry["paid_usdc" if network.real_money else "test_usdc"] = paid.amount_usdc
    orders._record(entry)
    events.step("sent", f"{paid.amount_usdc:.2f} {unit} on {network.label}",
                paid_usdc=paid.amount_usdc, paid_real=network.real_money, transaction=paid.transaction,
                transaction_url=paid.transaction_url, pay_to=to.address, payer=owner, network=network.label,
                mode=mode)
    note = f"Sent {paid.amount_usdc:.2f} {unit} to {to.label}" + (f" ({to.ens})" if to.ens and to.ens != to.label else "") + "."
    events.finish("done", note, mode=mode)
    return Sent(to, paid.amount_usdc, mode, paid.transaction, paid.transaction_url, note)
