"""python -m buyer <command>: doctor, search, quote, buy, tip, status, orders, lamp, dashboard."""
from __future__ import annotations

import argparse
import sys
import time

from . import bitrefill, config, contacts, dashboard, events, luckin, orders, pay, tip, voice, wallet, x402api

FAILURES = (orders.OrderError, bitrefill.BitrefillError, wallet.WalletError, x402api.ApiError,
            voice.LampUnreachable, pay.PayError, contacts.ContactError)


def cmd_doctor(cfg: config.Config, args) -> int:
    ok = True

    def line(good: bool | None, text: str) -> None:
        nonlocal ok
        mark = {True: "ok  ", False: "FAIL", None: "--  "}[good]
        if good is False:
            ok = False
        print(f"[{mark}] {text}")

    line(True, f"limits: {cfg.max_usd_per_order:.2f} USD an order, {cfg.max_usd_per_day:.2f} USD a day; "
               f"country {cfg.country}")
    line(True, f"ordering for {cfg.place.name}: {cfg.place.address} ({cfg.place.lat:.5f}, {cfg.place.lon:.5f})")
    if cfg.tip_usdc > 0:
        try:
            if not cfg.tip_name.endswith(".eth"):
                raise tip.TipError("no ENS name is set for it")
            now = tip.resolve_ens(cfg.tip_name)
            same = now.lower() == cfg.tip_address.lower()
            line(same, f"tip: {cfg.tip_usdc:.2f} USDC to {cfg.tip_name} ({cfg.tip_address}) after every payment"
                 + ("" if same else f"; WARNING: the name now points to {now}, not the pinned address"))
        except Exception as error:
            line(None, f"tip: {cfg.tip_usdc:.2f} USDC to {cfg.tip_address} after every payment "
                       f"({cfg.tip_name} could not be re-checked: {str(error)[:80]})")
    else:
        line(None, "tip: off (set TIP_ADDRESS and TIP_NAME in .env to tip after every purchase)")
    if cfg.wallet_backend == "local":
        line(None, "wallet key: held on this computer, in .env")
    elif cfg.wallet_key:
        line(True, f"wallet key: held by Coinbase (server wallet '{cfg.wallet_key.name}'); none on this computer")
    else:
        line(None, "wallet backend: Coinbase (WALLET_BACKEND=cdp), not set up yet")
    if cfg.wallet_key:
        try:
            owner = wallet.address(cfg.wallet_key)
            balance = wallet.usdc_balance(owner)
            line(balance >= 2.5, f"wallet {owner} holds {balance:.2f} USDC on Base"
                 + ("" if balance >= 2.5 else " (send it at least 3 USDC on Base to buy anything)"))
        except Exception as error:
            line(False, f"wallet: {error}")
        try:
            x402api.token(cfg.wallet_key)
            line(True, "the wallet can sign in to Bitrefill's ordering API")
        except Exception as error:
            line(False, f"wallet sign-in: {error}")
    else:
        line(False, "no wallet: missing " + ", ".join(cfg.missing_for_purchase()))
    try:
        found = bitrefill.search("luckin", cfg.country)
        line(bool(found), f"Bitrefill answers; '{found[0].name if found else 'luckin'}' "
                          f"{'in stock' if found and found[0].in_stock else 'not found or out of stock'}")
    except Exception as error:
        line(False, f"Bitrefill: {error}")
    if cfg.luckin_token:
        try:
            stores = luckin.nearest_stores(cfg, 1)
            line(bool(stores), f"nearest Luckin: {stores[0].name}, {stores[0].distance_km:.2f} km" if stores
                 else "Luckin answered with no stores nearby")
        except Exception as error:
            line(False, f"Luckin: {error}")
    else:
        line(None, "LUCKIN_MCP_TOKEN is not set: the nearest Luckin store won't be shown (optional)")
    if cfg.lamp:
        try:
            import lamp
            with lamp.connect(cfg.lamp, timeout=4):
                names = {t["topic"] for t in lamp.topics()}
                line("voice/heard" in names, f"lamp {cfg.lamp} answers"
                     + ("" if "voice/heard" in names else ", but has no voice/heard topic"))
        except Exception as error:
            line(False, f"lamp {cfg.lamp}: {error}")
    else:
        line(None, "LAMP is not set: use --console, or run `lm sim` and export LAMP as it says")
    print(f"spent today: {orders.spent_today():.2f} USD")
    return 0 if ok else 1


