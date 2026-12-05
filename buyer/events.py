"""What the status page shows, and the permanent record of every order.

Two files, both private to this computer:

- .cache/state.json: the order in hand, step by step, for the live status page;
- data/orders.json:  every order paid for with real USDC on mainnet, kept for
  good: its invoice, what was charged, the payment and tip transactions, and how
  delivery ended. It is what "check it afterwards" reads. Dry runs and testnet
  rehearsals are never written to it.

A code is never written to either: only a masked hint of it.
"""
from __future__ import annotations

import json
import secrets
import time

from . import config

STEPS = [
    ("heard", "Heard the order"),
    ("quoted", "Found it and priced it"),
    ("confirmed", "Buyer said yes"),
    ("created", "Order created with the shop"),
    ("paid", "Paid in USDC from the agent's wallet"),
    ("tipped", "Tip sent"),
    ("delivered", "Code delivered"),
]
PAYMENT_STEPS = [
    ("heard", "Heard the request"),
    ("resolved", "Found their wallet"),
    ("confirmed", "Sender said yes"),
    ("sent", "Sent in USDC from the agent's wallet"),
]
KEEP = 6  # earlier orders kept for the live page


def _path():
    return config.cache_file("state.json")


def _book_path():
    return config.data_file("orders.json")


def load() -> dict:
    path = _path()
    if not path.exists():
        return {"order": None, "history": []}
    try:
        return json.loads(path.read_text())
    except ValueError:
        return {"order": None, "history": []}


def book() -> dict[str, dict]:
    """Every kept order, by its id."""
    path = _book_path()
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text())
    except ValueError:
        return {}


def all_orders() -> list[dict]:
    """Every kept order, newest first."""
    return sorted(book().values(), key=lambda order: order.get("started") or 0, reverse=True)


def worth_keeping(order: dict) -> bool:
    """Only an order paid for with real USDC on mainnet is kept.

    Dry runs, testnet rehearsals, cancelled and misheard orders are shown live and then forgotten.
    """
    return bool(order.get("paid_real") and (order.get("invoice_id") or order.get("kind") == "payment"))


def prune() -> int:
    """Drop anything in the record that is not a mainnet order. Returns how many were dropped."""
    records = book()
    kept = {uid: order for uid, order in records.items() if worth_keeping(order)}
    if len(kept) != len(records):
        config.write_private(_book_path(), json.dumps(kept, ensure_ascii=False, indent=1))
    return len(records) - len(kept)


def keep(order: dict) -> None:
    """Write one order into the permanent record."""
    if not order.get("uid") or not worth_keeping(order):
        return
    records = book()
    records[order["uid"]] = order
    config.write_private(_book_path(), json.dumps(records, ensure_ascii=False, indent=1))


def _save(state: dict) -> None:
    state["updated"] = time.time()
    config.write_private(_path(), json.dumps(state, ensure_ascii=False))
    if state.get("order"):
        keep(state["order"])


def start(heard: str, source: str = "voice", **fields) -> None:
    """A new order (or payment, with kind="payment") begins: the one before it moves to the history."""
    state = load()
    if state.get("order"):
        state["history"] = ([state["order"]] + state.get("history", []))[:KEEP]
    now = time.time()
    uid = time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + "-" + secrets.token_hex(2)
    state["order"] = {"uid": uid, "started": now, "heard": heard, "source": source, "status": "working",
                      "steps": {"heard": {"at": now, "detail": heard}}, **fields}
    _save(state)


def step(key: str, detail: str = "", **fields) -> None:
    """One step done. Extra fields (item, price, invoice, transactions) are kept on the order."""
    state = load()
    order = state.get("order")
    if not order:
        return
    order["steps"][key] = {"at": time.time(), "detail": detail}
    order.update({k: v for k, v in fields.items() if v is not None})
    _save(state)


def note(**fields) -> None:
    """Facts about the order in hand that are not a step of their own."""
    state = load()
    order = state.get("order")
    if not order:
        return
    order.update({k: v for k, v in fields.items() if v is not None})
    _save(state)


def finish(status: str, message: str = "", **fields) -> None:
    """The order ends: done, cancelled, failed, or a dry run."""
    state = load()
    order = state.get("order")
    if not order:
        return
    order.update({"status": status, "message": message, "ended": time.time()})
    order.update({k: v for k, v in fields.items() if v is not None})
    _save(state)


def amend(uid: str, **fields) -> dict | None:
    """Update a kept order after the fact (a later delivery, a refund), and the live page if it shows it."""
    records = book()
    order = records.get(uid)
    if not order:
        return None
    order.update({k: v for k, v in fields.items() if v is not None})
    config.write_private(_book_path(), json.dumps(records, ensure_ascii=False, indent=1))
    state = load()
    for shown in [state.get("order")] + state.get("history", []):
        if shown and shown.get("uid") == uid:
            shown.update(order)
            state["updated"] = time.time()
            config.write_private(_path(), json.dumps(state, ensure_ascii=False))
            break
    return order


def mask(code_line: str) -> str:
    """A code as the audience may see it: its label and last four characters."""
    label, _, value = code_line.partition(": ")
    if not value:
        label, value = "code", code_line
    value = value.strip()
    if value.startswith("http"):
        return f"{label}: (a link, shown on the laptop only)"
    return f"{label}: {'•' * max(4, len(value) - 4)}{value[-4:]}"
