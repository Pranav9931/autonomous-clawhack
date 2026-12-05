"""The status page: one local web page that shows the order in hand, live.

    python -m buyer dashboard        # then open the address it prints

It reads .cache/state.json (written by events.py) and the wallet's balance from
Base. It listens on this computer only, and never shows a whole code. The lamp
on the page is the kit's own 3D model, drawn by the bundled model-viewer library.
"""
from __future__ import annotations

import importlib.util
import json
import re
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import config, contacts, events, luckin, orders, wallet

PORT = 8842
TOKEN = secrets.token_urlsafe(24)   # the People page must present this to change who can be paid
STATIC = Path(__file__).parent / "static"
_cache: dict[str, tuple[float, object]] = {}


def _cached(key: str, seconds: float, make):
    at, value = _cache.get(key, (0.0, None))
    if time.time() - at > seconds:
        try:
            value = make()
        except Exception as error:  # the page still shows the rest
            value = {"error": str(error)[:160]}
        _cache[key] = (time.time(), value)
    return value


def _number(value) -> float | None:
    return value if isinstance(value, (int, float)) else None


def snapshot(cfg: config.Config) -> dict:
    state = events.load()
    owner = wallet.address(cfg.wallet_key) if cfg.wallet_key else None
    balance = _cached("balance", 6, lambda: wallet.usdc_balance(owner)) if owner else None
    test_balance = _cached("test_balance", 10, lambda: wallet.usdc_balance(owner, wallet.BASE_SEPOLIA)) if owner else None
    stores = None
    if cfg.luckin_token:
        stores = _cached("stores", 600, lambda: [vars(s) for s in luckin.nearest_stores(cfg)])
    return {
        "now": time.time(),
        "steps": _steps(events.STEPS, cfg),
        "payment_steps": _steps(events.PAYMENT_STEPS, cfg),
        "order": state.get("order"),
        "history": [o for o in events.all_orders()   # mainnet orders only, from the permanent record
                    if o.get("uid") != (state.get("order") or {}).get("uid")][:4],
        "wallet": {"address": owner, "balance": _number(balance), "test_balance": _number(test_balance),
                   "explorer": f"{wallet.BASE.explorer}/address/{owner}#tokentxns" if owner else None,
                   "test_explorer": f"{wallet.BASE_SEPOLIA.explorer}/address/{owner}#tokentxns" if owner else None},
        "limits": {"per_order": cfg.max_usd_per_order, "per_day": cfg.max_usd_per_day,
                   "spent_today": orders.spent_today()},
        "place": {**vars(cfg.place), "contact_name": cfg.contact_name,
                  "contact_phone": _masked_phone(cfg.contact_phone)},
        "stores": stores if isinstance(stores, list) else None,
    }


def _steps(steps, cfg: config.Config) -> list[dict]:
    return [{"key": key, "label": f"Tipped {cfg.tip_name}" if key == "tipped" else label}
            for key, label in steps if key != "tipped" or cfg.tip_usdc > 0]


def _masked_phone(phone: str | None) -> str | None:
    """A phone number as an audience may see it: its last four digits."""
    if not phone:
        return None
    digits = [c for c in phone if c.isdigit()]
    return ("+" if phone.strip().startswith("+") else "") + "•" * max(0, len(digits) - 4) + "".join(digits[-4:])


def order_list(cfg: config.Config) -> dict:
    """Every kept order, newest first. Paid orders the shop hasn't finished are asked about again, gently."""
    records = events.all_orders()
    asked = 0
    for order in records:
        unfinished = order.get("paid_real") and order.get("status") in ("working", "failed")
        if unfinished and asked < 3 and time.time() - (order.get("checked") or 0) > 120:
            asked += 1
            try:
                orders.refresh(order["uid"], cfg)
            except Exception:   # the list still shows what is on record
                pass
    if asked:
        records = events.all_orders()
    real = sum((o.get("paid_usdc") or 0) for o in records if o.get("paid_real")) \
        + sum((o.get("tip_usdc") or 0) for o in records if o.get("tip_real"))
    return {"now": time.time(), "orders": records, "steps": _steps(events.STEPS, cfg),
            "payment_steps": _steps(events.PAYMENT_STEPS, cfg),
            "totals": {"orders": len(records), "real_usdc": round(real, 2),
                       "delivered": sum(o.get("delivery_status") == "all_delivered" for o in records),
                       "failed": sum(o.get("status") == "failed" for o in records)},
            "support": "https://help.bitrefill.com"}