def cmd_search(cfg, args) -> int:
    for product in bitrefill.search(args.query, cfg.country):
        print(f"{'in stock ' if product.in_stock else 'no stock '} {product.slug:32} {product.name}")
    return 0


def cmd_quote(cfg, args) -> int:
    print(orders.quote(args.item, cfg, to_buy=False).spoken())   # a price is not an order: no cooldown
    wait = orders.coffee_wait(orders.resolve(args.item, cfg), cfg)
    if wait:
        print(f"(coffee cooldown: {orders.spoken_time(wait)} left before it can be ordered)")
    return 0


def cmd_buy(cfg, args) -> int:
    events.start(f"buy {args.item}", "terminal")
    try:
        q = orders.quote(args.item, cfg)
        events.step("quoted", q.spoken(), item=q.name, face_value=f"{q.package_value} {q.currency}",
                    price_usd=q.price_usd)
        real_tip = args.testnet and args.real_tip and cfg.tip_usdc > 0
        print("Quote:", q.spoken() + voice.tip_words(cfg) + (" in REAL USDC" if real_tip else ""))
        if not args.dry_run and not args.testnet and orders.failure_warning(q.slug):
            print("WARNING:" + orders.failure_warning(q.slug))
        if not args.yes and not args.dry_run and (not args.testnet or real_tip):
            try:
                answer = input("Pay for this from the agent wallet? [y/N] ").strip().lower()
            except EOFError:  # no keyboard attached, e.g. run through a prompt's "!" prefix
                answer = ""
                print("\nNo keyboard to answer with. Run it in a terminal, or add --yes to pay without asking.")
            if answer not in ("y", "yes"):
                events.finish("cancelled", "No yes was given. Nothing was spent.")
                print("Cancelled. Nothing was spent.")
                return 0
        events.step("confirmed", "dry run" if args.dry_run else "testnet rehearsal" if args.testnet else "typed yes")
        receipt = orders.buy(q, cfg, dry_run=args.dry_run, testnet=args.testnet, real_tip=args.real_tip,
                             on_progress=lambda m: print(f"  … {m}", flush=True))
    except FAILURES as error:
        events.finish("failed", str(error))
        raise
    voice.show(receipt)
    return 0


def cmd_status(cfg, args) -> int:
    state = orders.check(args.invoice_id, cfg)
    print(f"payment {state.payment_status}, delivery {state.delivery_status}")
    for text in state.codes:
        print(f"  {text}")
    if state.failed:
        print(f"  the shop failed to deliver: {state.problem or state.raw.get('error_code', 'no reason given')}")
        print(f"  no code was issued. Do not pay again. Bitrefill refunds this by hand:")
        print(f"  contact their support (help.bitrefill.com) with order {args.invoice_id}")
    elif not state.delivered:
        print("  not delivered yet; run this again in a minute")
    return 0


def cmd_orders(cfg, args) -> int:
    """Every order on record, newest first, with its invoice and where it stands."""
    orders.backfill()
    records = events.all_orders()
    for order in records:
        if args.refresh and order.get("paid_real") and order.get("status") != "done":
            try:
                order = orders.refresh(order["uid"], cfg) or order
            except FAILURES as error:
                print(f"  (could not ask the shop about {order.get('invoice_id')}: {error})")
        when = time.strftime("%d %b" if order.get("time_known") is False else "%d %b %H:%M",
                             time.localtime(order.get("started") or 0))
        paid = (f"{order['paid_usdc']:.2f} {'USDC' if order.get('paid_real') else 'test USDC'}"
                if order.get("paid_usdc") is not None else "not paid")
        tip = (f", tip {order['tip_usdc']:.2f} {'USDC' if order.get('tip_real') else 'test USDC'}"
               if order.get("tip_usdc") else "")
        print(f"{when}  {order.get('status', '?'):9}  {order.get('item') or order.get('heard')}  {paid}{tip}")
        if order.get("invoice_id"):
            print(f"        invoice   {order['invoice_id']}")
        if order.get("transaction_url"):
            print(f"        payment   {order['transaction_url']}")
        if order.get("tip_url"):
            print(f"        tip       {order['tip_url']}")
        if order.get("paid_real"):
            print(f"        delivery  {order.get('delivery_status', 'unknown')}"
                  + (f": {order['problem']}" if order.get("problem") else ""))
    real = sum((o.get("paid_usdc") or 0) for o in records if o.get("paid_real")) \
        + sum((o.get("tip_usdc") or 0) for o in records if o.get("tip_real"))
    print(f"{len(records)} orders on record; real USDC spent in all: {real:.2f}; spent today: {orders.spent_today():.2f}")
    return 0


