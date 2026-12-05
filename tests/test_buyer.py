"""Offline tests: no network, no lamp, no money. Run: python -m unittest discover -s tests"""
import base64
import json
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from eth_account import Account
from eth_account.messages import encode_defunct

from buyer import bitrefill, config, orders, voice, wallet, x402api

FIXTURES = Path(__file__).parent / "fixtures"
KEY = "0x" + "11" * 32  # a throwaway key that exists only in this test
OPTION = {"scheme": "exact", "network": "eip155:8453", "amount": "2250000", "asset": wallet.USDC_BASE,
          "payTo": "0x480CD46E6faDe651a0437DeaddA53D5c8e7D846A", "maxTimeoutSeconds": 1800,
          "extra": {"name": "USD Coin", "version": "2"}}
REQUIREMENTS = {"x402Version": 2, "resource": {"url": "https://api.bitrefill.com/x402/invoice/pay"},
                "accepts": [{**OPTION, "network": "eip155:42161"}, OPTION]}


def cfg(**changes):
    values = dict(wallet_key=KEY, country="CN", max_usd_per_order=5.0, max_usd_per_day=10.0, lamp=None,
                  tip_usdc=0.0,  # no tip unless a test asks for one: tips reach the network
                  coffee_cooldown_minutes=0.0)  # and no coffee cooldown, so tests that buy twice stay independent
    values.update(changes)
    return config.Config(**values)


class Parsing(unittest.TestCase):
    def test_details(self):
        info = bitrefill.parse_details((FIXTURES / "details_luckin.toon").read_text())
        self.assertEqual(info.slug, "luckin-coffee-china")
        self.assertTrue(info.in_stock)
        self.assertEqual([p.value for p in info.packages], ["15", "16", "18", "19", "20"])
        self.assertEqual(info.packages[0].currency, "CNY")
        self.assertAlmostEqual(info.packages[0].price_usd, 2.26, places=1)
        self.assertIn("usdc_base", info.payment_methods)
        self.assertIn("Luckin Coffee app", info.instructions)

    def test_search(self):
        found = bitrefill.parse_search((FIXTURES / "search_food_cn.toon").read_text())
        self.assertEqual([p.slug for p in found], ["dingdong-maicai-china", "heytea-china"])
        self.assertTrue(all(p.in_stock for p in found))


class Hearing(unittest.TestCase):
    def test_orders(self):
        self.assertEqual(voice.parse_order("Hey Lamp, order me a coffee please"), "coffee")
        self.assertEqual(voice.parse_order("buy me some milk tea"), "milk tea")
        self.assertEqual(voice.parse_order("can you get me a Diet Coke"), "Diet Coke")

    def test_not_orders(self):
        for text in ("what time is it", "tell me a joke", "yes", "turn the light warm", "did you get that"):
            self.assertIsNone(voice.parse_order(text), text)

    def test_the_lamp_does_not_answer_itself(self):
        said = "I found Luckin Coffee China, a 15 CNY card, for 2.25 US dollars in USDC. Say yes to buy it, or no to cancel."
        self.assertTrue(voice.is_echo("say yes to buy it or no to cancel", said))
        self.assertTrue(voice.is_echo("I found Luckin Coffee China a 15 CNY card", said))
        for answer in ("yes", "yes buy it", "no cancel it", "yeah go ahead and do it", "yes go ahead and buy it"):
            self.assertFalse(voice.is_echo(answer, said), answer)

    def test_room_talk_is_not_an_order(self):
        overheard = ("Yeah. I think we were one of first one that offer base payment on our website. This is back "
                     "in '20 '25. Oh, nice. And then we're on a city show it walk through our website in order I I")
        self.assertIsNone(voice.parse_order(overheard))
        self.assertIsNone(voice.parse_order("so then I told him to just go and buy a coffee machine for the whole office"))
        self.assertEqual(voice.parse_order("okay so hey lamp can you please go ahead and order me a coffee"), "coffee")

    def test_yes_and_no(self):
        self.assertTrue(voice.YES.search("yes please"))
        self.assertTrue(voice.NO.search("no, cancel that"))
        self.assertFalse(voice.YES.search("what was that"))


class Resolving(unittest.TestCase):
    def test_alias(self):
        self.assertEqual(orders.resolve("an iced coffee", cfg()), "luckin-coffee-china")
        self.assertEqual(orders.resolve("milk tea", cfg()), "cha-panda-card-china")
        self.assertEqual(orders.resolve("heytea", cfg()), "heytea-china")

    def test_unrelated_search_result_is_refused(self):
        cakes = [bitrefill.Product("85_-cake-s-china", "85℃ Cakes China", True)]
        with patch.object(bitrefill, "search", return_value=cakes):
            with self.assertRaises(orders.OrderError):
                orders.resolve("diet coke", cfg())


class Signing(unittest.TestCase):
    def test_only_usdc_on_base(self):
        self.assertEqual(wallet.choose_option(REQUIREMENTS)["network"], "eip155:8453")
        for bad in ({**OPTION, "network": "eip155:1"}, {**OPTION, "asset": "0x" + "00" * 20},
                    {**OPTION, "scheme": "upto"}):
            with self.assertRaises(wallet.WalletError):
                wallet.choose_option({"accepts": [bad]})

    def test_payment_is_for_the_exact_amount_and_payee(self):
        payload = wallet.sign_payment(KEY, REQUIREMENTS, OPTION)
        auth = payload["payload"]["authorization"]
        self.assertEqual(auth["value"], "2250000")
        self.assertEqual(auth["to"], OPTION["payTo"])
        self.assertEqual(auth["from"], Account.from_key(KEY).address)
        self.assertEqual(len(payload["payload"]["signature"]), 132)
        self.assertEqual(payload["accepted"], OPTION)

    def test_sign_in_message(self):
        info = {"domain": "api.bitrefill.com", "uri": "https://api.bitrefill.com/x402/connect", "version": "1",
                "nonce": "abc123", "issuedAt": "2026-12-05T00:00:00.000Z",
                "expirationTime": "2026-12-05T00:05:00.000Z", "statement": "Sign in to Bitrefill",
                "resources": ["https://api.bitrefill.com/x402/connect"]}
        address = Account.from_key(KEY).address
        message = x402api.siwe_message(info, address)
        self.assertEqual(message, (
            f"api.bitrefill.com wants you to sign in with your Ethereum account:\n{address}\n\n"
            "Sign in to Bitrefill\n\nURI: https://api.bitrefill.com/x402/connect\nVersion: 1\nChain ID: 8453\n"
            "Nonce: abc123\nIssued At: 2026-12-05T00:00:00.000Z\nExpiration Time: 2026-12-05T00:05:00.000Z\n"
            "Resources:\n- https://api.bitrefill.com/x402/connect"))
        header = json.loads(base64.b64decode(x402api._sign_in_header(KEY, {"extensions": {"sign-in-with-x": {"info": info}}})))
        self.assertEqual((header["chainId"], header["type"], header["address"]), ("eip155:8453", "eip191", address))
        recovered = Account.recover_message(encode_defunct(text=message), signature=header["signature"])
        self.assertEqual(recovered, address)


class Paying(unittest.TestCase):
    INVOICE = x402api.Invoice("inv-1", 2_250_000, 30)

    def test_refuses_an_amount_that_is_not_the_order_price(self):
        asked = {"accepts": [{**OPTION, "amount": "1000000000"}]}
        with patch.object(x402api, "payment_request", return_value=asked), \
                patch.object(x402api, "_request") as sent:
            with self.assertRaisesRegex(x402api.ApiError, "nothing was paid"):
                x402api.pay(KEY, self.INVOICE)
            sent.assert_not_called()

    def test_refuses_when_the_wallet_is_short(self):
        with patch.object(x402api, "payment_request", return_value=REQUIREMENTS), \
                patch.object(wallet, "usdc_balance", return_value=1.0), patch.object(x402api, "_request") as sent:
            with self.assertRaisesRegex(x402api.ApiError, "holds 1.00"):
                x402api.pay(KEY, self.INVOICE)
            sent.assert_not_called()

    def test_pays_once_with_a_signature(self):
        with patch.object(x402api, "payment_request", return_value=REQUIREMENTS), \
                patch.object(wallet, "usdc_balance", return_value=5.0), \
                patch.object(x402api, "_request", return_value=(200, {}, '{"accepted": true}')) as sent:
            payment = x402api.pay(KEY, self.INVOICE)
        self.assertEqual(payment.amount_usdc, 2.25)
        sent.assert_called_once()
        method, path, body, headers = sent.call_args.args
        self.assertEqual((method, path, body), ("POST", "/x402/invoice/pay", {"invoice_id": "inv-1"}))
        signed = json.loads(base64.b64decode(headers["PAYMENT-SIGNATURE"]))
        self.assertEqual(signed["payload"]["authorization"]["value"], "2250000")


