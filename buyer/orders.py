"""Quote, then buy: the rules that keep the agent's spending inside its limits."""
from __future__ import annotations

import datetime
import json
import random
import re
import time
from dataclasses import asdict, dataclass

from . import bitrefill, config, events, wallet, x402api
from . import testnet as testnet_pay
from . import tip as tipping

# What people say -> the Bitrefill product that fits, per country. Anything else is searched for.
ALIASES = {
    "CN": {
        "coffee": "luckin-coffee-china", "luckin": "luckin-coffee-china", "latte": "luckin-coffee-china",
        "americano": "luckin-coffee-china", "starbucks": "starbucks-china",
        # ChaPanda (茶百道) is the tea shop: the one product bought and delivered for real, 5 Dec 2026
        "tea": "cha-panda-card-china", "milk tea": "cha-panda-card-china", "bubble tea": "cha-panda-card-china",
        "boba": "cha-panda-card-china", "cha panda": "cha-panda-card-china", "chapanda": "cha-panda-card-china",
        "panda": "cha-panda-card-china", "heytea": "heytea-china",
        "kfc": "kfc-china", "chicken": "kfc-china", "pizza": "pizza-hut-china",
        "groceries": "dingdong-maicai-china",
    },
}


class OrderError(RuntimeError):
    pass


class CooldownError(OrderError):
    """Too soon after the last coffee. Its message is what the lamp says, as it is."""


# ---- the coffee cooldown -----------------------------------------------------

COFFEE = {"luckin-coffee-china", "starbucks-china", "tim-hortons-china"}
TOO_MUCH_CAFFEINE = (
    "You've had too much caffeine today. Ask me again in {left}.",
    "Easy there. Your last coffee was {ago} ago and I can hear your heart from here. Try again in {left}.",
    "No more coffee for now: I'm a lamp, not an enabler. Come back in {left}.",
    "Your blood is mostly espresso already. The next coffee unlocks in {left}.",
    "I admire the ambition, but you had one {ago} ago. Drink some water and ask me in {left}.",
)


def _cooldown_file():
    return config.cache_file("cooldown.json")


def last_coffee() -> float | None:
    """When the last coffee was ordered, as a timestamp, or None."""
    path = _cooldown_file()
    if not path.exists():
        return None
    try:
        return float(json.loads(path.read_text()).get("coffee"))
    except (ValueError, TypeError):
        return None


def note_coffee(slug: str) -> None:
    """A coffee went through just now: the cooldown starts."""
    if slug in COFFEE:
        config.write_private(_cooldown_file(), json.dumps({"coffee": time.time(), "product": slug}))


