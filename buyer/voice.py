"""The conversation: hear an order, quote it aloud, wait for yes, buy, report.

Runs on the laptop. With a lamp (real or `lm sim`) it listens on voice/heard and
speaks through voice/say; with --console it uses the keyboard and the screen, so
the same flow can be shown with no lamp at all.
"""
from __future__ import annotations

import queue
import re
import sys
import threading
import time

from . import bitrefill, config, events, luckin, orders, pay, wallet, x402api

# "order …" and "buy …" start an order; "get" and "grab" only as "get me …", which ordinary talk rarely says.
ORDER = re.compile(r"\b(?:(?:order|buy)(?:\s+(?:me|us))?|(?:get|grab)\s+(?:me|us))\s+"
                   r"(?:(?:a|an|some|the|one)\s+)?(?P<item>[\w' -]{2,60})", re.IGNORECASE)
YES = re.compile(r"\b(yes|yeah|yep|yup|confirm|confirmed|do it|go ahead|sure|please do|buy it)\b", re.IGNORECASE)
NO = re.compile(r"\b(no|nope|cancel|stop|never ?mind|don't|do not)\b", re.IGNORECASE)
CONFIRM_WITHIN = 30  # seconds to answer the quote
# Things people ask for that can't be bought here: the lamp says so, where anything else unknown is ignored.
UNAVAILABLE = ("coke", "cola", "pepsi", "soda")
SHOW_ALL = False     # print every line heard, not only the ones acted on (lamp --show-all-heard)


def order_keywords(cfg: config.Config) -> set[str]:
    """The words that make a heard line an order: what can be bought, and what is known not to be."""
    return set(orders.ALIASES.get(cfg.country, {})) | set(UNAVAILABLE)


def mentions(text: str, words) -> bool:
    lowered = text.lower()
    return any(re.search(rf"\b{re.escape(word)}\b", lowered) for word in words)


def heard(text: str) -> None:
    """Print a heard line that is being acted on. With SHOW_ALL every line was printed already."""
    if not SHOW_ALL:
        print(f"HEARD: {text}", flush=True)
FAILURES = (orders.OrderError, bitrefill.BitrefillError, wallet.WalletError, x402api.ApiError, pay.PayError)


class LampUnreachable(RuntimeError):
    pass


NAMED = re.compile(r"\blam[pb]s?\b", re.IGNORECASE)   # "lamp", and how speech-to-text sometimes writes it
LONGEST_ORDER = 10   # words: an order is a short line, or one that names the lamp
LONGEST_ANSWER = 6   # words: a "yeah" inside a long sentence is conversation, not consent


def parse_order(text: str) -> str | None:
    """The item asked for, or None when the words aren't an order.

    A lamp in a busy room hears everyone. A long stretch of talk that never names
    the lamp is someone else's conversation, even if "order" is in it.
    """
    if len(text.split()) > LONGEST_ORDER and not NAMED.search(text):
        return None
    match = ORDER.search(text)
    if not match:
        return None
    item = re.sub(r"\b(please|now|for me|right now|thanks|thank you)\b", " ", match.group("item"), flags=re.IGNORECASE)
    item = re.sub(r"\s+", " ", item).strip(" -'")
    return item or None


class ConsoleVoice:
    """Keyboard in, screen out."""

    def __init__(self):
        self.heard: queue.Queue[str] = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in sys.stdin:
            if line.strip():
                self.heard.put(line.strip())
        self.heard.put("\x04")

    def say(self, text: str) -> None:
        print(f"LAMP: {text}", flush=True)

    def working(self, on: bool) -> None:
        pass

    def celebrate(self) -> None:
        pass

    def drain(self) -> None:
        pass