class Limits(unittest.TestCase):
    QUOTE = orders.Quote("luckin-coffee-china", "Luckin Coffee China", "15", "CNY", 2.26)

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for name in ("CACHE", "DATA"):   # never the real folders
            patcher = patch.object(config, name, Path(self.dir.name))
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_over_the_order_limit(self):
        with self.assertRaisesRegex(orders.OrderError, "per-order limit"):
            orders.buy(self.QUOTE, cfg(max_usd_per_order=2.0))

    def test_over_the_day_limit(self):
        orders._record({"event": "paid", "day": __import__("datetime").date.today().isoformat(), "paid_usdc": 9.0})
        with self.assertRaisesRegex(orders.OrderError, "today's limit"):
            orders.buy(self.QUOTE, cfg())

    def test_empty_wallet_stops_before_an_order_is_made(self):
        with patch.object(wallet, "usdc_balance", return_value=0.0), \
                patch.object(x402api, "create_invoice") as created:
            with self.assertRaisesRegex(orders.OrderError, "holds 0.00"):
                orders.buy(self.QUOTE, cfg())
            created.assert_not_called()

    def test_an_order_dearer_than_its_quote_is_not_paid(self):
        with patch.object(wallet, "usdc_balance", return_value=9.0), \
                patch.object(x402api, "create_invoice", return_value=x402api.Invoice("inv-2", 4_000_000, 30)), \
                patch.object(x402api, "pay") as paid:
            with self.assertRaisesRegex(orders.OrderError, "nothing was paid"):
                orders.buy(self.QUOTE, cfg())
            paid.assert_not_called()

    def test_a_paid_order_is_delivered_and_counted(self):
        done = x402api.Status("complete", "all_delivered", ["code: TEST-CODE"])
        with patch.object(wallet, "usdc_balance", return_value=9.0), \
                patch.object(x402api, "create_invoice", return_value=x402api.Invoice("inv-3", 2_250_000, 30)), \
                patch.object(x402api, "pay", return_value=wallet.Payment(2.25, OPTION["payTo"], "0xabc", {})), \
                patch.object(x402api, "status", return_value=done):
            receipt = orders.buy(self.QUOTE, cfg())
        self.assertTrue(receipt.delivered)
        self.assertEqual(receipt.redemption, ["code: TEST-CODE"])
        self.assertEqual(orders.spent_today(), 2.25)
        self.assertNotIn("TEST-CODE", (Path(self.dir.name) / "orders.jsonl").read_text())