def spoken_time(seconds: float) -> str:
    """A length of time as someone would say it: "2 hours and 10 minutes", "45 minutes", "under a minute"."""
    minutes = int((seconds + 59) // 60)
    if minutes <= 1:
        return "a minute" if seconds >= 30 else "under a minute"
    hours, minutes = divmod(minutes, 60)
    parts = []
    if hours:
        parts.append(f"{hours} hour{'s' if hours != 1 else ''}")
    if minutes:
        parts.append(f"{minutes} minute{'s' if minutes != 1 else ''}")
    return " and ".join(parts)


def coffee_wait(slug: str, cfg: config.Config) -> float:
    """Seconds still to wait before this can be ordered; 0 when it can be ordered now."""
    if slug not in COFFEE or cfg.coffee_cooldown_minutes <= 0:
        return 0.0
    last = last_coffee()
    if last is None:
        return 0.0
    return max(0.0, last + cfg.coffee_cooldown_minutes * 60 - time.time())


def check_cooldown(slug: str, cfg: config.Config) -> None:
    """Refuse a coffee ordered too soon after the last one, with a line for the lamp to say."""
    left = coffee_wait(slug, cfg)
    if left > 0:
        ago = time.time() - (last_coffee() or time.time())
        raise CooldownError(random.choice(TOO_MUCH_CAFFEINE).format(left=spoken_time(left), ago=spoken_time(ago)))


@dataclass
class Quote:
    slug: str
    name: str
    package_value: str
    currency: str
    price_usd: float
    instructions: str = ""

    def spoken(self) -> str:
        article = "an" if re.match(r"(8|11|18)", self.package_value) else "a"   # "an 18 CNY card"
        return (f"{self.name}, {article} {self.package_value} {self.currency} card, "
                f"for {self.price_usd:.2f} US dollars in USDC")


@dataclass
class Receipt:
    invoice_id: str
    quote: Quote
    paid_usdc: float
    transaction: str | None
    delivered: bool
    redemption: list[str]
    note: str = ""
    mode: str = "real"  # "real", "testnet" (test USDC, no real code) or "dry_run" (nothing paid)
    tip_usdc: float = 0.0
    tip_transaction: str | None = None
    tip_problem: str = ""   # why the tip was not sent, when it wasn't
    tip_real: bool = False  # whether the tip was real USDC (it can be, even in a testnet rehearsal)


def resolve(item: str, cfg: config.Config) -> str:
    """The product slug for what was asked: a known alias first, then Bitrefill's search."""
    wanted = re.sub(r"[^a-z0-9 ]", " ", item.lower()).strip()
    aliases = ALIASES.get(cfg.country, {})
    for phrase in sorted(aliases, key=len, reverse=True):
        if re.search(rf"\b{re.escape(phrase)}\b", wanted):
            return aliases[phrase]
    if re.fullmatch(r"[a-z0-9_]+(-[a-z0-9_]+)+", item.strip()):
        return item.strip()
    # Bitrefill's search is loose: keep only a product whose own name holds a word that was asked for.
    words = [w for w in wanted.split() if len(w) > 2]
    for product in bitrefill.search(wanted or item, cfg.country):
        label = f"{product.name} {product.slug}".lower()
        if product.in_stock and any(re.search(rf"\b{re.escape(w)}", label) for w in words):
            return product.slug
    known = ", ".join(sorted({p for p in aliases if " " not in p})[:6])
    raise OrderError(f"I can't find {item} to buy with USDC here" + (f"; I can order: {known}" if known else ""))


def quote(item: str, cfg: config.Config, *, to_buy: bool = True) -> Quote:
    """Find the product and its price. When it is to be bought, a coffee still cooling down is refused here."""
    slug = resolve(item, cfg)
    if to_buy:
        check_cooldown(slug, cfg)
    info = bitrefill.details(slug)
    if not info.in_stock:
        raise OrderError(f"{info.name or slug} is out of stock")
    if "usdc_base" not in info.payment_methods:
        raise OrderError(f"{info.name or slug} cannot be paid with USDC on Base")
    affordable = [p for p in info.packages if p.price_usd + cfg.tip_usdc <= cfg.max_usd_per_order]
    if not affordable:
        cheapest = min((p.price_usd for p in info.packages), default=None)
        detail = f"its cheapest card is {cheapest:.2f} dollars" if cheapest else "it lists no fixed amounts"
        raise OrderError(f"{info.name or slug} is over the {cfg.max_usd_per_order:.2f} dollar limit: {detail}")
    package = min(affordable, key=lambda p: p.price_usd)
    return Quote(slug=slug, name=info.name or slug, package_value=package.value, currency=package.currency,
                 price_usd=package.price_usd, instructions=info.instructions)


def recent_failures(slug: str, hours: float = 24) -> int:
    """How many paid orders of this product the shop failed to deliver lately."""
    since = time.time() - hours * 3600
    return sum(1 for order in events.all_orders()
               if order.get("product") == slug and order.get("status") == "failed"
               and order.get("paid_real") and (order.get("started") or 0) >= since)


def failure_warning(slug: str) -> str:
    """Words for the quote when buying this again is likely to fail the same way; empty otherwise."""
    count = recent_failures(slug)
    if not count:
        return ""
    times = "once" if count == 1 else f"{count} times"
    return f" Be warned: the shop took payment for this {times} today and failed to deliver it."


# ---- the ledger: what was spent, never the codes ---------------------------

def _ledger_path():
    return config.cache_file("orders.jsonl")


def ledger() -> list[dict]:
    path = _ledger_path()
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _record(entry: dict) -> None:
    path = _ledger_path()
    existing = path.read_text() if path.exists() else ""
    config.write_private(path, existing + json.dumps(entry) + "\n")


def spent_today() -> float:
    today = datetime.date.today().isoformat()
    return sum(e.get("paid_usdc", 0) for e in ledger()
               if e.get("day") == today and e.get("event") in ("paid", "tip"))


def _tip(cfg: config.Config, network: wallet.Network, day: str, invoice_id: str, on_progress) -> dict:
    """Send the tip that follows every payment. It never undoes an order: a failure is reported, not raised."""
    if cfg.tip_usdc <= 0:
        return {}
    unit = "USDC" if network.real_money else "test USDC"
    on_progress(f"tipping {cfg.tip_name} {cfg.tip_usdc:.2f} {unit}")
    try:
        sent = tipping.send(cfg.wallet_key, cfg, network)
    except (tipping.TipError, wallet.WalletError) as error:
        problem = f"The {cfg.tip_usdc:.2f} {unit} tip to {cfg.tip_name} was not sent: {error}"
        _record({"event": "tip_failed", "day": day, "invoice_id": invoice_id, "why": str(error)[:300]})
        events.step("tip_failed", problem)
        return {"tip_problem": problem}
    entry = {"event": "tip" if network.real_money else "tip_testnet", "day": day, "invoice_id": invoice_id,
             "to": sent.pay_to, "name": cfg.tip_name, "transaction": sent.transaction,
             "via": (sent.raw or {}).get("via")}
    entry["paid_usdc" if network.real_money else "test_usdc"] = sent.amount_usdc
    _record(entry)
    events.step("tipped", f"{sent.amount_usdc:.2f} {unit} to {cfg.tip_name} ({sent.pay_to[:6]}…{sent.pay_to[-4:]})",
                tip_usdc=sent.amount_usdc, tip_url=sent.transaction_url, tip_transaction=sent.transaction,
                tip_to=sent.pay_to, tip_name=cfg.tip_name, tip_network=network.label,
                tip_real=network.real_money)
    return {"tip_usdc": sent.amount_usdc, "tip_transaction": sent.transaction, "tip_real": network.real_money}


def tip_only(cfg: config.Config, network: wallet.Network, on_progress=lambda message: None) -> dict:
    """Send one tip by itself, to try the tip without placing an order. Held to the day's limit."""
    missing = cfg.missing_for_purchase()
    if missing:
        raise OrderError("not set up yet; missing " + ", ".join(missing))
    if cfg.tip_usdc <= 0:
        raise OrderError("the tip is turned off (TIP_USDC=0)")
    if network.real_money and spent_today() + cfg.tip_usdc > cfg.max_usd_per_day:
        raise OrderError(f"this would pass today's limit of {cfg.max_usd_per_day:.2f} dollars")
    return _tip(cfg, network, datetime.date.today().isoformat(), "tip-only", on_progress)


def buy(q: Quote, cfg: config.Config, *, dry_run: bool = False, testnet: bool = False, real_tip: bool = False,
        wait_seconds: int = 180, on_progress=lambda message: None) -> Receipt:
    """Create the order, pay it from the wallet, wait for delivery.

    dry_run stops after the order is created. testnet also creates the real order and leaves
    it unpaid, then runs the payment step for real on Base Sepolia, in test USDC. real_tip, in a
    testnet run, sends the tip in real USDC on Base all the same: the one part that costs money.
    """
    missing = cfg.missing_for_purchase()
    if missing:
        raise OrderError("not set up to buy yet; missing " + ", ".join(missing))
    check_cooldown(q.slug, cfg)          # no path to a second coffee skips this
    total = q.price_usd + cfg.tip_usdc   # the tip is part of what the order costs
    if total > cfg.max_usd_per_order:
        raise OrderError(f"{total:.2f} dollars is over the per-order limit of {cfg.max_usd_per_order:.2f}")
    already = spent_today()
    if already + total > cfg.max_usd_per_day:
        raise OrderError(f"this would pass today's limit of {cfg.max_usd_per_day:.2f} dollars "
                         f"({already:.2f} already spent)")
    if not dry_run and not testnet:
        balance = wallet.usdc_balance(wallet.address(cfg.wallet_key))
        if balance < total:
            raise OrderError(f"the wallet holds {balance:.2f} USDC and this costs about {total:.2f}")

    on_progress("creating the order")
    invoice = x402api.create_invoice(cfg.wallet_key, q.slug, q.package_value)
    # The order may differ from the quote by rounding, never by more than 2% or past the limit.
    ceiling = min(q.price_usd * 1.02 + 0.01, cfg.max_usd_per_order)
    if invoice.price_usdc > ceiling:
        raise OrderError(f"the order came back at {invoice.price_usdc:.2f} USDC, above the quoted "
                         f"{q.price_usd:.2f}; nothing was paid")
    day = datetime.date.today().isoformat()
    _record({"event": "created", "day": day, "invoice_id": invoice.invoice_id, "quote": asdict(q),
             "price_usdc": invoice.price_usdc})
    events.step("created", f"{invoice.price_usdc:.2f} USDC, order {invoice.invoice_id[:8]}",
                invoice_id=invoice.invoice_id, shop="Bitrefill", product=q.slug, item=q.name,
                face_value=f"{q.package_value} {q.currency}", price_usd=q.price_usd,
                invoice_usdc=invoice.price_usdc, payer=wallet.address(cfg.wallet_key),
                place=cfg.place.name, mode="dry_run" if dry_run else "testnet" if testnet else "real")
    if dry_run:
        note = f"dry run: order created for {invoice.price_usdc:.2f} USDC and left unpaid"
        events.finish("dry_run", note, mode="dry_run")
        return Receipt(invoice.invoice_id, q, 0.0, None, False, [], note=note, mode="dry_run")

    if testnet:
        on_progress("paying on the test network")
        payment = testnet_pay.pay(cfg.wallet_key)
        _record({"event": "paid_testnet", "day": day, "invoice_id": invoice.invoice_id,
                 "test_usdc": payment.amount_usdc, "transaction": payment.transaction})
        events.step("paid", f"{payment.amount_usdc:.2f} test USDC on {payment.network.label}, no gas",
                    paid_usdc=payment.amount_usdc, transaction=payment.transaction,
                    transaction_url=payment.transaction_url, mode="testnet", pay_to=payment.pay_to,
                    network=payment.network.label, paid_real=False)
        tipped = _tip(cfg, wallet.BASE if real_tip else payment.network, day, invoice.invoice_id, on_progress)
        events.step("delivered", "test run: no real code is issued")
        money = (f"The {tipped['tip_usdc']:.2f} USDC tip to {cfg.tip_name} was real."
                 if tipped.get("tip_real") else "No real money moved.")
        note = (f"Testnet rehearsal: paid {payment.amount_usdc:.2f} test USDC to the x402 test merchant. "
                f"The real order ({invoice.price_usdc:.2f} USDC) was created and left unpaid. {money}")
        if tipped.get("tip_problem"):
            note += " " + tipped["tip_problem"]
        events.finish("done", note, mode="testnet", real_tip=bool(tipped.get("tip_real")))
        note_coffee(q.slug)   # a rehearsal starts the cooldown too, so it can be shown
        return Receipt(invoice.invoice_id, q, payment.amount_usdc, payment.transaction, True, [], note=note,
                       mode="testnet", **tipped)

    on_progress(f"paying {invoice.price_usdc:.2f} USDC")
    payment = x402api.pay(cfg.wallet_key, invoice)
    _record({"event": "paid", "day": day, "invoice_id": invoice.invoice_id, "paid_usdc": payment.amount_usdc,
             "pay_to": payment.pay_to, "transaction": payment.transaction})
    events.step("paid", f"{payment.amount_usdc:.2f} USDC to {payment.pay_to[:8]}…{payment.pay_to[-4:]}, no gas",
                paid_usdc=payment.amount_usdc, transaction=payment.transaction,
                transaction_url=payment.transaction_url, mode="real", pay_to=payment.pay_to,
                network=payment.network.label, paid_real=True)
    events.note(invoice_file=save_invoice(invoice.invoice_id, created=invoice.raw, payment=payment.raw,
                                          payment_transaction=payment.transaction, ordered_for=_for_whom(cfg)),
                ordered_for=cfg.contact_name)
    tipped = _tip(cfg, wallet.BASE, day, invoice.invoice_id, on_progress)

    on_progress("waiting for delivery")
    deadline = time.monotonic() + wait_seconds
    state = x402api.status(cfg.wallet_key, invoice.invoice_id)
    while not state.delivered and not state.failed and time.monotonic() < deadline:
        time.sleep(8)
        state = x402api.status(cfg.wallet_key, invoice.invoice_id)
    _record({"event": "status", "day": day, "invoice_id": invoice.invoice_id,
             "payment_status": state.payment_status, "delivery_status": state.delivery_status})
    note = ""
    if state.failed:
        note = (f"paid, but the shop failed to deliver and no code was issued ({state.problem or state.delivery_status}). "
                f"Do not pay again. Bitrefill refunds this by hand: contact their support with order {invoice.invoice_id}")
    elif not state.delivered:
        note = (f"paid; delivery still pending ({state.payment_status}). "
                f"Check again with: python -m buyer status {invoice.invoice_id}")
    elif not state.codes:
        note = f"delivered, but no code came back yet. Run: python -m buyer status {invoice.invoice_id}"
    if tipped.get("tip_problem"):
        note = (note + " " if note else "") + tipped["tip_problem"]
    events.note(**_delivery_facts(state))
    if state.raw:
        save_invoice(invoice.invoice_id, status=state.raw)
    if state.delivered:
        note_coffee(q.slug)
        hint = "; ".join(events.mask(line) for line in state.codes) or "delivered"
        events.step("delivered", hint)
        events.finish("done", note or f"Redeem in the shop's app. {q.instructions}".strip())
    else:
        events.finish("failed" if state.failed else "working", note)
    return Receipt(invoice.invoice_id, q, payment.amount_usdc, payment.transaction, state.delivered,
                   state.codes, note=note, **tipped)


SECRET_FIELDS = ("code", "pin", "link", "redemption_code", "redemption_link")


def _redact(value, key: str = ""):
    """A copy with any code masked: the copy on disk is a record, not a way to spend."""
    if isinstance(value, dict):
        return {k: _redact(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v, key) for v in value]
    if isinstance(value, str) and value and key in SECRET_FIELDS:
        return events.mask(f"{key}: {value}").split(": ", 1)[1]
    return value


def invoice_file(invoice_id: str):
    folder = config.data_file("invoices")
    folder.mkdir(mode=0o700, exist_ok=True)
    return folder / f"{invoice_id}.json"


def save_invoice(invoice_id: str, **parts) -> str:
    """Keep what the shop returned for this invoice, adding to what is already kept. Returns the file's path."""
    path = invoice_file(invoice_id)
    kept = {}
    if path.exists():
        try:
            kept = json.loads(path.read_text())
        except ValueError:
            kept = {}
    kept.setdefault("invoice_id", invoice_id)
    kept.setdefault("shop", "Bitrefill")
    for name, value in parts.items():
        if value is not None:
            kept[name] = _redact(value)
    kept["saved"] = time.strftime("%Y-%m-%d %H:%M:%S %z")
    config.write_private(path, json.dumps(kept, ensure_ascii=False, indent=1))
    return str(path)


def _for_whom(cfg: config.Config) -> dict:
    return {"place": cfg.place.name, "address": cfg.place.address, "address_local": cfg.place.address_local,
            "name": cfg.contact_name, "phone": cfg.contact_phone}


def _delivery_facts(state: x402api.Status) -> dict:
    """What the shop says about an order, as kept on its record. Never a code."""
    info = state.raw.get("redemption_info") or {}
    shop_orders = [o.get("id") for o in info.get("orders", []) if isinstance(o, dict) and o.get("id")] \
        if isinstance(info, dict) else []
    reasons = [o.get("failure_reason") for o in info.get("orders", []) if isinstance(o, dict)
               and o.get("failure_reason")] if isinstance(info, dict) else []
    return {"payment_status": state.payment_status, "delivery_status": state.delivery_status,
            "problem": state.problem or None, "shop_orders": shop_orders or None, "checked": time.time(),
            "shop_error": state.raw.get("error_code"), "shop_reasons": reasons or None,
            "shop_says": state.raw.get("agent_instructions")}


def refresh(uid: str, cfg: config.Config) -> dict | None:
    """Ask the shop again about a kept order that was really paid for, and update its record."""
    order = events.book().get(uid)
    if not order or not order.get("invoice_id") or not order.get("paid_real") or not cfg.wallet_key:
        return order
    payer = order.get("payer")
    if payer and payer.lower() != wallet.address(cfg.wallet_key).lower():
        return order   # paid by a different wallet than the one in use now: only that wallet can ask
    state = x402api.status(cfg.wallet_key, order["invoice_id"])
    if state.payment_status == "not_paid_by_this_wallet":
        return order   # the shop won't tell this wallet about it: leave the record as it is
    facts = _delivery_facts(state)
    if state.raw:
        facts["invoice_file"] = save_invoice(order["invoice_id"], status=state.raw, ordered_for=_for_whom(cfg),
                                             payment_transaction=order.get("transaction"))
    if state.delivered and order.get("status") != "done":
        steps = dict(order.get("steps") or {})
        steps["delivered"] = {"at": time.time(), "detail": "; ".join(events.mask(c) for c in state.codes) or "delivered"}
        facts.update(status="done", steps=steps,
                     message=f"Delivered. Read the code with: python -m buyer status {order['invoice_id']}")
    elif state.failed and order.get("status") not in ("failed", "refunded"):
        facts.update(status="failed")
    return events.amend(uid, **facts)


def backfill() -> int:
    """Bring mainnet orders made before the permanent record existed into it, from the spending ledger.

    Also drops anything in the record that is not a mainnet order.
    """
    events.prune()
    known = {o.get("invoice_id") for o in events.book().values()}
    by_invoice: dict[str, list[dict]] = {}
    for entry in ledger():
        if entry.get("invoice_id") and entry["invoice_id"] != "tip-only":
            by_invoice.setdefault(entry["invoice_id"], []).append(entry)
    added = 0
    for index, (invoice_id, entries) in enumerate(by_invoice.items()):
        created = next((e for e in entries if e["event"] == "created"), None)
        if invoice_id in known or not created or not any(e["event"] == "paid" for e in entries):
            continue   # only orders paid for with real USDC are kept
        day = created.get("day", "")
        try:
            started = time.mktime(time.strptime(day, "%Y-%m-%d")) + index   # the ledger kept the day, not the hour
        except ValueError:
            started = float(index)
        q = created.get("quote") or {}
        order = {"uid": f"{day.replace('-', '')}-ledger-{invoice_id[:8]}", "started": started, "time_known": False,
                 "heard": f"order {q.get('name', 'unknown')}", "source": "imported from the ledger",
                 "invoice_id": invoice_id, "shop": "Bitrefill", "product": q.get("slug"), "item": q.get("name"),
                 "face_value": f"{q.get('package_value', '')} {q.get('currency', '')}".strip() or None,
                 "price_usd": q.get("price_usd"), "invoice_usdc": created.get("price_usdc"),
                 "steps": {"created": {"at": started, "detail": f"{created.get('price_usdc', 0):.2f} USDC"}},
                 "status": "dry_run", "mode": "dry_run", "message": "Created and left unpaid."}
        for e in entries:
            real = e["event"] in ("paid", "tip")
            net = wallet.BASE if real else wallet.BASE_SEPOLIA
            link = f"{net.explorer}/tx/{e['transaction']}" if str(e.get("transaction", "")).startswith("0x") else None
            if e["event"] in ("paid", "paid_testnet"):
                amount = e.get("paid_usdc", e.get("test_usdc", 0))
                order.update(mode="real" if real else "testnet", paid_real=real, paid_usdc=amount,
                             transaction=e.get("transaction"), transaction_url=link, pay_to=e.get("pay_to"),
                             network=net.label, status="working" if real else "done",
                             message="" if real else "Testnet rehearsal: the real order was left unpaid.")
                order["steps"]["paid"] = {"at": started, "detail": f"{amount:.2f} {'USDC' if real else 'test USDC'}"}
            elif e["event"] in ("tip", "tip_testnet"):
                amount = e.get("paid_usdc", e.get("test_usdc", 0))
                order.update(tip_usdc=amount, tip_transaction=e.get("transaction"), tip_url=link, tip_to=e.get("to"),
                             tip_name=e.get("name"), tip_network=net.label, tip_real=real)
                if real and order.get("mode") == "testnet":
                    order["real_tip"] = True
                order["steps"]["tipped"] = {"at": started, "detail": f"{amount:.2f} {'USDC' if real else 'test USDC'} to {e.get('name')}"}
            elif e["event"] == "status":
                order.update(payment_status=e.get("payment_status"), delivery_status=e.get("delivery_status"))
                if e.get("delivery_status") == "all_delivered":
                    order.update(status="done")
                    order["steps"]["delivered"] = {"at": started, "detail": "delivered"}
                elif e.get("delivery_status") in ("all_error", "partial_delivery"):
                    order.update(status="failed", message="Paid, but the shop failed to deliver. No code was issued.")
        events.keep(order)
        added += 1
    return added


def check(invoice_id: str, cfg: config.Config) -> x402api.Status:
    """Look an earlier order up again; only the wallet that paid can read its code."""
    if cfg.missing_for_purchase():
        raise OrderError("no wallet key in .env")
    return x402api.status(cfg.wallet_key, invoice_id)