def _lamp_model() -> Path | None:
    """The lamp's 3D model, as shipped inside the installed kit."""
    spec = importlib.util.find_spec("lamp")
    if spec and spec.submodule_search_locations:
        model = Path(list(spec.submodule_search_locations)[0]) / "mirror" / "lamp.glb"
        if model.exists():
            return model
    return None


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Lamp · order status</title>
<script type="module" src="model-viewer.min.js"></script>
<style>
  :root {
    --page:#f4f5f7; --card:#ffffff; --ink:#15171a; --soft:#6f747c; --faint:#a4a9b1; --line:#eceef1;
    --ok:#178a55; --go:#5a45d6; --bad:#c2372f; --idle:#c9cdd3;
    --shadow: 0 1px 2px rgba(17,24,39,.04), 0 6px 16px rgba(17,24,39,.05), 0 24px 48px rgba(17,24,39,.07);
    --shadow-sm: 0 1px 2px rgba(17,24,39,.05), 0 4px 12px rgba(17,24,39,.05);
  }
  * { box-sizing:border-box; }
  html { font-size: clamp(13px, min(1.05vw, 1.5vh), 21px); }  /* sized so the whole page fits one 16:9 screen */
  body { margin:0; min-height:100vh; color:var(--ink); background: radial-gradient(120% 80% at 50% 0%, #ffffff 0%, var(--page) 60%);
         font-family: ui-sans-serif, system-ui, -apple-system, "Segoe UI", "Helvetica Neue", sans-serif; -webkit-font-smoothing:antialiased; }
  main { max-width: 92rem; margin:0 auto; padding: 1.6rem 2rem 2rem; display:grid; gap:1.4rem;
         grid-template-columns: minmax(0, 5fr) minmax(0, 7fr); }
  header { grid-column:1/-1; display:flex; align-items:center; justify-content:space-between; gap:1rem; flex-wrap:wrap; }
  .brand { display:flex; align-items:center; gap:.7rem; font-weight:650; font-size:1.15rem; letter-spacing:-.01em; }
  .brand i { width:.7rem; height:.7rem; border-radius:50%; background:var(--idle); box-shadow:0 0 0 .3rem rgba(201,205,211,.25); transition: all .4s; }
  body[data-tone=go] .brand i { background:var(--go); box-shadow:0 0 0 .3rem rgba(90,69,214,.16); }
  body[data-tone=ok] .brand i { background:var(--ok); box-shadow:0 0 0 .3rem rgba(23,138,85,.16); }
  body[data-tone=bad] .brand i { background:var(--bad); box-shadow:0 0 0 .3rem rgba(194,55,47,.14); }
  .top { display:flex; align-items:center; gap:.7rem; color:var(--soft); font-size:.9rem; font-variant-numeric:tabular-nums; }
  .chip { display:inline-flex; align-items:center; gap:.4rem; padding:.3rem .8rem; border-radius:99px; background:var(--card);
          box-shadow:var(--shadow-sm); font-size:.8rem; font-weight:600; color:var(--soft); white-space:nowrap; }
  .chip.testnet { color:#8a5a00; background:#fff7e0; } .chip.real { color:var(--ok); background:#eaf7f0; } .chip.dry_run { color:var(--soft); }
  .card { background:var(--card); border-radius:1.5rem; box-shadow:var(--shadow); padding:1.6rem 1.8rem; min-width:0; }
  h2 { margin:0 0 .9rem; font-size:.72rem; font-weight:650; letter-spacing:.1em; text-transform:uppercase; color:var(--faint); }

  /* the lamp */
  .hero { position:relative; display:flex; flex-direction:column; padding:0; overflow:hidden; min-height: 30rem; }
  .stage { position:relative; flex:1; min-height: 22rem; background: linear-gradient(180deg, #e9ebef 0%, #f3f4f6 55%, #ffffff 100%); }
  .halo { position:absolute; left:50%; top:54%; width:72%; aspect-ratio:1; transform:translate(-50%,-50%); border-radius:50%;
          background: radial-gradient(circle, rgba(201,205,211,.55) 0%, rgba(201,205,211,.18) 42%, rgba(255,255,255,0) 68%); transition: background .6s; }
  body[data-tone=go] .halo { background: radial-gradient(circle, rgba(90,69,214,.30) 0%, rgba(90,69,214,.10) 42%, rgba(255,255,255,0) 68%); animation: breathe 2.6s ease-in-out infinite; }
  body[data-tone=ok] .halo { background: radial-gradient(circle, rgba(23,138,85,.30) 0%, rgba(23,138,85,.10) 42%, rgba(255,255,255,0) 68%); }
  body[data-tone=bad] .halo { background: radial-gradient(circle, rgba(194,55,47,.24) 0%, rgba(194,55,47,.08) 42%, rgba(255,255,255,0) 68%); }
  @keyframes breathe { 50% { transform:translate(-50%,-50%) scale(1.08); opacity:.75; } }
  model-viewer { position:absolute; inset:0; width:100%; height:100%; background:transparent; --poster-color:transparent; --progress-bar-color:transparent; }
  .floor { display:none; }
  .saying { padding:1.3rem 1.8rem 1.6rem; border-top:1px solid var(--line); }
  .state { font-size:1.55rem; font-weight:650; letter-spacing:-.02em; line-height:1.15; }
  .sub { color:var(--soft); margin-top:.35rem; font-size:.95rem; min-height:1.3em; }

  /* the order */
  .heard { font-size:1.7rem; line-height:1.25; letter-spacing:-.02em; font-weight:560; margin:0; }
  .heard::before { content:"“"; color:var(--faint); } .heard::after { content:"”"; color:var(--faint); }
  .item { display:flex; align-items:baseline; justify-content:space-between; gap:1rem; margin-top:1.3rem; padding:1rem 1.2rem;
          border-radius:1rem; background:var(--page); }
  .item b { font-size:1.2rem; font-weight:650; } .item span { color:var(--soft); }
  .price { font-size:1.6rem; font-weight:700; letter-spacing:-.02em; font-variant-numeric:tabular-nums; white-space:nowrap; }
  ol { list-style:none; margin:1.4rem 0 0; padding:0; position:relative; }
  li { position:relative; display:grid; grid-template-columns:1.5rem 1fr auto; gap:.9rem; padding:.55rem 0; align-items:start; }
  li::before { content:""; position:absolute; left:.72rem; top:1.75rem; bottom:-.55rem; width:2px; background:var(--line); border-radius:2px; }
  li:last-child::before { display:none; } li.done::before { background: var(--ok); opacity:.35; }
  .dot { width:1.5rem; height:1.5rem; border-radius:50%; background:var(--card); border:2px solid var(--idle); display:grid; place-items:center; z-index:1; }
  li.done .dot { background:var(--ok); border-color:var(--ok); }
  li.done .dot::after { content:""; width:.42rem; height:.72rem; border:solid #fff; border-width:0 .16rem .16rem 0; transform: translateY(-.06rem) rotate(45deg); }
  li.now .dot { border-color:var(--go); box-shadow:0 0 0 .3rem rgba(90,69,214,.14); }
  li.now .dot::after { content:""; width:.55rem; height:.55rem; border-radius:50%; background:var(--go); animation: blink 1.1s ease-in-out infinite; }
  @keyframes blink { 50% { opacity:.25; } }
  li.wait { color:var(--faint); } li.now .label { font-weight:650; }
  .label { line-height:1.5rem; } .detail { color:var(--soft); font-size:.88rem; margin-top:.1rem; overflow-wrap:anywhere; }
  .when { color:var(--faint); font-size:.82rem; font-variant-numeric:tabular-nums; line-height:1.5rem; }
  .msg { margin-top:1.1rem; padding:.85rem 1.1rem; border-radius:1rem; background:var(--page); color:var(--soft); font-size:.92rem; }
  .link { display:inline-flex; margin-top:1rem; font-weight:600; font-size:.92rem; color:var(--ink); text-decoration:none; border-bottom:1.5px solid var(--idle); }
  .empty { color:var(--soft); font-size:1.15rem; padding:2.5rem 0; }
  a.chip { text-decoration:none; color:var(--ink); }
  .inv { margin-top:1.1rem; border-top:1px solid var(--line); padding-top:.9rem; }
  .inv h3 { margin:0 0 .6rem; font-size:.72rem; font-weight:650; letter-spacing:.1em; text-transform:uppercase; color:var(--faint); }
  .inv dl { margin:0; display:grid; grid-template-columns: repeat(3, minmax(0,1fr)); gap:.7rem 1.2rem; }
  .inv dt { font-size:.72rem; color:var(--faint); margin-bottom:.1rem; } .inv dd { margin:0; font-size:.88rem; overflow-wrap:anywhere; }
  .inv dd.id { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size:.74rem; }
  .inv dd a { color:var(--ink); font-weight:600; text-decoration:none; border-bottom:1.5px solid var(--idle); white-space:nowrap; }
  .inv dd.bad { color:var(--bad); } .inv dd.ok { color:var(--ok); }

  /* the row below */
  .row4 { grid-column:1/-1; display:grid; gap:1.4rem; grid-template-columns: repeat(4, minmax(0,1fr)); }
  .row4 .card { padding:1.3rem 1.5rem; border-radius:1.25rem; box-shadow:var(--shadow-sm); }
  .big { font-size:2.1rem; font-weight:700; letter-spacing:-.03em; line-height:1; font-variant-numeric:tabular-nums; }
  .big small { font-size:.85rem; font-weight:600; color:var(--soft); letter-spacing:0; margin-left:.35rem; }
  .mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size:.66rem; letter-spacing:-.01em; color:var(--soft); overflow-wrap:anywhere; margin:.7rem 0 0; }
  .kv { display:flex; justify-content:space-between; gap:.8rem; padding:.28rem 0; font-size:.92rem; } .kv span:first-child { color:var(--soft); }
  .kv span:last-child { font-variant-numeric:tabular-nums; font-weight:600; text-align:right; }
  .bar { height:.4rem; border-radius:99px; background:var(--line); margin-top:.7rem; overflow:hidden; } .bar i { display:block; height:100%; border-radius:99px; background:var(--ink); transition: width .5s; }
  .small { color:var(--soft); font-size:.86rem; line-height:1.45; } .small a { color:inherit; }
  @media (max-width: 70rem) { main { grid-template-columns:1fr; } .row4 { grid-template-columns: repeat(2, minmax(0,1fr)); } }
  @media (prefers-reduced-motion: reduce) { .halo, li.now .dot::after { animation:none !important; } }
</style></head>
<body data-tone="idle"><main>
  <header>
    <div class="brand"><i></i>Lamp · order status</div>
    <div class="top"><span class="chip" id="mode" hidden></span><span class="chip" id="where"></span><a class="chip" href="people">People →</a><a class="chip" href="orders">All orders →</a><span id="clock"></span></div>
  </header>

  <section class="card hero" aria-label="The lamp">
    <div class="stage">
      <div class="halo"></div><div class="floor"></div>
      <model-viewer id="lamp" src="lamp.glb" alt="The Autonomous lamp" camera-controls disable-zoom disable-pan auto-rotate
        auto-rotate-delay="0" rotation-per-second="14deg" interaction-prompt="none" camera-orbit="40deg 74deg auto"
        environment-image="neutral" tone-mapping="neutral" exposure="0.62" shadow-intensity="1.25" shadow-softness="0.85"
        field-of-view="30deg" loading="eager"></model-viewer>
    </div>
    <div class="saying"><div class="state" id="state">Listening</div><div class="sub" id="sub">Say “Hey Lamp, order me a coffee”.</div></div>
  </section>

  <section class="card" id="order" aria-live="polite"><h2>Current order</h2><div class="empty">No order yet.</div></section>

  <div class="row4">
    <section class="card"><h2>Agent wallet</h2><div class="big" id="balance">–<small>USDC</small></div>
      <div class="kv" style="margin-top:.8rem"><span>On Base</span><span><a class="small" id="explorer" target="_blank" rel="noopener">public chain ↗</a></span></div>
      <div class="kv" id="testrow" hidden><span>Testnet</span><span id="testbal"></span></div>
      <p class="mono" id="address"></p></section>
    <section class="card"><h2>Spending limits</h2><div id="limits"></div><div class="bar"><i id="spentbar" style="width:0"></i></div></section>
    <section class="card"><h2>Ordering for</h2><div id="place"></div></section>
    <section class="card"><h2>Earlier orders</h2><div id="history" class="small">None yet.</div></section>
  </div>
</main>
<script>
__COMMON__
const $ = (id) => document.getElementById(id);
const kv = (a, b) => { const r = el('div', 'kv'); r.append(el('span', '', a), el('span', '', b)); return r; };
const STATUS = {working:'In progress', done:'Done', failed:'Failed', cancelled:'Cancelled', dry_run:'Dry run'};
const MODES = {testnet:'Testnet rehearsal · no real money', dry_run:'Dry run · nothing paid', real:'Real USDC on Base'};
const NEXT = {heard:['Finding it', 'Looking up the item and its price.'], quoted:['Waiting for your yes', 'Say “yes” to buy, or “no” to cancel.'],
  confirmed:['Creating the order', 'Asking the shop for a price-locked order.'], created:['Paying in USDC', 'Signing a payment from the agent’s own wallet.'],
  paid:['Sending the tip', 'Payment sent. Now the tip.'], tipped:['Waiting for the code', 'Paid and tipped. The shop is delivering.'],
  tip_failed:['Waiting for the code', 'Payment sent. The shop is delivering.']};
const PNEXT = {heard:['Finding them', 'Looking up who that is.'], resolved:['Waiting for your yes', 'Say “yes” to send, or “no” to cancel.'],
  confirmed:['Sending', 'Signing a payment from the agent’s own wallet.'], sent:['Finishing', '']};
function lampState(o) {
  if (!o) return ['idle', 'Listening', 'Say “Hey Lamp, order me a tea”, or “send 2 USDC to …”.'];
  if (o.kind === 'payment') {
    if (o.status === 'done') return ['ok', 'Sent', o.mode === 'testnet' ? 'Sent in test USDC. No real money moved.' : 'The payment is on the public chain.'];
    if (o.status === 'dry_run') return ['idle', 'Dry run complete', 'Nothing was sent.'];
    if (o.status === 'cancelled') return ['idle', 'Cancelled', 'Nothing was sent.'];
    if (o.status === 'failed') return ['bad', 'That didn’t go through', 'Nothing more will be sent.'];
    let at = 'heard'; for (const k of ['heard','resolved','confirmed','sent']) if (o.steps[k]) at = k;
    return ['go', ...PNEXT[at]];
  }
  if (o.status === 'done') return ['ok', o.mode === 'testnet' ? 'Test run complete' : 'Done', o.mode === 'testnet' ? (o.real_tip ? 'Paid in test USDC. The tip was real USDC.' : 'Paid in test USDC. No real money moved.') : 'Paid, and the code is on the laptop.'];
  if (o.status === 'dry_run') return ['idle', 'Dry run complete', 'The order was created and left unpaid.'];
  if (o.status === 'cancelled') return ['idle', 'Cancelled', 'Nothing was spent.'];
  if (o.status === 'failed') return ['bad', 'That didn’t go through', 'Nothing more will be spent on it.'];
  let last = 'heard'; for (const k of ['heard','quoted','confirmed','created','paid','tip_failed','tipped']) if (o.steps[k]) last = k;
  return ['go', ...NEXT[last]];
}
function renderOrder(s) {
  const box = $('order'); box.replaceChildren(el('h2', '', 'Current order'));
  const o = s.order;
  if (!o) { box.append(el('div', 'empty', 'No order yet. The steps will appear here as the lamp works.')); return; }
  box.append(el('p', 'heard', o.heard));
  if (o.item) { const it = el('div', 'item'); const left = el('div'); left.append(el('b', '', o.item), el('span', '', o.face_value ? '  ·  ' + o.face_value + ' card' : ''));
    it.append(left, el('div', 'price', o.price_usd != null ? money(o.price_usd) : '')); box.append(it); }
  const list = el('ol'); let open = o.status === 'working';
  for (const st of (o.kind === 'payment' ? s.payment_steps : s.steps)) {
    if (st.key === 'tipped' && o.no_tip) continue;
    const got = o.steps[st.key]; const li = el('li', got ? 'done' : (open ? 'now' : 'wait')); if (!got) open = false;
    const mid = el('div'); mid.append(el('div', 'label', st.label)); if (got && got.detail && st.key !== 'heard') mid.append(el('div', 'detail', got.detail));
    li.append(el('span', 'dot'), mid, el('span', 'when', got ? clock(got.at) : '')); list.append(li);
  }
  box.append(list);
  if (o.transaction_url && LINK.test(o.transaction_url)) {
    const a = el('a', 'link', 'See the payment on the public chain ↗'); a.href = o.transaction_url; a.target = '_blank'; a.rel = 'noopener'; box.append(a); }
  if (o.tip_url && LINK.test(o.tip_url)) { const a = el('a', 'link', 'See the tip on the public chain ↗'); a.href = o.tip_url; a.target = '_blank'; a.rel = 'noopener'; a.style.marginLeft = '1.4rem'; box.append(a); }
  if (o.message) box.append(el('div', 'msg', o.message));
  const inv = invoice(o); if (inv) box.append(inv);
}
function render(s) {
  $('clock').textContent = clock(s.now); $('where').textContent = s.place.name;
  const o = s.order; const [tone, state, sub] = lampState(o);
  document.body.dataset.tone = tone; $('state').textContent = state; $('sub').textContent = sub;
  const lamp = $('lamp'); const speed = tone === 'go' ? '46deg' : '14deg'; if (lamp.getAttribute('rotation-per-second') !== speed) lamp.setAttribute('rotation-per-second', speed);
  const mode = $('mode'); if (o && o.mode && MODES[o.mode]) { mode.hidden = false; mode.className = 'chip ' + o.mode; mode.textContent = o.mode === 'testnet' && o.real_tip ? 'Testnet rehearsal · real tip' : MODES[o.mode]; } else mode.hidden = true;
  renderOrder(s);
  const w = s.wallet; const bal = $('balance'); bal.replaceChildren(document.createTextNode(w.balance != null ? w.balance.toFixed(2) : '–'), el('small', '', 'USDC'));
  $('address').textContent = w.address || 'No wallet key set'; if (w.explorer) $('explorer').href = w.explorer;
  $('testrow').hidden = w.test_balance == null; if (w.test_balance != null) $('testbal').textContent = w.test_balance.toFixed(2) + ' test USDC';
  const L = s.limits; $('limits').replaceChildren(kv('Per order', money(L.per_order)), kv('Per day', money(L.per_day)), kv('Spent today', money(L.spent_today)));
  $('spentbar').style.width = Math.min(100, 100 * L.spent_today / (L.per_day || 1)) + '%';
  const place = [el('div', '', s.place.name), el('div', 'small', s.place.address), el('div', 'small', s.place.address_local)]; place[0].style.fontWeight = 650;
  if (s.place.contact_name) place.push(kv(s.place.contact_name, s.place.contact_phone || ''));
  if (s.stores && s.stores.length) for (const st of s.stores.slice(0, 2)) place.push(kv('Luckin · ' + st.name, st.distance_km.toFixed(2) + ' km'));
  $('place').replaceChildren(...place);
  const h = $('history');
  if (!s.history.length) { h.className = 'small'; h.textContent = 'None yet.'; }
  else { h.className = ''; h.replaceChildren(...s.history.slice(0, 4).map(x => kv(x.item || x.heard, STATUS[x.status] || x.status))); }
}
async function tick() { try { render(await (await fetch('state.json', {cache:'no-store'})).json()); } catch (e) { $('clock').textContent = 'reconnecting…'; } }
tick(); setInterval(tick, 1000);
</script></body></html>
"""

COMMON = r"""
const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
const clock = (t) => new Date(t * 1000).toLocaleTimeString([], {hour:'2-digit', minute:'2-digit', second:'2-digit'});
const stamp = (t) => new Date(t * 1000).toLocaleString([], {month:'short', day:'numeric', hour:'2-digit', minute:'2-digit'});
const money = (n) => '$' + Number(n).toFixed(2);
const short = (a) => a && a.length > 16 ? a.slice(0, 8) + '…' + a.slice(-6) : (a || '');
const LINK = /^https:\/\/(sepolia\.)?basescan\.org\/tx\/0x[0-9a-fA-F]{64}$/;
const DELIVERY = {all_delivered:['Delivered', 'ok'], all_error:['Failed at the shop', 'bad'], partial_delivery:['Partly failed at the shop', 'bad'],
  not_delivered:['Not delivered yet', ''], unknown:['Not known yet', '']};
function linkTo(url, text) { const a = el('a', '', text); a.href = url; a.target = '_blank'; a.rel = 'noopener'; return a; }
function invoice(o) {
  if (!o || !(o.invoice_id || o.tip_usdc || o.kind === 'payment')) return null;
  const rows = [];
  const add = (label, value, cls, link) => { if (value == null || value === '') return; const dd = el('dd', cls || '', value); if (link) dd.append(' ', link); rows.push([label, dd]); };
  if (o.kind === 'payment') {
    add('To', o.recipient ? o.recipient + (o.recipient_ens && o.recipient_ens !== o.recipient ? ' · ' + o.recipient_ens : '') : null);
    add('Their wallet', o.pay_to, 'id');
    if (o.paid_usdc != null) add('Sent', Number(o.paid_usdc).toFixed(2) + (o.paid_real ? ' USDC' : ' test USDC') + (o.network ? ' · ' + o.network : ''), '',
      o.transaction_url && LINK.test(o.transaction_url) ? linkTo(o.transaction_url, 'view ↗') : null);
    else add('Sent', 'Not sent');
    add('From', short(o.payer), 'id');
    if (o.tip_usdc) add('Tip', Number(o.tip_usdc).toFixed(2) + (o.tip_real ? ' USDC' : ' test USDC') + ' to ' + (o.tip_name || short(o.tip_to)), '',
      o.tip_url && LINK.test(o.tip_url) ? linkTo(o.tip_url, 'view ↗') : null);
    add('Real money spent', ((o.paid_real ? Number(o.paid_usdc || 0) : 0) + (o.tip_real ? Number(o.tip_usdc || 0) : 0)).toFixed(2) + ' USDC');
    const pbox = el('div', 'inv'); pbox.append(el('h3', '', 'Payment')); const pdl = el('dl');
    for (const [label, dd] of rows) { const cell = el('div'); cell.append(el('dt', '', label), dd); pdl.append(cell); }
    pbox.append(pdl); return pbox;
  }
  add('Invoice', o.invoice_id, 'id');
  add('Shop', o.shop ? o.shop + (o.shop_orders && o.shop_orders.length ? ' · order ' + o.shop_orders.join(', ') : '') : null);
  add('Item', o.item ? o.item + (o.face_value ? ' · ' + o.face_value : '') : null);
  add('Invoiced', o.invoice_usdc != null ? Number(o.invoice_usdc).toFixed(2) + ' USDC' : null);
  if (o.paid_usdc != null) add('Paid', Number(o.paid_usdc).toFixed(2) + (o.paid_real ? ' USDC' : ' test USDC') + (o.network ? ' · ' + o.network : ''), '',
    o.transaction_url && LINK.test(o.transaction_url) ? linkTo(o.transaction_url, 'view ↗') : null);
  else if (o.invoice_id) add('Paid', 'Not paid');
  add('Paid from', short(o.payer), 'id'); add('Paid to', short(o.pay_to), 'id');
  if (o.tip_usdc) add('Tip', Number(o.tip_usdc).toFixed(2) + (o.tip_real ? ' USDC' : ' test USDC') + ' to ' + (o.tip_name || short(o.tip_to)), '',
    o.tip_url && LINK.test(o.tip_url) ? linkTo(o.tip_url, 'view ↗') : null);
  add('Real money spent', ((o.paid_real ? Number(o.paid_usdc || 0) : 0) + (o.tip_real ? Number(o.tip_usdc || 0) : 0)).toFixed(2) + ' USDC');
  if (o.paid_real) { const d = DELIVERY[o.delivery_status] || [o.delivery_status || 'Checking', '']; add('Delivery', d[0] + (o.problem ? ' — ' + o.problem : ''), d[1]); }
  if (o.paid_real && o.status === 'failed') add('Refund', 'By hand, through the shop’s support. Quote the invoice.', '', linkTo('https://help.bitrefill.com', 'support ↗'));
  if (o.shop_error) add('Shop’s error code', o.shop_error + (o.shop_reasons && o.shop_reasons[0] && o.shop_reasons[0].code != null ? ' · reason ' + o.shop_reasons[0].code : ''), 'id');
  if (o.ordered_for) add('Ordered for', o.ordered_for);
  if (o.invoice_file && /^[0-9a-f-]{36}$/.test(o.invoice_id || '')) add('Shop’s invoice', 'Local copy', '', linkTo('invoices/' + o.invoice_id + '.json', 'open ↗'));
  if (o.checked) add('Shop last asked', stamp(o.checked));
  const box = el('div', 'inv'); box.append(el('h3', '', 'Invoice')); const dl = el('dl');
  for (const [label, dd] of rows) { const cell = el('div'); cell.append(el('dt', '', label), dd); dl.append(cell); }
  box.append(dl); return box;
}
"""

ORDERS_PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Lamp · all orders</title>
<style>__STYLE__
  html { font-size: clamp(14px, 1vw, 18px); }
  main.list { display:block; max-width: 74rem; }
  main.list header { margin-bottom:1.4rem; }
  .totals { display:grid; grid-template-columns: repeat(4, minmax(0,1fr)); gap:1.2rem; margin-bottom:1.4rem; }
  .totals .card { padding:1.1rem 1.4rem; border-radius:1.25rem; box-shadow:var(--shadow-sm); }
  .order { margin-bottom:1.2rem; }
  .ohead { display:flex; justify-content:space-between; align-items:flex-start; gap:1rem; flex-wrap:wrap; }
  .otitle { font-size:1.25rem; font-weight:650; letter-spacing:-.01em; } .osub { color:var(--soft); font-size:.88rem; margin-top:.2rem; }
  .pill { display:inline-block; padding:.25rem .8rem; border-radius:99px; font-size:.78rem; font-weight:650; background:var(--page); color:var(--soft); margin-left:.4rem; }
  .pill.done { color:var(--ok); background:#eaf7f0; } .pill.failed { color:var(--bad); background:#fdeeee; } .pill.working { color:var(--go); background:#efecfd; }
  .trail { display:flex; flex-wrap:wrap; gap:.4rem 1.2rem; margin-top:.9rem; font-size:.84rem; color:var(--soft); }
  .trail b { color:var(--ok); font-weight:700; margin-right:.3rem; }
  @media (max-width: 60rem) { .totals { grid-template-columns: repeat(2, minmax(0,1fr)); } .inv dl { grid-template-columns: repeat(2, minmax(0,1fr)); } }
</style></head>
<body><main class="list">
  <header><div class="brand"><i></i>Lamp · all orders</div>
    <div class="top"><a class="chip" href="./">← Live status</a><a class="chip" href="people">People</a><span id="clock"></span></div></header>
  <div class="totals" id="totals"></div>
  <div id="orders"><div class="card empty">Loading…</div></div>
</main>
<script>
__COMMON__
const $ = (id) => document.getElementById(id);
const STATUS = {working:'In progress', done:'Done', failed:'Failed', cancelled:'Cancelled', dry_run:'Not paid', refunded:'Refunded'};
const MODES = {testnet:'Testnet rehearsal', dry_run:'Dry run', real:'Real USDC'};
function total(label, value) { const c = el('section', 'card'); c.append(el('h2', '', label), el('div', 'big', value)); return c; }
function card(o, steps) {
  const c = el('section', 'card order'); const head = el('div', 'ohead'); const left = el('div');
  left.append(el('div', 'otitle', (o.item || o.heard) + (o.face_value ? ' · ' + o.face_value : '')));
  left.append(el('div', 'osub', (o.time_known === false ? new Date(o.started * 1000).toLocaleDateString([], {month:'short', day:'numeric'}) + ' (time not recorded)' : stamp(o.started)) + ' · heard: “' + o.heard + '”'));
  const right = el('div'); if (o.mode && MODES[o.mode]) right.append(el('span', 'pill', MODES[o.mode] + (o.mode === 'testnet' && (o.real_tip || o.tip_real) ? ' · real tip' : '')));
  right.append(el('span', 'pill ' + o.status, STATUS[o.status] || o.status)); head.append(left, right); c.append(head);
  const trail = el('div', 'trail');
  for (const st of steps) { const got = (o.steps || {})[st.key]; if (!got) continue; const s = el('span'); s.append(el('b', '', '✓'), st.label + (o.time_known === false ? '' : ' ' + clock(got.at))); trail.append(s); }
  c.append(trail);
  if (o.message) c.append(el('div', 'msg', o.message));
  const inv = invoice(o); if (inv) c.append(inv);
  return c;
}
function render(s) {
  $('clock').textContent = clock(s.now);
  $('totals').replaceChildren(total('Orders on record', String(s.totals.orders)), total('Real USDC spent', s.totals.real_usdc.toFixed(2)),
    total('Delivered', String(s.totals.delivered)), total('Failed', String(s.totals.failed)));
  const box = $('orders');
  if (!s.orders.length) { const e = el('div', 'card empty', 'No orders on record yet.'); box.replaceChildren(e); return; }
  box.replaceChildren(...s.orders.map(o => card(o, o.kind === 'payment' ? s.payment_steps : s.steps)));
}
async function tick() { try { render(await (await fetch('orders.json', {cache:'no-store'})).json()); } catch (e) { $('clock').textContent = 'reconnecting…'; } }
tick(); setInterval(tick, 15000);
</script></body></html>
"""

PEOPLE_PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Lamp · people</title>
<style>__STYLE__
  html { font-size: clamp(14px, 1vw, 18px); }
  main.list { display:block; max-width: 62rem; }
  main.list header { margin-bottom:1.4rem; }
  .card + .card { margin-top:1.2rem; }
  form { display:grid; grid-template-columns: 1fr 1.4fr auto; gap:.8rem; align-items:end; }
  label { display:block; font-size:.76rem; color:var(--soft); margin-bottom:.3rem; font-weight:600; }
  input { width:100%; font:inherit; padding:.7rem .9rem; border-radius:.8rem; border:1.5px solid var(--line); background:#fff; color:var(--ink); }
  input:focus-visible { outline:2px solid var(--go); outline-offset:1px; border-color:transparent; }
  button { font:inherit; font-weight:650; padding:.72rem 1.3rem; border-radius:.8rem; border:0; background:var(--ink); color:#fff; cursor:pointer; }
  button.quiet { background:var(--page); color:var(--soft); padding:.4rem .9rem; font-size:.84rem; }
  button:disabled { opacity:.5; cursor:default; }
  .note { margin-top:.9rem; font-size:.9rem; color:var(--soft); min-height:1.3em; } .note.bad { color:var(--bad); } .note.ok { color:var(--ok); }
  .person { display:grid; grid-template-columns: 1fr 1.2fr 1.6fr auto; gap:1rem; align-items:center; padding:.8rem 0; border-top:1px solid var(--line); }
  .person:first-child { border-top:0; } .person b { font-weight:650; }
  .hint { color:var(--soft); font-size:.92rem; line-height:1.5; margin:0 0 1.1rem; }
  @media (max-width: 52rem) { form, .person { grid-template-columns: 1fr; } }
</style></head>
<body><main class="list">
  <header><div class="brand"><i></i>Lamp · people it can pay</div>
    <div class="top"><a class="chip" href="./">← Live status</a><a class="chip" href="orders">All orders</a></div></header>
  <section class="card">
    <h2>Add someone</h2>
    <p class="hint">Give them the name you will say out loud, and their ENS name. The wallet their ENS name points to is looked up
      now and shown below: check it before you rely on it. Then say <b>“Hey Lamp, send 2 USDC to <span id="eg">Rahul</span>”</b>.</p>
    <form id="add">
      <div><label for="name">Name you'll say</label><input id="name" name="name" autocomplete="off" maxlength="40" placeholder="Rahul" required></div>
      <div><label for="ens">ENS name (or wallet address)</label><input id="ens" name="ens" autocomplete="off" spellcheck="false" placeholder="rahul.eth" required></div>
      <button id="go" type="submit">Add</button>
    </form>
    <div class="note" id="note" role="status"></div>
  </section>
  <section class="card"><h2>Saved people</h2><div id="people" class="small">Loading…</div></section>
</main>
<script>
__COMMON__
const $ = (id) => document.getElementById(id);
const TOKEN = "__TOKEN__";
async function post(path, body) {
  const r = await fetch(path, {method:'POST', headers:{'Content-Type':'application/json', 'X-Lamp-Token':TOKEN}, body:JSON.stringify(body)});
  return r.json();
}
function note(text, cls) { const n = $('note'); n.textContent = text; n.className = 'note ' + (cls || ''); }
async function load() {
  const s = await (await fetch('people.json', {cache:'no-store'})).json(); const box = $('people');
  if (!s.people.length) { box.className = 'small'; box.textContent = 'Nobody yet.'; return; }
  box.className = '';
  box.replaceChildren(...s.people.map(p => {
    const row = el('div', 'person'); const rm = el('button', 'quiet', 'Remove'); rm.type = 'button';
    rm.onclick = async () => { rm.disabled = true; const a = await post('people/remove', {name:p.name}); note(a.ok ? 'Removed ' + p.name + '.' : a.error, a.ok ? '' : 'bad'); load(); };
    row.append(el('b', '', p.name), el('span', '', p.ens || 'wallet address'), el('span', 'mono', p.address), rm); row.lastChild.previousSibling.style.margin = 0;
    return row; }));
}
$('name').addEventListener('input', () => { $('eg').textContent = $('name').value.trim() || 'Rahul'; });
$('add').addEventListener('submit', async (e) => {
  e.preventDefault(); $('go').disabled = true; note('Looking up their wallet…');
  try {
    const a = await post('people/add', {name:$('name').value, ens:$('ens').value});
    if (a.ok) { note('Saved ' + a.person.name + ' → ' + a.person.address + '. Check that is their wallet.', 'ok'); $('add').reset(); $('eg').textContent = a.person.name; load(); }
    else note(a.error, 'bad');
  } catch (err) { note('Could not reach the status page’s server.', 'bad'); }
  $('go').disabled = false;
});
load();
</script></body></html>
"""

STYLE = re.search(r"<style>(.*?)</style>", PAGE, re.S).group(1)


def page(name: str) -> str:
    if name == "orders":
        return ORDERS_PAGE.replace("__STYLE__", STYLE).replace("__COMMON__", COMMON)
    if name == "people":
        return PEOPLE_PAGE.replace("__STYLE__", STYLE).replace("__COMMON__", COMMON).replace("__TOKEN__", TOKEN)
    return PAGE.replace("__COMMON__", COMMON)


FILES = {
    "/model-viewer.min.js": (lambda: STATIC / "model-viewer.min.js", "text/javascript; charset=utf-8"),
    "/lamp.glb": (_lamp_model, "model/gltf-binary"),
}


def _handler(cfg: config.Config):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 (http.server's name)
            path = self.path.split("?")[0]
            cache = "no-store"
            if path == "/state.json":
                body, kind = json.dumps(snapshot(cfg), ensure_ascii=False).encode(), "application/json"
            elif path in ("/", "/index.html"):
                body, kind = page("live").encode(), "text/html; charset=utf-8"
            elif path == "/orders":
                body, kind = page("orders").encode(), "text/html; charset=utf-8"
            elif re.fullmatch(r"/invoices/[0-9a-f-]{36}\.json", path):
                file = orders.invoice_file(path.split("/")[-1][:-5])   # the shop's own answer, as kept locally
                if not file.exists():
                    self.send_error(404)
                    return
                body, kind = file.read_bytes(), "application/json; charset=utf-8"
            elif path == "/people":
                body, kind = page("people").encode(), "text/html; charset=utf-8"
            elif path == "/people.json":
                body, kind = json.dumps({"people": contacts.all_contacts()}, ensure_ascii=False).encode(), "application/json"
            elif path == "/orders.json":
                body, kind = json.dumps(order_list(cfg), ensure_ascii=False).encode(), "application/json"
            elif path in FILES:
                find, kind = FILES[path]
                file = find()
                if not file or not file.exists():
                    self.send_error(404)
                    return
                body, cache = file.read_bytes(), "max-age=3600"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):  # noqa: N802
            """Add or remove a person. Only this page, on this computer, may: it must present the run's token."""
            path = self.path.split("?")[0]
            host = (self.headers.get("Host") or "").split(":")[0]
            allowed = (host in ("127.0.0.1", "localhost")
                       and secrets.compare_digest(self.headers.get("X-Lamp-Token") or "", TOKEN)
                       and (self.headers.get("Content-Type") or "").startswith("application/json"))
            length = int(self.headers.get("Content-Length") or 0)
            if not allowed or path not in ("/people/add", "/people/remove") or not 0 < length <= 2048:
                self.send_error(403)
                return
            try:
                asked = json.loads(self.rfile.read(length))
                if path == "/people/add":
                    answer = {"ok": True, "person": contacts.add(str(asked.get("name", "")), str(asked.get("ens", "")))}
                else:
                    answer = {"ok": contacts.remove(str(asked.get("name", "")))}
                    if not answer["ok"]:
                        answer["error"] = "Nobody by that name."
            except contacts.ContactError as error:
                answer = {"ok": False, "error": str(error)}
            except (ValueError, AttributeError):
                answer = {"ok": False, "error": "That request could not be read."}
            body = json.dumps(answer, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # keep the terminal for the conversation
            pass

    return Handler


class _Server(ThreadingHTTPServer):
    allow_reuse_address = False  # never share a port with another program's server
    daemon_threads = True


def _port_taken(port: int) -> bool:
    """Whether anything on this computer already answers on the port, on any address."""
    for host in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((host, port), timeout=0.3):
                return True
        except OSError:
            continue
    return False


def serve(cfg: config.Config, port: int = PORT, *, background: bool = False) -> str:
    """Serve the page on this computer only, on the first free port from `port`. Returns its address."""
    server = None
    for candidate in range(port, port + 10):
        if _port_taken(candidate):
            continue
        try:
            server = _Server(("127.0.0.1", candidate), _handler(cfg))
            port = candidate
            break
        except OSError:
            continue
    if server is None:
        raise OSError(f"no free port between {port} and {port + 9}")
    url = f"http://127.0.0.1:{port}"
    if background:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return url
    print(f"Status page: {url}  (Ctrl-C ends)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return url