class LampVoice:
    """A lamp over the kit's bridge: hears on voice/heard, speaks with voice/say."""

    def __init__(self, host: str | None):
        import lamp  # the kit; only needed with a lamp

        self.lamp = lamp
        try:
            self.connection = lamp.connect(host) if host else lamp.connect()
        except lamp.LampError as error:
            raise LampUnreachable(
                f"can't reach a lamp at {host or 'LAMP (not set)'}.\n"
                "  - Real lamp: this computer must be on the lamp's own network, and LAMP must be the name on\n"
                "    its label (lamp-xxxx.local) or its IP address. Check with: lm doctor\n"
                "  - No lamp: run `lm sim` in another terminal and export the LAMP line it prints,\n"
                "    or add --console to use the keyboard.\n"
                f"  ({str(error).split(';')[0]})") from None
        self.heard: queue.Queue[str] = queue.Queue()
        self.glow = None
        self.last_said = ""
        lamp.subscribe("voice/heard", self._on_heard)

    def _on_heard(self, message) -> None:
        if not (isinstance(message, dict) and message.get("finished", True)):
            return
        text = str(message.get("text", "")).strip()
        if text and not is_echo(text, self.last_said):
            self.heard.put(text)

    def say(self, text: str) -> None:
        print(f"LAMP: {text}", flush=True)
        self.drain()            # what came before the lamp spoke is not an answer to it
        self.last_said = text   # the lamp's own words, if its microphone hears them, are not the buyer's
        try:
            outcome = self.lamp.say(text, timeout=40)
            if isinstance(outcome, dict) and outcome.get("outcome") != "spoken":
                print(f"  (not spoken aloud: {outcome})", flush=True)
        except self.lamp.LampError as error:
            print(f"  (not spoken aloud: {error})", flush=True)

    def working(self, on: bool) -> None:
        try:
            if on and self.glow is None:
                self.glow = self.lamp.light("purple", 3, wait=False)
            elif not on and self.glow is not None:
                self.glow.release()
                self.glow = None
        except self.lamp.LampError:
            self.glow = None

    def celebrate(self) -> None:
        try:
            self.lamp.light("green", 4, seconds=6, wait=False)
            self.lamp.gesture("nod", wait=False)
        except self.lamp.LampError as error:
            print(f"  (no nod: {error})", flush=True)

    def drain(self) -> None:
        """Forget what was heard before now."""
        while not self.heard.empty():
            self.heard.get_nowait()


def is_echo(heard: str, said: str) -> bool:
    """Whether a heard line is the lamp's own sentence coming back through its microphone."""
    words = re.findall(r"[a-z0-9']+", heard.lower())
    spoken = set(re.findall(r"[a-z0-9']+", said.lower()))
    if len(words) < 5 or not spoken:  # a short line is the buyer's answer, never an echo
        return False
    return sum(word in spoken for word in words) / len(words) >= 0.7


def _next(voice, seconds: float | None) -> str | None:
    try:
        return voice.heard.get(timeout=seconds)
    except queue.Empty:
        return None


def _confirmed(voice) -> bool | None:
    """True for a yes, False for a no, None when neither came in time."""
    deadline = time.monotonic() + CONFIRM_WITHIN
    while time.monotonic() < deadline:
        reply = _next(voice, max(0.1, deadline - time.monotonic()))
        if reply is None or reply == "\x04":
            return None
        if SHOW_ALL:
            print(f"HEARD: {reply}", flush=True)
        if len(reply.split()) > LONGEST_ANSWER and not NAMED.search(reply):
            continue   # room talk, not an answer to the lamp
        if NO.search(reply):
            heard(reply)
            return False
        if YES.search(reply):
            heard(reply)
            return True
    return None


def tip_words(cfg: config.Config) -> str:
    """The tip, said as part of the price, so a yes covers it."""
    if cfg.tip_usdc <= 0:
        return ""
    return f", plus a {round(cfg.tip_usdc * 100)} cent tip to {spoken_name(cfg.tip_name)}"


def spoken_name(name: str) -> str:
    """An ENS name as a voice can say it: alice.eth -> alice dot eth."""
    return name.replace(".", " dot ")


def _pickup_hint(cfg: config.Config) -> str:
    """Where to collect, when Luckin's own server is set up; nothing otherwise."""
    if not cfg.luckin_token:
        return ""
    try:
        stores = luckin.nearest_stores(cfg, 1)
    except Exception as error:  # an extra, never a reason to fail an order
        print(f"  (nearest Luckin not found: {error})", flush=True)
        return ""
    if not stores:
        return ""
    return f" The nearest Luckin to {cfg.place.name} is {stores[0].name}, {stores[0].distance_km:.1f} kilometres away."