def cmd_lamp(cfg, args) -> int:
    orders.backfill()
    listener = voice.ConsoleVoice() if args.console else voice.LampVoice(cfg.lamp)  # fails here, before the page
    if not args.no_dashboard:
        try:
            print("Status page:", dashboard.serve(cfg, args.port, background=True), flush=True)
        except OSError as error:
            print(f"(status page not started: {error}; is one already running?)", flush=True)
    return voice.run(cfg, listener, console=args.console, dry_run=args.dry_run, testnet=args.testnet,
                     real_tip=args.real_tip, confirm=not args.no_confirm, show_all=args.show_all_heard)


def cmd_send(cfg, args) -> int:
    """Send USDC to a person saved under People."""
    if args.tip:
        args.amount = cfg.person_tip_usdc      # "a tip": the fixed tip amount
    if args.amount is None:
        raise pay.PayError("say how much to send, or use --tip for a tip")
    events.start(f"send {'a tip' if args.tip else format(args.amount, 'g')} to {args.who}", "terminal", kind="payment")
    unit = "test USDC on Base Sepolia" if args.testnet else "REAL USDC on Base"
    try:
        to = pay.recipient(args.who)
        events.step("resolved", f"{to.label} · {to.address}", item=f"{args.amount:.2f} USDC to {to.label}",
                    price_usd=args.amount, recipient=to.label,
                    recipient_ens=to.ens, pay_to=to.address)
        print(f"Send {args.amount:.2f} {unit}\n  to {to.label}" + (f" ({to.ens})" if to.ens and to.ens != to.label else "")
              + f"\n  wallet {to.address}")
        if not args.dry_run:   # a payment to a person always asks: there is no flag to skip it
            try:
                answer = input("Send it from the agent wallet? [y/N] ").strip().lower()
            except EOFError:
                answer = ""
                print("\nNo keyboard to answer with, so nothing was sent. Run it in a terminal.")
            if answer not in ("y", "yes"):
                events.finish("cancelled", "No yes was given. Nothing was sent.")
                print("Cancelled. Nothing was sent.")
                return 0
        events.step("confirmed", "dry run" if args.dry_run else "typed yes")
        sent = pay.send(to, args.amount, cfg, testnet=args.testnet, dry_run=args.dry_run,
                        on_progress=lambda m: print(f"  … {m}", flush=True))
    except FAILURES as error:
        events.finish("failed", str(error))
        raise
    voice.show_sent(sent)
    return 0


def cmd_people(cfg, args) -> int:
    """The people the agent may pay by name."""
    if args.action == "add":
        if not args.name or not args.ens:
            raise contacts.ContactError("usage: people add <name> <ens name or wallet address>")
        person = contacts.add(args.name, args.ens)
        print(f"saved {person['name']}: {person.get('ens') or 'wallet'} -> {person['address']}")
    elif args.action == "remove":
        print("removed" if contacts.remove(args.name or "") else "nobody by that name")
    for person in contacts.all_contacts():
        print(f"{person['name']:20} {person.get('ens') or '':28} {person['address']}")
    if not contacts.all_contacts():
        print("Nobody saved yet. Add someone: python -m buyer people add Rahul rahul.eth")
    return 0