class StatusPage(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for name in ("CACHE", "DATA"):   # never the real folders
            patcher = patch.object(config, name, Path(self.dir.name))
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_an_order_is_followed_step_by_step(self):
        from buyer import events
        events.start("order me a coffee")
        events.step("quoted", "Luckin, 2.26", item="Luckin Coffee China", price_usd=2.26)
        events.step("confirmed", "a spoken yes")
        order = events.load()["order"]
        self.assertEqual(list(order["steps"]), ["heard", "quoted", "confirmed"])
        self.assertEqual((order["status"], order["item"]), ("working", "Luckin Coffee China"))
        events.finish("cancelled", "nothing spent")
        events.start("order me a milk tea")
        state = events.load()
        self.assertEqual(state["order"]["heard"], "order me a milk tea")
        self.assertEqual(state["history"][0]["status"], "cancelled")

    def test_a_code_is_never_shown_whole(self):
        from buyer import events
        self.assertEqual(events.mask("code: ABCD1234WXYZ"), "code: ••••••••WXYZ")
        self.assertNotIn("secret", events.mask("link: https://example.com/secret"))

    def test_a_paid_order_reaches_the_page_without_its_code(self):
        from buyer import dashboard, events
        done = x402api.Status("complete", "all_delivered", ["code: TESTCODE9876"])
        events.start("order me a coffee")
        with patch.object(wallet, "usdc_balance", return_value=9.0), \
                patch.object(x402api, "create_invoice", return_value=x402api.Invoice("inv-9", 2_250_000, 30)), \
                patch.object(x402api, "pay", return_value=wallet.Payment(2.25, OPTION["payTo"], "0xabc", {})), \
                patch.object(x402api, "status", return_value=done):
            orders.buy(Limits.QUOTE, cfg())
            page = dashboard.snapshot(cfg())
        self.assertEqual(page["order"]["status"], "done")
        self.assertEqual(set(page["order"]["steps"]), {"heard", "created", "paid", "delivered"})
        self.assertEqual(page["limits"]["spent_today"], 2.25)
        self.assertEqual(page["place"]["name"], "pLeace Loft")
        self.assertNotIn("TESTCODE9876", json.dumps(page))
        self.assertIn("9876", json.dumps(page, ensure_ascii=False))


class Testnet(unittest.TestCase):
    SEPOLIA = {**OPTION, "network": "eip155:84532", "asset": wallet.BASE_SEPOLIA.usdc, "amount": "10000",
               "extra": {"name": "USDC", "version": "2"}}

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for name in ("CACHE", "DATA"):   # never the real folders
            patcher = patch.object(config, name, Path(self.dir.name))
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_testnet_signature_cannot_be_a_mainnet_one(self):
        payload = wallet.sign_payment(KEY, {"accepts": [self.SEPOLIA]}, self.SEPOLIA, wallet.BASE_SEPOLIA)
        self.assertEqual(payload["payload"]["authorization"]["value"], "10000")
        with self.assertRaises(wallet.WalletError):   # a mainnet offer, signed as testnet: refused
            wallet.sign_payment(KEY, REQUIREMENTS, OPTION, wallet.BASE_SEPOLIA)
        with self.assertRaises(wallet.WalletError):   # a testnet offer, signed as mainnet: refused
            wallet.sign_payment(KEY, {"accepts": [self.SEPOLIA]}, self.SEPOLIA)

    def test_the_test_merchant_cannot_ask_for_much(self):
        from buyer import testnet
        dear = base64.b64encode(json.dumps({"accepts": [{**self.SEPOLIA, "amount": "5000000"}]}).encode()).decode()
        with patch.object(testnet, "_get", return_value=(402, {"payment-required": dear}, "")) as sent:
            with self.assertRaisesRegex(wallet.WalletError, "above"):
                testnet.pay(KEY)
            sent.assert_called_once()

    def test_a_rehearsal_spends_no_real_money(self):
        from buyer import events, testnet
        paid = wallet.Payment(0.01, OPTION["payTo"], "0x" + "ab" * 32, {}, wallet.BASE_SEPOLIA)
        events.start("order me a coffee")
        with patch.object(x402api, "create_invoice", return_value=x402api.Invoice("inv-t", 2_250_000, 30)), \
                patch.object(testnet, "pay", return_value=paid), patch.object(x402api, "pay") as real, \
                patch.object(wallet, "usdc_balance") as balance:
            receipt = orders.buy(Limits.QUOTE, cfg(), testnet=True)
            real.assert_not_called()
            balance.assert_not_called()
        self.assertEqual((receipt.mode, receipt.paid_usdc), ("testnet", 0.01))
        self.assertEqual(orders.spent_today(), 0)
        order = events.load()["order"]
        self.assertEqual((order["mode"], order["status"]), ("testnet", "done"))
        self.assertTrue(order["transaction_url"].startswith("https://sepolia.basescan.org/tx/0x"))


class Tipping(unittest.TestCase):
    TO = "0x1111111111111111111111111111111111119136"

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for name in ("CACHE", "DATA"):   # never the real folders
            patcher = patch.object(config, name, Path(self.dir.name))
            patcher.start()
            self.addCleanup(patcher.stop)

    def tipping_cfg(self, **changes):
        return cfg(tip_usdc=0.10, tip_name="tipjar.eth", tip_address=self.TO, **changes)

    def test_the_name_hashes_as_ens_does(self):
        from buyer import tip
        # the namehash of "eth", from the ENS specification
        self.assertEqual(tip.namehash("eth"), "93cdeb708b7545dc668eb9280176169d1c33cfd8ed6f04690a0bcc88a93fc4ae")

    def test_a_real_payment_is_followed_by_a_real_tip_and_both_are_counted(self):
        from buyer import events, tip
        sent = wallet.Payment(0.10, self.TO, "0x" + "cd" * 32, {}, wallet.BASE)
        done = x402api.Status("complete", "all_delivered", ["code: TESTCODE9876"])
        events.start("order me a coffee")
        with patch.object(wallet, "usdc_balance", return_value=9.0), \
                patch.object(x402api, "create_invoice", return_value=x402api.Invoice("inv-5", 2_250_000, 30)), \
                patch.object(x402api, "pay", return_value=wallet.Payment(2.25, OPTION["payTo"], "0xabc", {})), \
                patch.object(x402api, "status", return_value=done), \
                patch.object(tip, "send", return_value=sent) as tipped:
            receipt = orders.buy(Limits.QUOTE, self.tipping_cfg())
        tipped.assert_called_once()
        self.assertIs(tipped.call_args.args[2], wallet.BASE)
        self.assertEqual((receipt.tip_usdc, receipt.tip_problem), (0.10, ""))
        self.assertAlmostEqual(orders.spent_today(), 2.35)
        order = events.load()["order"]
        self.assertIn("tipjar.eth", order["steps"]["tipped"]["detail"])
        self.assertTrue(order["tip_url"].startswith("https://basescan.org/tx/0x"))

    def test_a_rehearsal_tips_in_test_usdc_only(self):
        from buyer import events, testnet, tip
        paid = wallet.Payment(0.01, OPTION["payTo"], "0x" + "ab" * 32, {}, wallet.BASE_SEPOLIA)
        sent = wallet.Payment(0.10, self.TO, "0x" + "ef" * 32, {}, wallet.BASE_SEPOLIA)
        events.start("order me a coffee")
        with patch.object(x402api, "create_invoice", return_value=x402api.Invoice("inv-6", 2_250_000, 30)), \
                patch.object(testnet, "pay", return_value=paid), patch.object(tip, "send", return_value=sent) as tipped:
            receipt = orders.buy(Limits.QUOTE, self.tipping_cfg(), testnet=True)
        self.assertIs(tipped.call_args.args[2], wallet.BASE_SEPOLIA)
        self.assertEqual((receipt.mode, receipt.tip_usdc), ("testnet", 0.10))
        self.assertEqual(orders.spent_today(), 0)

    def test_a_failed_tip_is_reported_and_the_order_stands(self):
        from buyer import events, tip
        done = x402api.Status("complete", "all_delivered", ["code: TESTCODE9876"])
        events.start("order me a coffee")
        with patch.object(wallet, "usdc_balance", return_value=9.0), \
                patch.object(x402api, "create_invoice", return_value=x402api.Invoice("inv-7", 2_250_000, 30)), \
                patch.object(x402api, "pay", return_value=wallet.Payment(2.25, OPTION["payTo"], "0xabc", {})), \
                patch.object(x402api, "status", return_value=done), \
                patch.object(tip, "send", side_effect=tip.TipError("no route")):
            receipt = orders.buy(Limits.QUOTE, self.tipping_cfg())
        self.assertTrue(receipt.delivered)
        self.assertEqual(receipt.tip_usdc, 0.0)
        self.assertIn("was not sent", receipt.tip_problem)
        self.assertAlmostEqual(orders.spent_today(), 2.25)

    def test_a_rehearsal_can_send_a_real_tip_when_asked(self):
        from buyer import events, testnet, tip
        paid = wallet.Payment(0.01, OPTION["payTo"], "0x" + "ab" * 32, {}, wallet.BASE_SEPOLIA)
        sent = wallet.Payment(0.10, self.TO, "0x" + "ef" * 32, {}, wallet.BASE)
        events.start("order me a coffee")
        with patch.object(x402api, "create_invoice", return_value=x402api.Invoice("inv-10", 2_250_000, 30)), \
                patch.object(testnet, "pay", return_value=paid), patch.object(x402api, "pay") as real_payment, \
                patch.object(tip, "send", return_value=sent) as tipped:
            receipt = orders.buy(Limits.QUOTE, self.tipping_cfg(), testnet=True, real_tip=True)
            real_payment.assert_not_called()                      # the coffee itself is still not paid for
        self.assertIs(tipped.call_args.args[2], wallet.BASE)      # only the tip is on the real network
        self.assertEqual((receipt.mode, receipt.tip_real, receipt.paid_usdc), ("testnet", True, 0.01))
        self.assertAlmostEqual(orders.spent_today(), 0.10)        # and it is counted as real spending
        order = events.load()["order"]
        self.assertTrue(order["real_tip"])
        self.assertIn("was real", order["message"])
        self.assertNotIn("No real money moved", order["message"])

    def test_one_tip_by_itself(self):
        from buyer import tip
        sent = wallet.Payment(0.10, self.TO, "0x" + "cd" * 32, {}, wallet.BASE)
        with patch.object(tip, "send", return_value=sent) as tipped:
            result = orders.tip_only(self.tipping_cfg(), wallet.BASE)
        tipped.assert_called_once()
        self.assertEqual((result["tip_usdc"], result["tip_real"]), (0.10, True))
        self.assertAlmostEqual(orders.spent_today(), 0.10)
        with patch.object(tip, "send") as tipped:                 # held to the day's limit
            with self.assertRaisesRegex(orders.OrderError, "today's limit"):
                orders.tip_only(self.tipping_cfg(max_usd_per_day=0.15), wallet.BASE)
            tipped.assert_not_called()

    def test_the_tip_counts_towards_the_limits(self):
        with self.assertRaisesRegex(orders.OrderError, "per-order limit"):
            orders.buy(Limits.QUOTE, self.tipping_cfg(max_usd_per_order=2.30))

    def test_no_dry_run_ever_tips(self):
        from buyer import tip
        with patch.object(x402api, "create_invoice", return_value=x402api.Invoice("inv-8", 2_250_000, 30)), \
                patch.object(tip, "send") as tipped:
            orders.buy(Limits.QUOTE, self.tipping_cfg(), dry_run=True)
        tipped.assert_not_called()

    def test_the_tip_is_signed_once_for_the_exact_amount_and_recipient(self):
        from buyer import tip
        payload, requirements = tip._authorize(KEY, self.TO, 100_000, wallet.BASE_SEPOLIA)
        auth = payload["payload"]["authorization"]
        self.assertEqual((auth["to"], auth["value"]), (self.TO, "100000"))
        self.assertEqual((requirements["network"], requirements["asset"]), ("eip155:84532", wallet.BASE_SEPOLIA.usdc))
        self.assertEqual(wallet.transfer_data(self.TO, 100_000),
                         "0xa9059cbb" + self.TO[2:].lower().rjust(64, "0") + "186a0".rjust(64, "0"))

    def test_the_quote_says_the_tip_aloud(self):
        self.assertEqual(voice.tip_words(self.tipping_cfg()), ", plus a 10 cent tip to tipjar dot eth")
        self.assertEqual(voice.tip_words(cfg()), "")


class Record(unittest.TestCase):
    """The permanent order record: data/orders.json."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for name in ("CACHE", "DATA"):
            patcher = patch.object(config, name, Path(self.dir.name))
            patcher.start()
            self.addCleanup(patcher.stop)

    def real_order(self, state):
        from buyer import events
        events.start("order me a coffee")
        with patch.object(wallet, "usdc_balance", return_value=9.0), \
                patch.object(x402api, "create_invoice", return_value=x402api.Invoice("inv-rec", 2_260_000, 30)), \
                patch.object(x402api, "pay", return_value=wallet.Payment(2.26, OPTION["payTo"], "0x" + "aa" * 32, {})), \
                patch.object(x402api, "status", return_value=state):
            return orders.buy(Limits.QUOTE, cfg())

    FAILED = x402api.Status("complete", "all_error", [], {"error_code": "PARTIAL_FULFILLMENT", "redemption_info": {
        "orders": [{"id": "shop-order-1", "status": "temporary_failure",
                    "failure_reason": {"code": 100, "message": "unexpected error when delivering"}}]}})

    def test_a_misheard_line_is_not_kept_but_an_order_is(self):
        from buyer import events
        events.start("walk through our website in order I I")
        events.finish("failed", "can't find I I")
        self.assertEqual(events.all_orders(), [])
        self.real_order(x402api.Status("complete", "all_delivered", ["code: SECRETCODE1234"]))
        kept = events.all_orders()
        self.assertEqual(len(kept), 1)
        order = kept[0]
        self.assertEqual((order["invoice_id"], order["shop"], order["invoice_usdc"], order["paid_usdc"]),
                         ("inv-rec", "Bitrefill", 2.26, 2.26))
        self.assertEqual((order["status"], order["delivery_status"], order["paid_real"]), ("done", "all_delivered", True))
        self.assertTrue(order["transaction_url"].startswith("https://basescan.org/tx/0x"))
        self.assertEqual(order["payer"], Account.from_key(KEY).address)
        self.assertNotIn("SECRETCODE1234", (Path(self.dir.name) / "orders.json").read_text())

    def test_a_failed_delivery_keeps_the_shops_reason_and_can_be_asked_again(self):
        from buyer import dashboard, events
        receipt = self.real_order(self.FAILED)
        self.assertIn("Do not pay again", receipt.note)
        order = events.all_orders()[0]
        self.assertEqual((order["status"], order["delivery_status"], order["shop_orders"]),
                         ("failed", "all_error", ["shop-order-1"]))
        self.assertIn("unexpected error", order["problem"])
        # later the shop delivers after all: the record follows, and still holds no code
        late = x402api.Status("complete", "all_delivered", ["code: LATECODE5678"])
        with patch.object(x402api, "status", return_value=late):
            again = orders.refresh(order["uid"], cfg())
        self.assertEqual((again["status"], again["delivery_status"]), ("done", "all_delivered"))
        self.assertIn("5678", again["steps"]["delivered"]["detail"])
        self.assertNotIn("LATECODE5678", (Path(self.dir.name) / "orders.json").read_text())
        with patch.object(x402api, "status") as asked:      # a finished order is not asked about again
            listed = dashboard.order_list(cfg())
            asked.assert_not_called()
        self.assertEqual((listed["totals"]["orders"], listed["totals"]["real_usdc"], listed["totals"]["delivered"]),
                         (1, 2.26, 1))

    def test_the_shops_invoice_and_reason_are_kept_locally_without_any_code(self):
        from buyer import dashboard, events
        who = dict(contact_name="A Buyer", contact_phone="+8613800001234")
        events.start("order me a coffee")
        delivered = x402api.Status("complete", "all_delivered", ["code: SECRETCODE1234"], {
            "invoice_id": "inv-rec", "status": "complete", "delivery_status": "all_delivered",
            "redemption_info": {"orders": [{"id": "shop-1", "redemption_info": {"code": "SECRETCODE1234", "pin": "9911"}}]}})
        created = x402api.Invoice("inv-rec", 2_260_000, 30, {"invoice_id": "inv-rec", "price_usdc": "2260000",
                                                             "next_step": {"url": "https://api.bitrefill.com/x402/invoice/pay"}})
        with patch.object(wallet, "usdc_balance", return_value=9.0), \
                patch.object(x402api, "create_invoice", return_value=created), \
                patch.object(x402api, "pay", return_value=wallet.Payment(2.26, OPTION["payTo"], "0x" + "aa" * 32,
                                                                         {"accepted": True})), \
                patch.object(x402api, "status", return_value=delivered):
            orders.buy(Limits.QUOTE, cfg(**who))
        text = orders.invoice_file("inv-rec").read_text()
        kept = json.loads(text)
        self.assertEqual(kept["created"]["price_usdc"], "2260000")
        self.assertEqual(kept["created"]["next_step"]["url"], "https://api.bitrefill.com/x402/invoice/pay")
        self.assertEqual(kept["payment"], {"accepted": True})
        self.assertEqual(kept["status"]["delivery_status"], "all_delivered")
        self.assertEqual((kept["ordered_for"]["name"], kept["ordered_for"]["phone"]), ("A Buyer", "+8613800001234"))
        self.assertNotIn("SECRETCODE1234", text)
        self.assertNotIn("9911", text.replace("•9911", ""))        # only as a masked tail, if at all
        order = events.all_orders()[0]
        self.assertTrue(order["invoice_file"].endswith("inv-rec.json"))
        self.assertEqual(order["ordered_for"], "A Buyer")
        with patch.object(wallet, "usdc_balance", return_value=1.0):   # keep the test off the network
            page = dashboard.snapshot(cfg(**who))                   # the audience sees the last four digits only
        self.assertEqual((page["place"]["contact_name"], page["place"]["contact_phone"]), ("A Buyer", "+•••••••••1234"))
        self.assertNotIn("13800001234", json.dumps(page))

    def test_the_shops_reason_is_stored_in_full(self):
        from buyer import events
        self.real_order(self.FAILED)
        order = events.all_orders()[0]
        self.assertEqual(order["shop_error"], "PARTIAL_FULFILLMENT")
        self.assertEqual(order["shop_reasons"], [{"code": 100, "message": "unexpected error when delivering"}])
        kept = json.loads(orders.invoice_file("inv-rec").read_text())
        self.assertEqual(kept["status"]["redemption_info"]["orders"][0]["failure_reason"]["code"], 100)

    def test_orders_from_before_the_record_are_brought_in_once(self):
        from buyer import events
        day = "2026-12-05"
        for entry in (
            {"event": "created", "day": day, "invoice_id": "old-1", "price_usdc": 2.26,
             "quote": {"slug": "luckin-coffee-china", "name": "Luckin Coffee China", "package_value": "15",
                       "currency": "CNY", "price_usd": 2.25}},
            {"event": "paid", "day": day, "invoice_id": "old-1", "paid_usdc": 2.26, "pay_to": OPTION["payTo"],
             "transaction": "0x" + "bb" * 32},
            {"event": "tip", "day": day, "invoice_id": "old-1", "to": Tipping.TO, "name": "tipjar.eth",
             "transaction": "0x" + "cc" * 32, "paid_usdc": 0.1},
            {"event": "status", "day": day, "invoice_id": "old-1", "payment_status": "complete",
             "delivery_status": "all_error"},
            {"event": "created", "day": day, "invoice_id": "old-2", "price_usdc": 2.25, "quote": {}},
        ):
            orders._record(entry)
        orders._record({"event": "created", "day": day, "invoice_id": "old-3", "price_usdc": 2.25, "quote": {}})
        orders._record({"event": "paid_testnet", "day": day, "invoice_id": "old-3", "test_usdc": 0.01,
                        "transaction": "0x" + "dd" * 32})
        self.assertEqual(orders.backfill(), 1)             # the paid mainnet order only
        self.assertEqual(orders.backfill(), 0)
        by_invoice = {o["invoice_id"]: o for o in events.all_orders()}
        self.assertEqual(list(by_invoice), ["old-1"])      # the dry run and the testnet rehearsal are not kept
        failed = by_invoice["old-1"]
        self.assertEqual((failed["status"], failed["paid_real"], failed["tip_real"], failed["item"]),
                         ("failed", True, True, "Luckin Coffee China"))
        self.assertTrue(failed["transaction_url"].startswith("https://basescan.org/tx/0x"))

    def test_only_mainnet_orders_are_kept(self):
        from buyer import events, testnet, tip
        events.start("order me a coffee")                  # a dry run
        with patch.object(x402api, "create_invoice", return_value=x402api.Invoice("inv-dry", 2_250_000, 30)):
            orders.buy(Limits.QUOTE, cfg(), dry_run=True)
        events.start("order me a coffee")                  # a testnet rehearsal, even with a real tip
        paid = wallet.Payment(0.01, OPTION["payTo"], "0x" + "ab" * 32, {}, wallet.BASE_SEPOLIA)
        sent = wallet.Payment(0.10, Tipping.TO, "0x" + "ef" * 32, {}, wallet.BASE)
        with patch.object(x402api, "create_invoice", return_value=x402api.Invoice("inv-test", 2_250_000, 30)), \
                patch.object(testnet, "pay", return_value=paid), patch.object(tip, "send", return_value=sent):
            orders.buy(Limits.QUOTE, cfg(tip_usdc=0.10, tip_address=Tipping.TO), testnet=True, real_tip=True)
        self.assertEqual(events.all_orders(), [])
        self.assertAlmostEqual(orders.spent_today(), 0.10)  # the real tip still counts against the limits
        self.real_order(x402api.Status("complete", "all_delivered", ["code: X"]))
        self.assertEqual([o["invoice_id"] for o in events.all_orders()], ["inv-rec"])

    def test_older_test_entries_are_dropped_from_the_record(self):
        from buyer import events
        events.keep({"uid": "a", "invoice_id": "real-1", "paid_real": True, "paid_usdc": 2.26, "started": 2})
        records = events.book()
        records["b"] = {"uid": "b", "invoice_id": "test-1", "paid_real": False, "paid_usdc": 0.01, "started": 1}
        records["c"] = {"uid": "c", "invoice_id": "dry-1", "status": "dry_run", "started": 0}
        config.write_private(events._book_path(), json.dumps(records))
        self.assertEqual(events.prune(), 2)
        self.assertEqual(list(events.book()), ["a"])


class Paying_People(unittest.TestCase):
    """Sending USDC to a saved person or an ENS name."""

    A = "0x1111111111111111111111111111111111119136"
    B = "0x00000000000000000000000000000000000000B0"

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for name in ("CACHE", "DATA"):   # never the real folders
            patcher = patch.object(config, name, Path(self.dir.name))
            patcher.start()
            self.addCleanup(patcher.stop)

    def save(self, name="Rahul", ens="rahulsharma.eth", address=None):
        from buyer import contacts, tip
        with patch.object(tip, "resolve_ens", return_value=address or self.A):
            return contacts.add(name, ens)

    def test_what_counts_as_a_payment_request(self):
        from buyer import pay
        self.assertEqual(pay.parse_send("Hey Lamp, send 2 USDC to Rahul"), (2.0, "Rahul"))
        self.assertEqual(pay.parse_send("send two dollars to tip jar dot eth"), (2.0, "tip jar dot eth"))
        self.assertEqual(pay.parse_send("pay rahul five bucks"), (5.0, "rahul"))
        self.assertEqual(pay.parse_send("send fifty cents to tipjar.eth please"), (0.5, "tipjar.eth"))
        self.assertEqual(pay.parse_send("send a payment of 2 usdc to rahul sharma"), (2.0, "rahul sharma"))
        for text in ("give me a pep talk", "pay attention to this", "send it over", "order me a coffee",
                     "send some money to rahul"):
            self.assertIsNone(pay.parse_send(text), text)

    def test_a_tip_with_no_amount_said(self):
        from buyer import pay
        for text, who in (("Hey Lamp, send a tip to Captain", "Captain"), ("send Virgin a tip", "Virgin"),
                          ("give captain a small tip", "captain"), ("tip Captain", "Captain"),
                          ("Hey Lamp, tip Virgin please", "Virgin"), ("leave a tip for Captain", "Captain")):
            self.assertEqual(pay.parse_tip(text), who, text)
            self.assertIsNone(pay.parse_send(text), text)
        for text in ("send a tip", "give me a tip", "what's a good tip for travelling", "the tip of the iceberg",
                     "order me a coffee", "send 2 usdc to captain"):
            self.assertIsNone(pay.parse_tip(text), text)
        # a tip that names its amount is an ordinary payment of that amount
        self.assertEqual(pay.parse_send("send a 2 USDC tip to Captain"), (2.0, "Captain"))
        self.assertEqual(pay.parse_send("tip captain 1 dollar"), (1.0, "captain"))
        self.assertIsNone(pay.parse_tip("send a 2 USDC tip to Captain"))

    def test_a_spoken_tip_sends_the_fixed_amount_to_a_saved_person_after_a_yes(self):
        import queue
        from buyer import events, pay, tip

        class Fake:
            def __init__(self, lines):
                self.heard, self.said = queue.Queue(), []
                for line in lines:
                    self.heard.put(line)
            def say(self, text): self.said.append(text)
            def working(self, on): pass
            def celebrate(self): pass

        self.save("Captain", "tipjar.eth")

        def moved(key, to, atomic, network):
            return wallet.Payment(atomic / 1e6, to, "0x" + "aa" * 32, {}, network)

        with patch.object(tip, "resolve_ens", return_value=self.A), patch.object(tip, "transfer", side_effect=moved) as sent, \
                patch.object(tip, "send") as shop_tip, patch.object(voice, "CONFIRM_WITHIN", 0.2):
            lamp = Fake(["Hey Lamp, send a tip to kaptain", "yes", "send a tip to Priya", "tip captain", "no", "\x04"])
            voice.run(cfg(tip_usdc=0.10, tip_address=self.B), lamp, console=True)
        sent.assert_called_once_with(KEY, self.A, 100_000, wallet.BASE)          # 0.10 USDC, once, to the saved wallet
        shop_tip.assert_not_called()                                              # and no shop tip on top of it
        self.assertIn("Send a 0.10 USDC tip to Captain, tipjar dot eth, wallet ending 9 1 3 6?", lamp.said[0])
        self.assertEqual(lamp.said[1], "Done. I tipped Captain 0.10 USDC.")
        self.assertIn("only pay people saved", lamp.said[2])                      # Priya is not saved: refused
        self.assertIn("Send a 0.10 USDC tip to Captain", lamp.said[3])
        self.assertEqual(lamp.said[4], "Okay, cancelled. Nothing was sent.")      # asked again, said no
        self.assertAlmostEqual(orders.spent_today(), 0.10)
        kept = events.all_orders()
        self.assertEqual((len(kept), kept[0]["item"], kept[0]["paid_usdc"]), (1, "0.10 USDC tip to Captain", 0.1))

    def test_the_tip_amount_is_a_setting(self):
        import queue
        from buyer import pay, tip

        class Fake:
            def __init__(self, lines):
                self.heard, self.said = queue.Queue(), []
                for line in lines:
                    self.heard.put(line)
            def say(self, text): self.said.append(text)
            def working(self, on): pass
            def celebrate(self): pass

        self.save("Virgin", "virgin.eth", self.B)
        with patch.object(tip, "resolve_ens", return_value=self.B), \
                patch.object(tip, "transfer", return_value=wallet.Payment(0.25, self.B, "0x" + "aa" * 32, {}, wallet.BASE)) as sent:
            lamp = Fake(["tip virgin", "yes", "\x04"])
            voice.run(cfg(person_tip_usdc=0.25), lamp, console=True)
        sent.assert_called_once_with(KEY, self.B, 250_000, wallet.BASE)
        self.assertIn("a 0.25 USDC tip to Virgin", lamp.said[0])

    def test_ens_names_as_a_voice_hears_them(self):
        from buyer import contacts
        self.assertEqual(contacts.normalize_ens("tip jar dot eth"), "tipjar.eth")
        self.assertEqual(contacts.normalize_ens("Vitalik dot E T H"), "vitalik.eth")
        self.assertEqual(contacts.normalize_ens("rahulsharma eth"), "rahulsharma.eth")
        self.assertEqual(contacts.normalize_ens("name.base.eth"), "name.base.eth")

    def test_a_saved_person_is_found_by_a_name_said_roughly(self):
        from buyer import contacts
        self.save("Rahul Sharma", "rahulsharma.eth")
        self.save("Captain", "tipjar.eth", self.B)
        for heard in ("Rahul", "rahul sharma", "Rahool", "rahulsharma dot eth", "rahul sharma dot E T H"):
            self.assertEqual((contacts.find(heard) or {}).get("name"), "Rahul Sharma", heard)
        for heard in ("captain", "Kaptain", "captain code"):
            self.assertEqual((contacts.find(heard) or {}).get("name"), "Captain", heard)
        for heard in ("Priya", "bob", "the lamp"):
            self.assertIsNone(contacts.find(heard), heard)
        self.assertTrue(contacts.remove("captain"))
        self.assertIsNone(contacts.find("captain"))

    def test_a_saved_person_is_paid_at_the_wallet_that_was_checked(self):
        from buyer import pay, tip
        self.save()
        with patch.object(tip, "resolve_ens", return_value=self.A):
            to = pay.recipient("rahul")
        self.assertEqual((to.label, to.address, to.ens, to.saved), ("Rahul", self.A, "rahulsharma.eth", True))
        self.assertIn("wallet ending 9 1 3 6", to.spoken())
        with patch.object(tip, "resolve_ens", return_value=self.B):      # the name was repointed since
            with self.assertRaisesRegex(pay.PayError, "different wallet"):
                pay.recipient("rahul")
        with patch.object(tip, "resolve_ens", side_effect=tip.TipError("offline")):   # can't check now: don't send
            with self.assertRaisesRegex(pay.PayError, "couldn't check"):
                pay.recipient("rahul")

    def test_nobody_who_is_not_saved_can_be_paid(self):
        from buyer import pay, tip
        self.save()
        with patch.object(tip, "resolve_ens", return_value=self.B) as looked_up:
            for stranger in ("Priya", "some one dot eth", "vitalik.eth", self.B):
                with self.assertRaisesRegex(pay.PayError, "only pay people saved"):
                    pay.recipient(stranger)
            looked_up.assert_not_called()          # an unsaved name is not even looked up

    def test_a_name_that_fits_two_saved_people_is_not_guessed(self):
        from buyer import pay, tip
        self.save("Rahul Sharma", "rahulsharma.eth")
        self.save("Rahul Verma", "rahulverma.eth", self.B)
        with patch.object(tip, "resolve_ens", return_value=self.A):
            with self.assertRaisesRegex(pay.PayError, "not sure who you mean.*Rahul Sharma.*Rahul Verma|not sure who you mean.*Rahul Verma.*Rahul Sharma"):
                pay.recipient("Rahul")
            self.assertEqual(pay.recipient("rahul sharma").label, "Rahul Sharma")
        with patch.object(tip, "resolve_ens", return_value=self.B):
            self.assertEqual(pay.recipient("Rahul Verma").address, self.B)

    def test_a_spoken_payment_always_waits_for_a_yes(self):
        import queue
        from buyer import events, pay, tip

        class Fake:
            def __init__(self, replies):
                self.heard, self.said = queue.Queue(), []
                for reply in replies:
                    self.heard.put(reply)
            def say(self, text): self.said.append(text)
            def working(self, on): pass
            def celebrate(self): pass

        self.save()
        sent = wallet.Payment(1.0, self.A, "0x" + "aa" * 32, {}, wallet.BASE)
        with patch.object(tip, "resolve_ens", return_value=self.A), patch.object(tip, "transfer", return_value=sent) as moved, \
                patch.object(voice, "CONFIRM_WITHIN", 0.2):
            for replies in ([], ["no"], ["what was that again sorry"]):            # silence, a no, and chatter
                lamp = Fake(replies)
                voice.pay_someone(lamp, cfg(), "send 1 usdc to rahul", 1.0, "rahul", console=True, dry_run=False,
                                  testnet=False, confirm=False)                     # even with --no-confirm
                self.assertIn("Say yes to send it", lamp.said[0])
                moved.assert_not_called()
            lamp = Fake(["yes"])
            voice.pay_someone(lamp, cfg(), "send 1 usdc to rahul", 1.0, "rahul", console=True, dry_run=False,
                              testnet=False, confirm=False)
            moved.assert_called_once()
        self.assertIn("wallet ending 9 1 3 6", lamp.said[0])

    def test_a_real_payment_is_sent_once_counted_and_kept(self):
        from buyer import events, pay, tip
        to = pay.Recipient("Rahul", self.B, "rahulsharma.eth", saved=True)
        sent = wallet.Payment(2.0, self.B, "0x" + "aa" * 32, {}, wallet.BASE)
        events.start("send 2 usdc to rahul", kind="payment")
        with patch.object(tip, "transfer", return_value=sent) as moved:
            done = pay.send(to, 2.0, cfg())
        moved.assert_called_once_with(KEY, self.B, 2_000_000, wallet.BASE)
        self.assertEqual((done.mode, done.amount), ("real", 2.0))
        self.assertTrue(done.transaction_url.startswith("https://basescan.org/tx/0x"))
        self.assertEqual(orders.spent_today(), 2.0)
        kept = events.all_orders()
        self.assertEqual(len(kept), 1)
        self.assertEqual((kept[0]["kind"], kept[0]["paid_real"], kept[0]["pay_to"], kept[0]["status"]),
                         ("payment", True, self.B, "done"))

    def test_limits_hold_for_payments_and_the_tip_is_part_of_them(self):
        from buyer import pay, tip
        to = pay.Recipient("Rahul", self.B, saved=True)
        with patch.object(tip, "transfer") as moved:
            with self.assertRaisesRegex(pay.PayError, "over the limit"):
                pay.send(to, 6.0, cfg())
            orders._record({"event": "paid", "day": __import__("datetime").date.today().isoformat(), "paid_usdc": 9.0})
            with self.assertRaisesRegex(pay.PayError, "today's limit"):
                pay.send(to, 2.0, cfg())
            moved.assert_not_called()

    def test_a_payment_to_a_person_carries_no_tip(self):
        from buyer import events, pay, tip
        def paid(key, to, atomic, network):
            return wallet.Payment(atomic / 1e6, to, "0x" + "aa" * 32, {}, network)
        with_tip = cfg(tip_usdc=0.10, tip_address=self.A, tip_name="tipjar.eth")   # tips are on for purchases
        events.start("send 1 usdc to rahul", kind="payment")
        with patch.object(tip, "transfer", side_effect=paid) as moved, patch.object(tip, "send") as tip_sent:
            pay.send(pay.Recipient("Rahul", self.B, saved=True), 1.0, with_tip)
            pay.send(pay.Recipient("Rahul", self.B, saved=True), 4.95, with_tip)      # 4.95 fits: nothing is added
        tip_sent.assert_not_called()
        self.assertEqual(moved.call_count, 2)
        self.assertAlmostEqual(orders.spent_today(), 5.95)
        self.assertNotIn("tipped", events.load()["order"]["steps"])
        self.assertNotIn("tipped", [key for key, _ in events.PAYMENT_STEPS])

    def test_testnet_and_dry_run_spend_nothing_real_and_are_not_kept(self):
        from buyer import events, pay, tip
        to = pay.Recipient("Rahul", self.B, saved=True)
        events.start("send 1 usdc to rahul", kind="payment")
        with patch.object(tip, "transfer") as moved:
            dry = pay.send(to, 1.0, cfg(), dry_run=True)
            moved.assert_not_called()
        self.assertEqual(dry.mode, "dry_run")
        events.start("send 1 usdc to rahul", kind="payment")
        test = wallet.Payment(1.0, self.B, "0x" + "cc" * 32, {}, wallet.BASE_SEPOLIA)
        with patch.object(tip, "transfer", return_value=test) as moved:
            sent = pay.send(to, 1.0, cfg(), testnet=True)
        self.assertIs(moved.call_args.args[3], wallet.BASE_SEPOLIA)
        self.assertEqual(sent.mode, "testnet")
        self.assertEqual(orders.spent_today(), 0)
        self.assertEqual(events.all_orders(), [])

    def test_only_the_people_page_can_change_who_gets_paid(self):
        import urllib.request
        from buyer import contacts, dashboard, tip
        url = dashboard.serve(cfg(), 18842, background=True)

        def post(path, body, **headers):
            request = urllib.request.Request(url + path, data=json.dumps(body).encode(), method="POST",
                                             headers={"Content-Type": "application/json", **headers})
            try:
                with urllib.request.urlopen(request, timeout=5) as response:
                    return response.status, json.loads(response.read())
            except urllib.error.HTTPError as error:
                return error.code, None

        person = {"name": "Mallory", "ens": "mallory.eth"}
        self.assertEqual(post("/people/add", person)[0], 403)                                   # no token
        self.assertEqual(post("/people/add", person, **{"X-Lamp-Token": "guess"})[0], 403)      # wrong token
        self.assertEqual(contacts.all_contacts(), [])
        with patch.object(tip, "resolve_ens", return_value=self.B):
            status, answer = post("/people/add", {"name": "Rahul", "ens": "rahul sharma dot eth"},
                                  **{"X-Lamp-Token": dashboard.TOKEN})
        self.assertEqual((status, answer["ok"], answer["person"]["ens"], answer["person"]["address"]),
                         (200, True, "rahulsharma.eth", self.B))
        with patch.object(tip, "resolve_ens", side_effect=tip.TipError("points to no address")):
            status, answer = post("/people/add", {"name": "Ghost", "ens": "nobody.eth"}, **{"X-Lamp-Token": dashboard.TOKEN})
        self.assertEqual((status, answer["ok"]), (200, False))
        self.assertIn("could not be looked up", answer["error"])
        with urllib.request.urlopen(url + "/people.json", timeout=5) as response:
            self.assertEqual([p["name"] for p in json.loads(response.read())["people"]], ["Rahul"])
        self.assertEqual(post("/people/remove", {"name": "rahul"}, **{"X-Lamp-Token": dashboard.TOKEN})[1], {"ok": True})
        self.assertEqual(contacts.all_contacts(), [])


class CoinbaseWallet(unittest.TestCase):
    """WALLET_BACKEND=cdp: the key is held by Coinbase. No test here reaches Coinbase."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for name in ("CACHE", "DATA"):   # never the real folders
            patcher = patch.object(config, name, Path(self.dir.name))
            patcher.start()
            self.addCleanup(patcher.stop)

    def adapter(self):
        """The SDK's own synchronous account, with its HTTP calls to Coinbase replaced by a local key."""
        from cdp import EvmLocalAccount
        local = Account.from_key(KEY)

        class Remote:   # stands in for Coinbase's signing endpoints
            unsafe_sign_hash = staticmethod(local.unsafe_sign_hash)
            sign_transaction = staticmethod(local.sign_transaction)

            @staticmethod
            def sign_message(signable):   # as the real endpoint behaves: it signs the hex digits as text
                return local.sign_message(encode_defunct(text=signable.body.hex()))

        account = EvmLocalAccount.__new__(EvmLocalAccount)
        account._address, account._sync_account = local.address, Remote()
        return account

    def wallet_for(self, account):
        from buyer import cdp_wallet
        held = cdp_wallet.CdpWallet("key-id", "key-secret", "wallet-secret", "lamp-agent")
        held._connect = lambda: account
        return held

    def test_a_key_string_and_a_signer_are_interchangeable(self):
        held = self.wallet_for(self.adapter())
        self.assertEqual(wallet.address(held), wallet.address(KEY))
        self.assertEqual((wallet.backend(KEY), wallet.backend(held)), ("local", "cdp"))
        self.assertEqual(wallet.sign_text(held, "hello"), wallet.sign_text(KEY, "hello"))

    def test_a_payment_signed_through_coinbases_adapter_verifies(self):
        from eth_account.messages import encode_typed_data
        held = self.wallet_for(self.adapter())
        payload = wallet.sign_payment(held, REQUIREMENTS, OPTION)
        auth = payload["payload"]["authorization"]
        self.assertEqual((auth["from"], auth["to"], auth["value"]), (wallet.address(KEY), OPTION["payTo"], "2250000"))
        signable = encode_typed_data(
            domain_data={"name": "USD Coin", "version": "2", "chainId": 8453, "verifyingContract": wallet.BASE.usdc},
            message_types={"TransferWithAuthorization": [
                {"name": "from", "type": "address"}, {"name": "to", "type": "address"},
                {"name": "value", "type": "uint256"}, {"name": "validAfter", "type": "uint256"},
                {"name": "validBefore", "type": "uint256"}, {"name": "nonce", "type": "bytes32"}]},
            message_data={"from": auth["from"], "to": auth["to"], "value": 2250000,
                          "validAfter": int(auth["validAfter"]), "validBefore": int(auth["validBefore"]),
                          "nonce": bytes.fromhex(auth["nonce"][2:])})
        self.assertEqual(Account.recover_message(signable, signature=payload["payload"]["signature"]),
                         wallet.address(KEY))

    def test_the_shop_sign_in_works_with_a_coinbase_wallet(self):
        held = self.wallet_for(self.adapter())
        info = {"domain": "api.bitrefill.com", "uri": "https://api.bitrefill.com/x402/connect", "version": "1",
                "nonce": "abc123", "issuedAt": "2026-12-05T00:00:00.000Z"}
        header = json.loads(base64.b64decode(x402api._sign_in_header(held, {"extensions": {"sign-in-with-x": {"info": info}}})))
        message = x402api.siwe_message(info, header["address"])
        self.assertEqual(Account.recover_message(encode_defunct(text=message), signature=header["signature"]),
                         wallet.address(KEY))

    def test_a_transfer_is_signed_by_the_wallet_and_sent_by_us(self):
        held = self.wallet_for(self.adapter())
        sent = {}

        def rpc(network, method, params):
            if method == "eth_sendRawTransaction":
                sent["raw"] = params[0]
                return "0x" + "ab" * 32
            return {"eth_estimateGas": "0xb000", "eth_maxPriorityFeePerGas": "0x1", "eth_getTransactionCount": "0x3",
                    "eth_getBlockByNumber": {"baseFeePerGas": "0x10"}, "eth_getTransactionReceipt": {"status": "0x1"}}[method]

        with patch.object(wallet, "rpc", side_effect=rpc):
            done = wallet.send_usdc(held, Tipping.TO, 100_000, wallet.BASE)
        self.assertEqual(done, "0x" + "ab" * 32)
        self.assertEqual(Account.recover_transaction(sent["raw"]), wallet.address(KEY))

    def test_the_wallet_connects_once_and_its_address_is_remembered(self):
        from buyer import cdp_wallet
        account, connections = self.adapter(), []
        held = cdp_wallet.CdpWallet("key-id", "key-secret", "wallet-secret", "lamp-agent")
        held._connect = lambda: connections.append(1) or account
        self.assertEqual(held.address, account.address)
        wallet.sign_text(held, "one")
        wallet.sign_text(held, "two")
        self.assertEqual(len(connections), 1)
        again = cdp_wallet.CdpWallet("key-id", "key-secret", "wallet-secret", "lamp-agent")
        again._connect = lambda: self.fail("the address alone should not need Coinbase")
        self.assertEqual(again.address, account.address)
        other = cdp_wallet.CdpWallet("another-key", "s", "w", "lamp-agent")   # a different project: not that address
        other._connect = lambda: connections.append(2) or account
        other.address
        self.assertEqual(connections, [1, 2])

    def test_settings_choose_the_backend_and_say_what_is_missing(self):
        from buyer import cdp_wallet
        with patch.object(config, "_read_env_file", return_value={}), \
                patch.dict("os.environ", {"WALLET_BACKEND": "cdp", "CDP_API_KEY_ID": "id", "CDP_API_KEY_SECRET": "a\\nb",
                                          "CDP_WALLET_SECRET": "w", "AGENT_WALLET_PRIVATE_KEY": KEY}, clear=True):
            cfg_ = config.load()
        self.assertIsInstance(cfg_.wallet_key, cdp_wallet.CdpWallet)        # and nothing was contacted to make it
        self.assertEqual((cfg_.wallet_backend, cfg_.wallet_key.api_key_secret, cfg_.missing_for_purchase()),
                         ("cdp", "a\nb", []))
        with patch.object(config, "_read_env_file", return_value={}), \
                patch.dict("os.environ", {"WALLET_BACKEND": "cdp", "AGENT_WALLET_PRIVATE_KEY": KEY}, clear=True):
            cfg_ = config.load()
        self.assertIsNone(cfg_.wallet_key)                                    # the local key is not quietly used instead
        self.assertIn("CDP_API_KEY_ID", cfg_.missing_for_purchase()[0])
        with patch.object(config, "_read_env_file", return_value={}), \
                patch.dict("os.environ", {"AGENT_WALLET_PRIVATE_KEY": KEY}, clear=True):
            self.assertEqual((config.load().wallet_backend, config.load().wallet_key), ("local", KEY))

    def test_a_coinbase_wallet_funds_itself_on_testnet_and_never_on_mainnet(self):
        held = self.wallet_for(self.adapter())
        asked, balances = [], iter([0.0, 5.0])
        held.request_faucet = lambda network, token: asked.append((network, token)) or "0xfaucet"
        with patch.object(wallet, "usdc_balance", side_effect=lambda *a: next(balances)), \
                patch.object(wallet.time, "sleep"):
            self.assertTrue(wallet.request_test_funds(held, wallet.BASE_SEPOLIA, 1.0))
        self.assertEqual(asked, [("base-sepolia", "usdc")])
        self.assertFalse(wallet.request_test_funds(held, wallet.BASE, 1.0))       # no faucet for real money
        self.assertFalse(wallet.request_test_funds(KEY, wallet.BASE_SEPOLIA, 1.0))  # a plain key has no faucet
        self.assertEqual(len(asked), 1)

    def test_coinbases_facilitator_is_tried_first_for_a_coinbase_wallet(self):
        from buyer import tip
        held = self.wallet_for(self.adapter())
        held.facilitator = lambda: ("https://api.cdp.coinbase.com/platform/v2/x402", {"Authorization": "Bearer jwt"})
        tried = []

        def settle(base, payload, requirements, headers=None):
            tried.append((base, dict(headers or {})))
            if "coinbase" in base:
                raise tip.TipError("not today")
            return "0x" + "cd" * 32

        with patch.object(wallet, "usdc_balance", return_value=5.0), patch.object(wallet, "gas_balance", return_value=0.0), \
                patch.object(tip, "_settle", side_effect=settle):
            paid = tip.transfer(held, Tipping.TO, 100_000, wallet.BASE)
        self.assertEqual(tried[0], ("https://api.cdp.coinbase.com/platform/v2/x402", {"Authorization": "Bearer jwt"}))
        self.assertEqual((tried[1][0], paid.transaction), ("https://facilitator.payai.network", "0x" + "cd" * 32))


class CoffeeCooldown(unittest.TestCase):
    COFFEE = orders.Quote("luckin-coffee-china", "Luckin Coffee China", "18", "CNY", 2.70)
    TEA = orders.Quote("cha-panda-card-china", "CHA PANDA Card China", "10", "CNY", 1.50)

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for name in ("CACHE", "DATA"):   # never the real folders
            patcher = patch.object(config, name, Path(self.dir.name))
            patcher.start()
            self.addCleanup(patcher.stop)

    def on(self, **settings):
        """Settings with the cooldown at its real default, unless the test says otherwise."""
        return cfg(**{"coffee_cooldown_minutes": 180.0, **settings})

    def rehearse(self, quote, **settings):
        from buyer import events, testnet
        paid = wallet.Payment(0.01, OPTION["payTo"], "0x" + "ab" * 32, {}, wallet.BASE_SEPOLIA)
        events.start("order")
        with patch.object(x402api, "create_invoice", return_value=x402api.Invoice("inv-c", round(quote.price_usd * 1e6), 30)), \
                patch.object(testnet, "pay", return_value=paid):
            return orders.buy(quote, self.on(**settings), testnet=True)

    def test_a_second_coffee_too_soon_is_refused_with_a_line_and_the_time_left(self):
        self.rehearse(self.COFFEE)
        with patch.object(x402api, "create_invoice") as created:
            with self.assertRaises(orders.CooldownError) as refused:
                orders.buy(self.COFFEE, self.on(), testnet=True)
            created.assert_not_called()                      # refused before anything is ordered
        line = str(refused.exception)
        self.assertIn(line.split(" {")[0][:12], " ".join(orders.TOO_MUCH_CAFFEINE))
        self.assertRegex(line, r"(2 hours and 59 minutes|3 hours)")
        self.assertNotIn("{", line)
        with patch.object(orders, "resolve", return_value="luckin-coffee-china"), patch.object(bitrefill, "details") as looked_up:
            with self.assertRaises(orders.CooldownError):
                orders.quote("coffee", self.on())                # refused at the quote, before a price is fetched
            looked_up.assert_not_called()

    def test_tea_is_never_held_back_and_coffee_comes_back_after_the_wait(self):
        self.rehearse(self.COFFEE)
        self.rehearse(self.TEA)                              # tea right after a coffee: fine
        self.rehearse(self.TEA)
        self.assertEqual(orders.coffee_wait("cha-panda-card-china", self.on()), 0)
        later = time.time() + 181 * 60
        with patch.object(orders.time, "time", return_value=later):
            self.assertEqual(orders.coffee_wait("luckin-coffee-china", self.on()), 0)
            orders.check_cooldown("luckin-coffee-china", self.on())

    def test_the_wait_is_a_setting_and_zero_turns_it_off(self):
        self.rehearse(self.COFFEE)
        self.assertAlmostEqual(orders.coffee_wait("luckin-coffee-china", self.on(coffee_cooldown_minutes=10)), 600, delta=5)
        self.assertEqual(orders.coffee_wait("luckin-coffee-china", self.on(coffee_cooldown_minutes=0)), 0)
        self.rehearse(self.COFFEE, coffee_cooldown_minutes=0)

    def test_a_dry_run_or_a_failed_delivery_does_not_start_the_wait(self):
        from buyer import events
        events.start("order")
        with patch.object(x402api, "create_invoice", return_value=x402api.Invoice("inv-d", 2_700_000, 30)):
            orders.buy(self.COFFEE, self.on(), dry_run=True)
        self.assertIsNone(orders.last_coffee())
        failed = x402api.Status("complete", "all_error", [], {})
        events.start("order")
        with patch.object(wallet, "usdc_balance", return_value=9.0), \
                patch.object(x402api, "create_invoice", return_value=x402api.Invoice("inv-f", 2_700_000, 30)), \
                patch.object(x402api, "pay", return_value=wallet.Payment(2.70, OPTION["payTo"], "0xabc", {})), \
                patch.object(x402api, "status", return_value=failed):
            orders.buy(self.COFFEE, self.on())
        self.assertIsNone(orders.last_coffee())             # paid but never delivered: no coffee was had

    def test_the_lamp_says_the_line_itself(self):
        import queue

        class Fake:
            def __init__(self, lines):
                self.heard, self.said = queue.Queue(), []
                for line in lines:
                    self.heard.put(line)
            def say(self, text): self.said.append(text)
            def working(self, on): pass
            def celebrate(self): pass

        self.rehearse(self.COFFEE)
        lamp = Fake(["order me a coffee", "\x04"])
        with patch.object(bitrefill, "details") as looked_up, patch.object(x402api, "create_invoice") as created:
            voice.run(self.on(), lamp, console=True, testnet=True)
            looked_up.assert_not_called()
            created.assert_not_called()
        self.assertEqual(len(lamp.said), 1)
        self.assertNotIn("I can't order that", lamp.said[0])
        self.assertTrue(any(lamp.said[0].startswith(t.split("{")[0]) for t in orders.TOO_MUCH_CAFFEINE))

    def test_times_as_they_are_spoken(self):
        self.assertEqual(orders.spoken_time(3 * 3600), "3 hours")
        self.assertEqual(orders.spoken_time(2 * 3600 + 9 * 60 + 5), "2 hours and 10 minutes")
        self.assertEqual(orders.spoken_time(45 * 60), "45 minutes")
        self.assertEqual(orders.spoken_time(61 * 60), "1 hour and 1 minute")
        self.assertEqual(orders.spoken_time(40), "a minute")
        self.assertEqual(orders.spoken_time(10), "under a minute")


class Keywords(unittest.TestCase):
    """Only a request with a keyword in it is acted on, printed, or put on the status page."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for name in ("CACHE", "DATA"):   # never the real folders
            patcher = patch.object(config, name, Path(self.dir.name))
            patcher.start()
            self.addCleanup(patcher.stop)

    def listen(self, lines, **options):
        import contextlib, io, queue

        class Fake:
            def __init__(self):
                self.heard, self.said = queue.Queue(), []
                for line in [*lines, "\x04"]:
                    self.heard.put(line)
            def say(self, text): self.said.append(text)
            def working(self, on): pass
            def celebrate(self): pass

        lamp, printed = Fake(), io.StringIO()
        with contextlib.redirect_stdout(printed), patch.object(voice, "CONFIRM_WITHIN", 0.2):
            voice.run(cfg(), lamp, console=True, dry_run=True, **options)
        return lamp, printed.getvalue()

    CHATTER = ["what time is it", "I really love coffee in the morning", "did you see the tip jar",
               "order me a sandwich", "buy me a new laptop", "get me the report by five",
               "we should send the invoice tomorrow", "yes", "no way", "tea is better than coffee honestly"]

    def test_talk_that_is_not_a_request_leaves_no_trace(self):
        from buyer import events
        with patch.object(orders, "quote") as quoted, patch.object(bitrefill, "search") as searched:
            lamp, printed = self.listen(self.CHATTER)
            quoted.assert_not_called()
            searched.assert_not_called()          # not even a lookup for "sandwich"
        self.assertEqual(lamp.said, [])           # the lamp says nothing
        self.assertNotIn("HEARD", printed)        # the terminal shows none of it
        self.assertIsNone(events.load()["order"]) # and the status page has nothing

    def test_a_keyword_request_is_acted_on_shown_and_recorded(self):
        from buyer import events
        quote = orders.Quote("cha-panda-card-china", "CHA PANDA Card China", "10", "CNY", 1.50)
        with patch.object(orders, "quote", return_value=quote), \
                patch.object(x402api, "create_invoice", return_value=x402api.Invoice("inv-k", 1_500_000, 30)):
            lamp, printed = self.listen(["what time is it", "Hey Lamp, order me a tea", "sounds good to me", "yes"])
        self.assertEqual(printed.count("HEARD:"), 2)                     # the order and the yes, nothing else
        self.assertIn("HEARD: Hey Lamp, order me a tea", printed)
        self.assertIn("HEARD: yes", printed)
        self.assertIn("I found CHA PANDA Card China", lamp.said[0])
        self.assertEqual(events.load()["order"]["heard"], "Hey Lamp, order me a tea")

    def test_a_known_thing_it_cannot_buy_still_gets_an_answer(self):
        with patch.object(bitrefill, "search", return_value=[]):
            lamp, printed = self.listen(["order me a diet coke"])
        self.assertEqual(len(lamp.said), 1)
        self.assertIn("I can't find diet coke", lamp.said[0])
        self.assertIn("HEARD: order me a diet coke", printed)

    def test_payment_words_trigger_and_everything_can_be_shown_when_asked(self):
        from buyer import events
        lamp, printed = self.listen(["nice weather", "send a tip to Priya"])
        self.assertIn("only pay people saved", lamp.said[0])             # "tip" was heard: answered, and shown
        self.assertEqual(printed.count("HEARD:"), 1)
        self.assertEqual(events.load()["order"]["status"], "failed")
        lamp, printed = self.listen(["nice weather", "what time is it"], show_all=True)
        self.assertEqual(printed.count("HEARD:"), 2)                     # troubleshooting: every line
        self.assertEqual(lamp.said, [])


class Place(unittest.TestCase):
    def test_china_map_shift(self):
        from buyer import luckin
        lat, lon = luckin.wgs84_to_gcj02(22.5430151, 113.9876468)
        # GCJ-02 sits a few hundred metres south-east of GPS in Shenzhen
        self.assertAlmostEqual(lat, 22.5401, places=3)
        self.assertAlmostEqual(lon, 113.9926, places=3)


if __name__ == "__main__":
    unittest.main()