def run(cfg: config.Config, voice=None, *, console: bool = False, dry_run: bool = False,
        testnet: bool = False, real_tip: bool = False, confirm: bool = True, show_all: bool = False) -> int:
    """Listen, and act only on lines that are about something this lamp does.

    The lamp hears everything said near it. A line is acted on, printed and put on the status page
    only when it is a request with a keyword in it: an order for something on the menu ("coffee",
    "tea"), or a payment ("send", "tip"). Everything else passes by without a trace.
    """
    global SHOW_ALL
    SHOW_ALL = show_all
    if voice is None:
        voice = ConsoleVoice() if console else LampVoice(cfg.lamp)
    mode = (", DRY RUN: nothing is paid" if dry_run else
            f", TESTNET payment in test USDC, but a REAL {cfg.tip_usdc:.2f} USDC tip each time" if testnet and real_tip
            else ", TESTNET: paid in test USDC, no real money" if testnet else ", REAL USDC")
    print(f"Listening{' (keyboard)' if console else ''} for orders for {cfg.place.name}. "
          f"Try: \"order me a coffee\". Limit {cfg.max_usd_per_order:.2f} USD an order"
          f"{'' if confirm else ', NO spoken yes needed'}{mode}. Ctrl-C ends.", flush=True)
    while True:
        text = _next(voice, None)
        if text == "\x04":
            return 0
        if SHOW_ALL:
            print(f"HEARD: {text}", flush=True)
        direct = len(text.split()) <= LONGEST_ORDER or NAMED.search(text)   # not a stretch of room talk
        asked = pay.parse_send(text) if direct else None
        if asked:
            heard(text)
            pay_someone(voice, cfg, text, *asked, console=console, dry_run=dry_run, testnet=testnet, confirm=confirm)
            continue
        tipped = pay.parse_tip(text) if direct else None
        if tipped:   # "send a tip to Rahul": the fixed tip amount, to a saved person
            heard(text)
            pay_someone(voice, cfg, text, cfg.person_tip_usdc, tipped, console=console, dry_run=dry_run,
                        testnet=testnet, confirm=confirm, tip=True)
            continue
        item = parse_order(text)
        if not item or not mentions(item, order_keywords(cfg)):
            continue   # not an order, or for something this lamp has never heard of: no reply, no trace
        heard(text)
        events.start(text, "keyboard" if console else "voice")
        voice.working(True)
        try:
            quote = orders.quote(item, cfg)
        except orders.CooldownError as error:      # too soon after the last coffee: the line is the answer
            voice.working(False)
            events.finish("cancelled", str(error))
            voice.say(str(error))
            continue
        except FAILURES as error:
            voice.working(False)
            events.finish("failed", str(error))
            voice.say(f"I can't order that: {error}.")
            continue
        voice.working(False)
        events.step("quoted", quote.spoken(), item=quote.name, face_value=f"{quote.package_value} {quote.currency}",
                    price_usd=quote.price_usd)

        real = " in real USDC" if testnet and real_tip and cfg.tip_usdc > 0 else ""
        if confirm:
            warning = "" if dry_run or testnet else orders.failure_warning(quote.slug)
            voice.say(f"I found {quote.spoken()}{tip_words(cfg)}{real}.{warning} Say yes to buy it, or no to cancel.")
            answer = _confirmed(voice)
            if answer is None:
                events.finish("cancelled", "No yes was heard in time. Nothing was spent.")
                voice.say("I didn't hear a yes, so I cancelled it.")
                continue
            if not answer:
                events.finish("cancelled", "The buyer said no. Nothing was spent.")
                voice.say("Okay, cancelled. Nothing was spent.")
                continue
            events.step("confirmed", "a spoken yes")
        else:
            events.step("confirmed", f"pre-approved: under the {cfg.max_usd_per_order:.2f} dollar limit")
            voice.say(f"Ordering {quote.spoken()}{tip_words(cfg)}{real}.")

        voice.working(True)
        try:
            receipt = orders.buy(quote, cfg, dry_run=dry_run, testnet=testnet, real_tip=real_tip,
                                 on_progress=lambda m: print(f"  … {m}", flush=True))
        except FAILURES as error:
            voice.working(False)
            events.finish("failed", str(error))
            voice.say(f"The order didn't go through: {error}.")
            continue
        voice.working(False)
        show(receipt)
        if receipt.mode == "dry_run":
            voice.say("Dry run: I created the order but did not pay for it.")
        elif receipt.mode == "testnet":
            voice.celebrate()
            voice.say(f"Test run done. I paid {receipt.paid_usdc:.2f} test USDC on the test network for your "
                      f"{receipt.quote.name} order. "
                      + (f"The {round(receipt.tip_usdc * 100)} cent tip to {spoken_name(cfg.tip_name)} was real."
                         if receipt.tip_real else "No real money moved."))
        elif receipt.delivered:
            voice.celebrate()
            voice.say(f"Done. I paid {receipt.paid_usdc:.2f} USDC for your {receipt.quote.name} card. "
                      f"The code is on the laptop screen.{_pickup_hint(cfg)}")
        else:
            voice.say(f"I paid {receipt.paid_usdc:.2f} USDC. {receipt.note}.")


