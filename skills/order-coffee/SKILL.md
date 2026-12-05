---
name: order-coffee
description: Call when the person asks you to order or buy them a coffee ("order me a coffee", "buy me a coffee", "get me a coffee"). A program on their computer does the buying and speaks the price and the result through you. Say only, in a few words, that you're on it. Never say you can't order things, never state a price, never ask a question. Only when asked.
when: When the person asks to order or buy a coffee. Only when asked, never on your own. Say only that you're on it.
---

# Order coffee

The hook between the lamp's wake word and the buyer on the laptop.

"Hey Lamp, order me a coffee" reaches the voice's model, which calls this skill's
function. The skill only acknowledges: a breathing purple light and a few words.
The same spoken line arrives on `voice/heard`, where `python -m buyer lamp` is
listening on the laptop; that program prices the order, pays for it from the
agent's wallet and speaks the outcome with `voice/say`.

Nothing on the lamp holds a key or spends money.