def cmd_move_funds(cfg, args) -> int:
    """Move the USDC in the old .env wallet to the Coinbase wallet. Both are yours; it always asks first."""
    env = config._read_env_file(config.ROOT / ".env")
    old_key = env.get("AGENT_WALLET_PRIVATE_KEY") or env.get("TEST_PAYER_PRIVATE_KEY")
    if not old_key:
        raise wallet.WalletError("there is no old wallet key in .env to move funds from")
    if cfg.wallet_backend != "cdp" or not cfg.wallet_key:
        raise wallet.WalletError("the Coinbase wallet is not set up (WALLET_BACKEND=cdp and the three CDP values)")
    network = wallet.BASE_SEPOLIA if args.testnet else wallet.BASE
    unit = "test USDC on Base Sepolia" if args.testnet else "REAL USDC on Base"
    source = wallet.address(old_key)
    target = cfg.wallet_key.account().address   # asked from Coinbase now, not a remembered copy
    if source.lower() == target.lower():
        raise wallet.WalletError("the old and the new wallet are the same address")
    data = "0x70a08231" + source[2:].lower().rjust(64, "0")
    held = int(wallet.rpc(network, "eth_call", [{"to": network.usdc, "data": data}, "latest"]), 16)
    amount = held if args.amount is None else round(args.amount * 1_000_000)
    gas = wallet.gas_balance(source, network)
    print(f"From  {source}  (old wallet, key in .env): holds {held / 1e6:.6f} USDC, {gas:.6f} ETH for gas")
    print(f"To    {target}  (Coinbase wallet '{cfg.wallet_key.name}'): holds "
          f"{wallet.usdc_balance(target, network):.6f} USDC")
    print(f"Move  {amount / 1e6:.6f} {unit}")
    if amount <= 0 or amount > held:
        raise wallet.WalletError("nothing to move" if held == 0 else "that is more than the old wallet holds")
    if gas < tip.GAS_NEEDED:
        raise wallet.WalletError(f"the old wallet has no ETH on {network.label} to pay for the transfer")
    if args.dry_run:
        print("Dry run: nothing was sent.")
        return 0
    try:
        answer = input("Move it now? [y/N] ").strip().lower()
    except EOFError:
        answer = ""
        print("\nNo keyboard to answer with, so nothing was sent. Run it in a terminal.")
    if answer not in ("y", "yes"):
        print("Cancelled. Nothing was sent.")
        return 0
    sent = wallet.send_usdc(old_key, target, amount, network)
    print(f"sent  {network.explorer}/tx/{sent}")
    print(f"now   old wallet {wallet.usdc_balance(source, network):.6f} USDC, "
          f"Coinbase wallet {wallet.usdc_balance(target, network):.6f} USDC")
    return 0


def cmd_cooldown(cfg, args) -> int:
    """Show the coffee cooldown, or clear it."""
    if args.reset:
        orders._cooldown_file().unlink(missing_ok=True)
        print("Cooldown cleared: coffee can be ordered now.")
        return 0
    if cfg.coffee_cooldown_minutes <= 0:
        print("The coffee cooldown is off (COFFEE_COOLDOWN_MINUTES=0).")
        return 0
    last = orders.last_coffee()
    wait = orders.coffee_wait("luckin-coffee-china", cfg)
    print(f"Cooldown: {orders.spoken_time(cfg.coffee_cooldown_minutes * 60)} after each coffee.")
    if last is None:
        print("No coffee has been ordered yet.")
    else:
        print(f"Last coffee: {orders.spoken_time(time.time() - last)} ago. "
              + (f"Next one in {orders.spoken_time(wait)}." if wait else "Coffee can be ordered now."))
    return 0


def cmd_tip(cfg, args) -> int:
    network = wallet.BASE_SEPOLIA if args.testnet else wallet.BASE
    unit = "REAL USDC on Base" if network.real_money else "test USDC on Base Sepolia"
    print(f"Tip: {cfg.tip_usdc:.2f} {unit} to {cfg.tip_name} ({cfg.tip_address})")
    if not args.yes:
        try:
            answer = input("Send it from the agent wallet? [y/N] ").strip().lower()
        except EOFError:
            answer = ""
            print("\nNo keyboard to answer with. Run it in a terminal, or add --yes to send without asking.")
        if answer not in ("y", "yes"):
            print("Cancelled. Nothing was sent.")
            return 0
    events.start(f"tip {cfg.tip_name}", "terminal")   # its own entry on the status page, not the last order's
    try:
        sent = orders.tip_only(cfg, network, on_progress=lambda m: print(f"  … {m}", flush=True))
    except FAILURES as error:
        events.finish("failed", str(error))
        raise
    if sent.get("tip_problem"):
        events.finish("failed", sent["tip_problem"])
        print("error:", sent["tip_problem"], file=sys.stderr)
        return 1
    events.finish("done", f"A tip by itself: {sent['tip_usdc']:.2f} {unit}. No order was placed.",
                  mode="real" if network.real_money else "testnet", real_tip=network.real_money)
    explorer = f"{network.explorer}/tx/{sent['tip_transaction']}"
    print(f"sent {sent['tip_usdc']:.2f} {unit}\n  {explorer}")
    return 0


