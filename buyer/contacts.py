"""People the agent may pay: a name you say, the ENS name it stands for, and the wallet that name pointed to.

Kept in data/contacts.json on this computer. The wallet address is pinned when a
person is added, after you have seen it; a payment goes to that pinned address,
and is refused if the ENS name has since been pointed somewhere else.
"""
from __future__ import annotations

import difflib
import json
import re
import time

from eth_utils import is_address, to_checksum_address

from . import config, tip

CLOSE_ENOUGH = 0.72   # how alike a heard name and a saved name must be (0 to 1)


class ContactError(RuntimeError):
    pass


def _path():
    return config.data_file("contacts.json")


def all_contacts() -> list[dict]:
    path = _path()
    if not path.exists():
        return []
    try:
        people = json.loads(path.read_text())
    except ValueError:
        return []
    return sorted(people, key=lambda person: person.get("name", "").lower())


def _save(people: list[dict]) -> None:
    config.write_private(_path(), json.dumps(people, ensure_ascii=False, indent=1))


def plain(text: str) -> str:
    """A name as it is compared: lower case, letters and digits only."""
    return re.sub(r"[^a-z0-9]", "", text.lower())


def normalize_ens(raw: str) -> str:
    """An ENS name as typed or as a voice heard it: "Alice Smith dot E T H" -> "alicesmith.eth"."""
    s = raw.lower().strip()
    s = re.sub(r"\s+dot\s+", ".", s)
    s = re.sub(r"\be\s*\.?\s*t\s*\.?\s*h\b\.?", "eth", s)          # "e t h", "E.T.H."
    s = re.sub(r"[^a-z0-9.\- ]", "", s)
    s = re.sub(r"\s+eth$", ".eth", s)                               # "alicesmith eth"
    s = re.sub(r"\s*\.\s*", ".", s).strip(" .")
    name = ".".join(label.replace(" ", "") for label in s.split(".") if label.strip())
    if name and "." not in name:
        name += ".eth"
    return name


def add(name: str, ens: str) -> dict:
    """Add a person, or replace the one of the same name. Looks the ENS name up now and pins its address."""
    name = re.sub(r"\s+", " ", name).strip()
    if not 1 <= len(name) <= 40 or not plain(name):
        raise ContactError("give the person a name of 1 to 40 characters")
    ens = ens.strip()
    if is_address(ens):
        record = {"name": name, "ens": None, "address": to_checksum_address(ens)}
    else:
        ens = normalize_ens(ens)
        if not re.fullmatch(r"[a-z0-9\-]+(\.[a-z0-9\-]+)*\.eth", ens):
            raise ContactError("that is not an ENS name like alice.eth, or a wallet address")
        try:
            record = {"name": name, "ens": ens, "address": tip.resolve_ens(ens)}
        except tip.TipError as error:
            raise ContactError(f"{ens} could not be looked up: {error}") from error
    record["added"] = time.time()
    people = [p for p in all_contacts() if plain(p["name"]) != plain(name)]
    people.append(record)
    _save(people)
    return record


def remove(name: str) -> bool:
    people = all_contacts()
    kept = [p for p in people if plain(p["name"]) != plain(name)]
    _save(kept)
    return len(kept) != len(people)


TOO_CLOSE_TO_CALL = 0.08   # two saved people this alike to what was heard: ask, don't guess


def ranked(heard: str) -> list[tuple[float, dict]]:
    """Every saved person with how alike they are to a heard name, most alike first.

    Compared against each person's name, each word of it, and the first label of their ENS name, so
    "send to Rahul", "send to rahul sharma" and "send to rahulsharma dot eth" can all land.
    """
    wanted = plain(re.sub(r"\.eth$", "", normalize_ens(heard)) if "eth" in heard.lower() else heard)
    if not wanted:
        return []
    scored = []
    for person in all_contacts():
        labels = [plain(person["name"])] + [plain(part) for part in person["name"].split()]
        if person.get("ens"):
            labels.append(plain(person["ens"].split(".")[0]))
        score = max((1.0 if wanted == label else difflib.SequenceMatcher(None, wanted, label).ratio())
                    for label in filter(None, labels))
        scored.append((score, person))
    return sorted(scored, key=lambda pair: pair[0], reverse=True)


def find(heard: str) -> dict | None:
    """The one saved person a heard name means, or None when nobody is close.

    Raises ContactError when two saved people fit about equally well: money is never sent on a guess.
    """
    scored = ranked(heard)
    if not scored or scored[0][0] < CLOSE_ENOUGH:
        return None
    if len(scored) > 1 and scored[1][0] >= CLOSE_ENOUGH and scored[0][0] - scored[1][0] < TOO_CLOSE_TO_CALL:
        raise ContactError(f"that could be {scored[0][1]['name']} or {scored[1][1]['name']}; "
                           "say the full name")
    return scored[0][1]