def pay_someone(voice, cfg: config.Config, heard: str, amount: float, who: str, *, console: bool,
                dry_run: bool, testnet: bool, confirm: bool, tip: bool = False) -> None:
    """One spoken payment: find the person, say who and how much, wait for yes, send, report.

    With tip=True it is a tip: the same payment, to the same saved people, described as a tip.
    """
    events.start(heard, "keyboard" if console else "voice", kind="payment")
    unit = "test USDC" if testnet else "USDC"
    voice.working(True)
    try:
        to = pay.recipient(who)
    except FAILURES as error:
        voice.working(False)
        events.finish("failed", str(error))
        voice.say(f"{error}.")
        return
    voice.working(False)
    events.step("resolved", f"{to.label}" + (f" · {to.ens}" if to.ens and to.ens != to.label else "") + f" · {to.address}",
                item=f"{amount:.2f} {unit} {'tip ' if tip else ''}to {to.label}", price_usd=amount,
                recipient=to.label, recipient_ens=to.ens, pay_to=to.address)
    said = f"{'a ' if tip else ''}{amount:.2f} {unit} {'tip ' if tip else ''}to {to.spoken()}"
    # A payment to a person always waits for a yes, whatever --no-confirm says about purchases.
    voice.say(f"Send {said}? Say yes to send it, or no to cancel.")
    answer = _confirmed(voice)
    if not answer:
        events.finish("cancelled", "No yes was heard. Nothing was sent." if answer is None
                      else "The sender said no. Nothing was sent.")
        voice.say("I didn't hear a yes, so I cancelled it." if answer is None else "Okay, cancelled. Nothing was sent.")
        return
    events.step("confirmed", "a spoken yes" if not console else "a typed yes")
    voice.working(True)
    try:
        sent = pay.send(to, amount, cfg, testnet=testnet, dry_run=dry_run,
                        on_progress=lambda m: print(f"  … {m}", flush=True))
    except FAILURES as error:
        voice.working(False)
        events.finish("failed", str(error))
        voice.say(f"The payment didn't go through: {error}.")
        return
    voice.working(False)
    show_sent(sent)
    if sent.mode == "dry_run":
        voice.say("Dry run: nothing was sent.")
    else:
        voice.celebrate()
        voice.say(f"Done. I {'tipped' if tip else 'sent'} {to.label} {sent.amount:.2f} {unit}." if tip
                  else f"Done. I sent {sent.amount:.2f} {unit} to {to.label}."
                  + (" That was test money." if sent.mode == "testnet" else ""))


def show_sent(sent: "pay.Sent") -> None:
    unit = "test USDC (Base Sepolia)" if sent.mode == "testnet" else "USDC"
    print("-" * 60)
    print(f"sent       {sent.amount:.2f} {unit}" if sent.mode != "dry_run" else f"would send {sent.amount:.2f} {unit}")
    named = sent.recipient.ens and sent.recipient.ens != sent.recipient.label
    print(f"to         {sent.recipient.label}" + (f"  ({sent.recipient.ens})" if named else ""))
    print(f"wallet     {sent.recipient.address}")
    if sent.transaction_url or sent.transaction:
        print(f"payment    {sent.transaction_url or sent.transaction}")
    if sent.note:
        print(f"note       {sent.note}")
    print("-" * 60, flush=True)


def show(receipt: orders.Receipt) -> None:
    """The receipt, on the laptop screen only: a code is as good as cash."""
    print("-" * 60)
    print(f"order      {receipt.invoice_id}")
    print(f"item       {receipt.quote.name} {receipt.quote.package_value} {receipt.quote.currency}")
    unit = "test USDC (Base Sepolia)" if receipt.mode == "testnet" else "USDC"
    print(f"paid       {receipt.paid_usdc:.2f} {unit}" + (f"  (tx {receipt.transaction})" if receipt.transaction else ""))
    if receipt.tip_usdc:
        tip_unit = "USDC (REAL, on Base)" if receipt.tip_real else unit
        print(f"tip        {receipt.tip_usdc:.2f} {tip_unit}" + (f"  (tx {receipt.tip_transaction})" if receipt.tip_transaction else ""))
    delivered = "test run, no real code" if receipt.mode == "testnet" else "yes" if receipt.delivered else "no"
    print(f"delivered  {delivered}")
    if receipt.note:
        print(f"note       {receipt.note}")
    for line in receipt.redemption:
        print(f"  {line}")
    if receipt.mode == "real" and receipt.delivered and receipt.quote.instructions:
        print(f"how to use {receipt.quote.instructions}")
    print("-" * 60, flush=True)