def cmd_dashboard(cfg, args) -> int:
    orders.backfill()
    dashboard.serve(cfg, args.port)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m buyer", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="check the wallet, the shop, the place and the lamp").set_defaults(run=cmd_doctor)
    p = sub.add_parser("search", help="search Bitrefill's catalogue")
    p.add_argument("query")
    p.set_defaults(run=cmd_search)
    p = sub.add_parser("quote", help="price an item; nothing is bought")
    p.add_argument("item")
    p.set_defaults(run=cmd_quote)
    p = sub.add_parser("buy", help="buy an item with the agent wallet")
    p.add_argument("item")
    p.add_argument("--yes", action="store_true", help="don't ask before paying")
    p.add_argument("--dry-run", action="store_true", help="create the order, don't pay")
    p.add_argument("--testnet", action="store_true",
                   help="rehearse: real order left unpaid, payment made in test USDC on Base Sepolia")
    p.add_argument("--real-tip", action="store_true",
                   help="with --testnet: send the tip in REAL USDC on Base all the same")
    p.set_defaults(run=cmd_buy)
    p = sub.add_parser("send", help="send USDC to a person saved under People; always asks first")
    p.add_argument("who", help="the name of a saved person")
    p.add_argument("amount", type=float, nargs="?", help="how many USDC (leave out with --tip)")
    p.add_argument("--tip", action="store_true", help="send them a tip: the fixed tip amount (0.10 USDC by default)")
    p.add_argument("--testnet", action="store_true", help="test USDC on Base Sepolia, not real money")
    p.add_argument("--dry-run", action="store_true", help="look the person up and stop: nothing is sent")
    p.set_defaults(run=cmd_send)
    p = sub.add_parser("people", help="the people the agent may pay by name: list, add, remove")
    p.add_argument("action", nargs="?", choices=("list", "add", "remove"), default="list")
    p.add_argument("name", nargs="?")
    p.add_argument("ens", nargs="?")
    p.set_defaults(run=cmd_people)
    p = sub.add_parser("move-funds", help="move the old .env wallet's USDC to the Coinbase wallet; asks first")
    p.add_argument("--amount", type=float, help="how many USDC to move (default: all of it)")
    p.add_argument("--testnet", action="store_true", help="move test USDC on Base Sepolia")
    p.add_argument("--dry-run", action="store_true", help="show what would move, send nothing")
    p.set_defaults(run=cmd_move_funds)
    p = sub.add_parser("cooldown", help="show the coffee cooldown, or clear it with --reset")
    p.add_argument("--reset", action="store_true", help="forget the last coffee, so one can be ordered now")
    p.set_defaults(run=cmd_cooldown)
    p = sub.add_parser("tip", help="send one tip by itself, to try it without an order")
    where = p.add_mutually_exclusive_group(required=True)
    where.add_argument("--mainnet", action="store_true", help="real USDC on Base")
    where.add_argument("--testnet", action="store_true", help="test USDC on Base Sepolia")
    p.add_argument("--yes", action="store_true", help="don't ask before sending")
    p.set_defaults(run=cmd_tip)
    p = sub.add_parser("status", help="look an order up again")
    p.add_argument("invoice_id")
    p.set_defaults(run=cmd_status)
    p = sub.add_parser("orders", help="every order on record, with its invoice and status")
    p.add_argument("--refresh", action="store_true", help="ask the shop again about paid orders not yet delivered")
    p.set_defaults(run=cmd_orders)
    p = sub.add_parser("lamp", help="listen for spoken orders, and serve the status page")
    p.add_argument("--console", action="store_true", help="keyboard and screen, no lamp")
    p.add_argument("--dry-run", action="store_true", help="create orders, never pay")
    p.add_argument("--testnet", action="store_true",
                   help="rehearse: real orders left unpaid, payments made in test USDC on Base Sepolia")
    p.add_argument("--real-tip", action="store_true",
                   help="with --testnet: send each tip in REAL USDC on Base all the same")
    p.add_argument("--no-confirm", action="store_true",
                   help="buy without a spoken yes; the spending limits still hold")
    p.add_argument("--no-dashboard", action="store_true", help="don't serve the status page")
    p.add_argument("--show-all-heard", action="store_true",
                   help="print every line the lamp hears, not only the ones it acts on (for troubleshooting)")
    p.add_argument("--port", type=int, default=dashboard.PORT, help="the status page's port")
    p.set_defaults(run=cmd_lamp)
    p = sub.add_parser("dashboard", help="serve only the status page")
    p.add_argument("--port", type=int, default=dashboard.PORT)
    p.set_defaults(run=cmd_dashboard)
    args = parser.parse_args(argv)
    cfg = config.load()
    try:
        return args.run(cfg, args)
    except FAILURES as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
