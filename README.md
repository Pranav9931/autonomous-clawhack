# Lamp, order me a coffee

A voice agent that buys something real and pays for it itself, in stablecoins.

You say **"Hey Lamp, order me a coffee."** The lamp quotes a price, you say **"yes"**, and the
agent pays in USDC from its own wallet. A Luckin Coffee gift code appears on the laptop screen.

```
 you ──voice──▶ lamp (lampOS) ──voice/heard──▶ buyer (this repo, on the laptop)
                    ▲                              │ 1. find the product and price   Bitrefill catalogue
                    └────────voice/say─────────────┤ 2. wallet signs in, creates the order
                                                   │ 3. pays the exact amount in USDC on Base (x402)
                                                   └ 4. waits for delivery, shows the code
```

- **Lamp:** [lampOS](https://github.com/autonomous-ai/lampOS), reached from the laptop with `lampos-kit`.
- **Shop:** [Bitrefill](https://www.bitrefill.com), which sells gift cards for crypto. No account is used: the wallet is the identity.
- **Money:** USDC on Base, paid over [x402](https://x402.org). The wallet needs USDC only, no ETH for gas.

## What keeps the spending safe

- The wallet key stays on the laptop, in `.env`. The lamp and the voice model never see it.
- Nothing is bought without a spoken "yes" to a quote that names the item and the price.
- A per-order limit and a per-day limit (`MAX_USD_PER_ORDER`, `MAX_USD_PER_DAY`; 5 and 10 dollars by default).
- The agent pays only if the seller asks for exactly the order's price, in USDC on Base. Anything else is refused before signing.
- The wallet's balance is the hard ceiling. Keep it small.
- Codes are shown on the laptop screen only, never spoken and never written to disk.

## Set up

```sh
~/.local/bin/python3.11 -m venv .venv        # any Python 3.10+
.venv/bin/pip install -r requirements.txt
cp .env.example .env                         # then put the agent wallet's key in it
.venv/bin/python -m buyer doctor
```

`doctor` checks the wallet, its balance, the shop and the lamp, and says what is missing.

**Fund the wallet:** send 3 to 5 USDC **on Base** to the address `doctor` prints. One coffee is about 2.26.

## Demo

Three ways to run it, from most to least hardware.

**1. With a real lamp**

```sh
export LAMP=lamp-xxxx.local                  # the name on the lamp's label
.venv/bin/lm doctor                          # must pass first
.venv/bin/python -m buyer lamp
```

Say "Hey Lamp, order me a coffee", then "yes".

**2. With the simulated lamp** (no hardware; lines are typed instead of spoken)

```sh
.venv/bin/lm sim                             # terminal 1; it prints an `export LAMP=...` line
export LAMP=127.0.0.1:<port>                 # terminal 2 and 3: as printed
.venv/bin/python -m buyer lamp               # terminal 2
.venv/bin/lm pub voice/heard '{"text":"order me a coffee","finished":true}'   # terminal 3
.venv/bin/lm pub voice/heard '{"text":"yes","finished":true}'
```

**3. With no lamp at all** (keyboard in, screen out)

```sh
.venv/bin/python -m buyer lamp --console
```

Type `order me a coffee`, then `yes`.

Add `--dry-run` to any of them to rehearse: the order is created at the real price and left unpaid.
Add `--no-confirm` to buy without a spoken "yes"; the spending limits still hold.

### Rehearse end to end with no real money: `--testnet`

```sh
.venv/bin/python -m buyer lamp --testnet           # or: buy coffee --testnet
```

Bitrefill takes only real USDC, so a real order can't be paid on a test network. In this mode:

1. the order is created with Bitrefill at the real price, and **left unpaid**;
2. the payment step runs for real on **Base Sepolia**: the same signing code pays 0.01 test USDC
   to the public x402 test merchant (`x402.org/protected`), and the transaction lands on the test chain;
3. every step shows on the status page, marked "Testnet rehearsal", with a link to the transaction.

No code is issued and no real money moves. The wallet needs test USDC on Base Sepolia, free from
https://faucet.circle.com. The same address is used on both networks.

## The tip

The agent can send a small tip after every purchase it makes, to a wallet you name in `.env`:

```
TIP_ADDRESS=0x...        # who receives it; with none set, there is no tip
TIP_NAME=name.eth        # how the lamp says it, and the ENS name `doctor` re-checks
TIP_USDC=0.10
```

It goes out on the same network as the payment: real USDC on Base after a real order, test USDC on
Base Sepolia after a `--testnet` rehearsal. A dry run pays nothing, so it tips nothing. Nobody's
address is built into the code.

- The quote says the tip aloud ("…plus a 10 cent tip to name dot eth"), so a "yes" covers it.
- The tip counts towards the per-order and per-day limits and shows as its own step on the status page.
- If the tip can't be sent, the order still stands and the reason is reported.
- The address is pinned in settings. `doctor` looks the name up again and warns if it now points elsewhere.
- With ETH for gas in the wallet it is an ordinary USDC transfer; without, the wallet signs a one-time
  authorization for exactly that amount to exactly that address and a public x402 facilitator submits it.

Change it with `TIP_USDC`, `TIP_NAME` and `TIP_ADDRESS` in `.env`; `TIP_USDC=0` turns it off.

Two ways to try the real tip without buying anything:

```sh
.venv/bin/python -m buyer tip --mainnet              # one real 0.10 USDC tip by itself; asks first
.venv/bin/python -m buyer lamp --testnet --real-tip  # rehearsal payment in test USDC, tip in REAL USDC
```

`--real-tip` is the one thing in a `--testnet` run that costs money, and the quote, the terminal
and the status page all say so. `tip --testnet` sends the tip in test USDC instead.

## The coffee cooldown

After a coffee goes through, the lamp won't order another for a while (3 hours by default). Ask
too soon and it answers with one of a few lines, each saying how long is left, such as: "You've had
too much caffeine today. Ask me again in 2 hours and 40 minutes."

- It applies to coffee only (Luckin, Starbucks, Tim Hortons). Tea and everything else are never held back.
- A delivered real order starts it, and so does a `--testnet` rehearsal, so it can be shown without
  spending. A dry run or an order the shop failed to deliver does not.
- The refusal comes before a price is looked up, so nothing is ordered or paid.
- `COFFEE_COOLDOWN_MINUTES` in `.env` sets the wait; `0` turns it off.
- `python -m buyer cooldown` shows where it stands, and `python -m buyer cooldown --reset` clears it.

## Where the wallet's key lives

By default the agent wallet's private key is a line in `.env` (`WALLET_BACKEND=local`). With
`WALLET_BACKEND=cdp` the wallet is a **Coinbase server wallet**: Coinbase holds the key, and this
program asks it for each signature. No private key exists on this computer.

```sh
# in .env
WALLET_BACKEND=cdp
CDP_API_KEY_ID=...
CDP_API_KEY_SECRET=...
CDP_WALLET_SECRET=...
```

Create the API key and the Wallet Secret at https://portal.cdp.coinbase.com, install the SDK
(`pip install -r requirements.txt`), then run `python -m buyer doctor`.

- **It is a new wallet with a new address.** `doctor` prints it. Fund that address with USDC on Base;
  money in the old `.env` wallet does not move by itself, and orders made by the old wallet can only
  be looked up with the old key.
- **On testnet it funds itself.** A `--testnet` run asks Coinbase's faucet for test USDC when short.
- **Coinbase's x402 facilitator is tried first** for gasless transfers, before the public ones.
- Everything else is unchanged: the same commands, limits, confirmations and records.

The wallet signs through one seam in `buyer/wallet.py` (`account()`), which takes either a key or a
signer, so nothing else in the code knows which backend is in use. Coinbase-side spending policies
are not set up: this program signs through the SDK's hash-signing adapter, which a policy can't see
into, so the limits remain the ones enforced here.

## Paying a person

The agent can also send USDC straight to someone: **"Hey Lamp, send 2 USDC to Rahul."**

1. **Save the person first**, on the status page under **People** (or `python -m buyer people add Rahul rahul.eth`).
   Give the name you will say and their ENS name. The wallet that ENS name points to is looked up and
   shown, so you can check it; it is saved with the person.
2. **Ask by name.** The name is matched loosely, so "Rahul", "Rahool" or "rahul sharma" all find
   "Rahul Sharma". Only saved people can be paid: an unsaved ENS name or a bare wallet address is refused.
3. **The lamp reads it back**: the amount, the person, their ENS name and the last four characters of
   the wallet. Nothing moves until you say "yes".

**Tipping a person.** "Hey Lamp, send a tip to Captain" (or "tip Captain", "send Captain a tip") sends
a fixed 0.10 USDC to that saved person: the same payment, with the same read-back and "yes". Say an
amount and it uses yours instead: "tip Captain 1 dollar". `PERSON_TIP_USDC` in `.env` changes the 0.10.

```sh
.venv/bin/python -m buyer send Captain --tip        # the fixed tip, typed
.venv/bin/python -m buyer send Rahul 2              # typed; asks before sending
.venv/bin/python -m buyer send Rahul 2 --dry-run    # look them up, send nothing
.venv/bin/python -m buyer send Rahul 2 --testnet    # test USDC on Base Sepolia
.venv/bin/python -m buyer people                     # who is saved
```

- The same limits apply as for a purchase (per payment and per day). No tip is added: a payment to a
  person is exactly the amount you asked for. The tip applies to shop purchases only.
- **Saved people only.** Someone who isn't saved is refused, and the lamp says to add them under People.
- **The ENS name is checked again at every payment.** The money goes only if the name still points to
  the wallet shown when the person was saved. If it points elsewhere, or can't be checked right then,
  nothing is sent.
- **Never on a guess.** If what was heard fits two saved people about equally, the lamp asks for the full name.
- **Always asks first.** Every payment to a person waits for a "yes", spoken or typed. There is no flag
  to skip it: `--no-confirm` applies to purchases only, and `send` has no `--yes`.
- Only the People page on this computer can add or remove people: other web pages can't.
- Mainnet payments are kept on the All orders page with their transaction link. ENS names on other
  chains (such as `name.base.eth`) are not supported yet.

## What the lamp reacts to

The lamp hears everything said near it, and almost none of it is for this program. A heard line is
acted on, printed in the terminal and put on the status page **only when it is a request with a
keyword in it**:

- an order for something on the menu: "order me a **coffee**", "buy me a **tea**" (the words in `ALIASES`);
- a payment: "**send** 2 USDC to Rahul", "send a **tip** to Captain", "**tip** Virgin";
- an order for a few things it knows it can't buy ("coke", "cola"), which it answers by saying so;
- "yes" or "no", while it is waiting for an answer to its own question.

Everything else, such as small talk, a sentence that happens to contain "coffee", or "order me a
sandwich", gets no reply, no line in the terminal and no entry on the status page. To see every line
the lamp hears while troubleshooting, start it with `--show-all-heard`.

## The status page

`python -m buyer lamp` prints a `Status page:` address (http://127.0.0.1:8842, or the next free
port). Open it in a browser and put it on the projector. It updates every second and shows:

- the words the lamp heard, and the item and price it found
- each step with its time: heard, priced, yes, order created, paid in USDC, code delivered
- the agent wallet's live USDC balance, with a link to it on the public chain (Basescan)
- the spending limits and what was spent today
- where the order is for, and the orders before this one

**Invoices and the record of every order.** The live page shows the current order's invoice: its
Bitrefill invoice ID, what was invoiced and paid, the paying and receiving addresses, the tip, the
real money spent, and how delivery ended, with links to the payment and the tip on the public chain.
The **All orders** link (`/orders`) lists every mainnet order, each with the same invoice, and
asks the shop again about paid orders that haven't been delivered. Only orders paid for with real
USDC are kept: dry runs and testnet rehearsals show on the live page while they run, and are not recorded.

The record is kept in `data/orders.json` (git-ignored, readable only by you, never a code), so it
is there after a restart. From the terminal: `python -m buyer orders`, or `orders --refresh` to ask
the shop again. There is no courier-style tracking link: the product is a gift code, and Bitrefill
has no public tracking page for wallet orders that I could find, so "tracking" here means the
invoice's status at the shop plus the two transactions on the public chain.

For each mainnet order, what Bitrefill returned is also kept as a file, `data/invoices/<invoice id>.json`:
the invoice as created, the payment answer, and the latest status with the shop's own reason when a
delivery fails. Codes in it are masked. The invoice block links to it ("Shop's invoice · open").

`ORDER_CONTACT_NAME` and `ORDER_CONTACT_PHONE` in `.env` say who the order is for. They are stored
with the order on this computer and never sent to Bitrefill, whose gift-code orders take no name,
phone or address. The page shows the name and only the last four digits of the number.

A code is never shown whole on the page: only its last four characters. The full code is printed
in the terminal. `python -m buyer dashboard` serves the page alone, for orders made with `buy`.

The lamp on the page is the lamp's own 3D model (`lamp.glb`, read from the installed `lampos-kit`),
drawn by Google's `<model-viewer>` 4.0.0 (Apache-2.0), bundled in `buyer/static/` so the page
works with no internet. Its glow follows the order: grey idle, violet working, green done, red failed.

## The wake word, and the hook on the lamp

The lamp's wake word is **"Hey Lamp"**. Two things make a spoken order reach this program:

1. **`voice/heard`.** Everything the lamp hears is published on its bus. `python -m buyer lamp`
   listens there, so "Hey Lamp, order me a coffee" starts an order with nothing installed on the lamp.
2. **The `order-coffee` skill** in `skills/`. Without it, the lamp's own assistant also answers
   the request and may say it can't order things. Pushed to the lamp, the skill gives the assistant
   a function for "order me a coffee": it glows purple and says it's on it, then stays out of the way.

```sh
cd skills
../.venv/bin/lm skill check order-coffee     # the lamp checks it; nothing is installed
../.venv/bin/lm skill push order-coffee
../.venv/bin/lm skill rm order-coffee        # to take it off again
```

Skills run only on a real lamp (with Connect SDK on), not on `lm sim`, so this skill is written
to the published format but has not been checked by a lamp yet.

## Where orders are for

The default place is **pLeace Loft**, C3-101B, North Zone, OCT-LOFT Creative Culture Park,
Wenchang Street, Nanshan, Shenzhen (深圳市南山区华侨城创意文化园北区C3栋101B), at 22.54302, 113.98765.
Change it with `ORDER_PLACE_*` in `.env`.

A gift code has no delivery address, so the place does not change what is bought. It is shown on
the status page, and with a Luckin token it finds the nearest Luckin store: put a token from
https://open.lkcoffee.com/mcp (mainland phone login) in `.env` as `LUCKIN_MCP_TOKEN`. That lookup
is written from Luckin's published tool docs and has not been run against their server yet.

### Other commands

```sh
.venv/bin/python -m buyer quote "milk tea"      # price only
.venv/bin/python -m buyer buy coffee            # buy from the terminal; asks before paying
.venv/bin/python -m buyer buy coffee --dry-run  # create the order, don't pay
.venv/bin/python -m buyer status <order id>     # look an order up again, with its code
.venv/bin/python -m buyer orders                # what this machine has ordered and spent
.venv/bin/python -m unittest discover -s tests  # offline tests
```

## What it can order

Set by `ALIASES` in `buyer/orders.py`, for the catalogue in `ORDER_COUNTRY` (China by default):
coffee (Luckin), milk tea (Heytea), and anything else in Bitrefill's catalogue under the limit.
It buys **gift codes**, not deliveries: the Luckin code is redeemed in the Luckin Coffee app
under "My" → "Redeem Coupons". It cannot order a Diet Coke; it says so and offers what it can.

## What is proven, and what is not

Checked against Bitrefill's live service on 5 December 2026:

| Step | State |
|---|---|
| Catalogue search and prices | Works |
| Wallet sign-in | Works |
| Order creation at the real price | Works (unpaid test orders) |
| Payment request equals the order's price, in USDC on Base | Works |
| Spending limits and refusals | Works (offline tests) |
| Voice flow: hear, quote, yes/no, report | Works on the simulated lamp |
| Status page, live through an order | Works on the simulated lamp (dry run) |
| The tip, on testnet | Works: 0.10 test USDC reached the tip address on Base Sepolia |
| The tip, on mainnet | Simulated only (the transfer would succeed); not yet sent |
| The wallet's payment signing, settled on-chain | Works on Base Sepolia testnet (0.01 test USDC to the x402 test merchant) |
| The `order-coffee` skill on a lamp | Not yet checked by a lamp |
| Nearest Luckin store lookup | Not yet run (needs a Luckin token) |
| **The payment itself, delivery, and the code** | **Not yet run: the wallet has never held funds** |
| **A real lamp** | **Not yet tried** |

Two things to know before a real lamp is used: the lamp's own assistant also hears "order me a
coffee" and may answer over this program, and `voice/heard` needs the lamp's Connect SDK turned on.

Digital codes are not refundable once delivered. Bitrefill refunds orders that fail to deliver.
