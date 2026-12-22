"""
What other players run with the same commander: public Archidekt decks
compared with ours. Each card gets a share (0-100): how many of those decks
play it, giving more weight to the decks that look more like ours, so a
token deck is mostly compared with token decks.

The first time for a commander takes about a minute (one request per deck);
the decks are kept in cache/similar_decks/ for a week.
"""

import hashlib
import json
import os
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from statistics import median

from api.archidekt_api import ArchidektError, get_deck_cards, search_commander_decks
from src.config import BASE_DIR

SIMILAR_DECKS_DIR = BASE_DIR / "cache" / "similar_decks"
DECKS_MAX_AGE = timedelta(days=7)

# Decks compared, and the fewest that say something useful
DECK_COUNT = 30
MIN_DECKS = 8

# Finished Commander decks only (some keep a few extra cards in the main deck)
MIN_DECK_SIZE, MAX_DECK_SIZE = 95, 105
MAX_SEARCH_PAGES = 2

# A deck counts at most this many times the median one: otherwise a copy of
# our own deck would hide everything the others play
MAX_WEIGHT_RATIO = 3

# Only one download at a time, so two runs never write the same file
_download_lock = threading.Lock()


class Cancelled(Exception):
    """The user no longer wants the result."""


@dataclass
class SimilarDecks:
    """shares: {card key: 0-100}; names: {card key: full card name}."""

    deck_count: int
    shares: dict = field(default_factory=dict)
    names: dict = field(default_factory=dict)

    def share(self, card_name):
        return self.shares.get(card_key(card_name), 0)


def card_key(name):
    """Lowercase front face, so "Front // Back" and "Front" are the same card."""
    return (name or "").split(" // ")[0].lower()


# ==================================
# DOWNLOAD AND CACHE
# ==================================

def _cache_file(commander_names):

    key = "|".join(commander_names).lower()
    return SIMILAR_DECKS_DIR / f"{hashlib.sha1(key.encode('utf-8')).hexdigest()}.json"


def _read_cache(path):
    """The cached download if it is recent, else None."""

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        age = datetime.now() - datetime.fromisoformat(data["fetched_at"])
        return data if age < DECKS_MAX_AGE and "pending" in data and "decks" in data else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _write_cache(path, data):

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        json.dump(data, file)
    os.replace(temp_name, path)


def _find_decks(commander_names, check):
    """Ids of the decks to compare: finished ones, one per player."""

    ids, owners = [], set()

    for page in range(1, MAX_SEARCH_PAGES + 1):
        check()
        results = search_commander_decks(commander_names, page)

        for deck in results:
            if not MIN_DECK_SIZE <= deck["size"] <= MAX_DECK_SIZE or deck["owner"] in owners:
                continue
            if deck["owner"] is not None:
                owners.add(deck["owner"])
            ids.append(deck["id"])

        if len(ids) >= DECK_COUNT or not results:
            break

    return ids[:DECK_COUNT]


def _load_decks(commander_names, on_progress, check):
    """
    Card name lists of the decks with these commanders. An interrupted
    download keeps what it got and continues there the next time.
    """

    path = _cache_file(commander_names)

    with _download_lock:
        check()
        data = _read_cache(path)

        if data is None:
            data = {
                "fetched_at": datetime.now().isoformat(timespec="seconds"),
                "commanders": commander_names,
                "pending": _find_decks(commander_names, check),
                "decks": [],
            }

        total = len(data["pending"]) + len(data["decks"])

        try:
            while data["pending"]:
                check()
                on_progress(total - len(data["pending"]), total)

                cards, size = get_deck_cards(data["pending"][0])
                data["pending"].pop(0)

                if size >= MIN_DECK_SIZE - 5:
                    data["decks"].append(sorted(cards))
                else:
                    total -= 1
        finally:
            _write_cache(path, data)

    return data["decks"]


# ==================================
# COMPARISON
# ==================================

def compare_decks(own_names, decks, commander_names=()):
    """
    SimilarDecks from the card names of our deck and those of the others
    (basic lands not included in either).
    """

    commanders = {card_key(name) for name in commander_names}
    own = {card_key(name) for name in own_names} - commanders

    names, card_sets = {}, []
    for deck in decks:
        keys = set()
        for name in deck:
            key = card_key(name)
            if key not in commanders:
                keys.add(key)
                names[key] = name
        if keys:
            card_sets.append(keys)

    if not card_sets:
        return SimilarDecks(0)

    # Cards in common out of all the different ones, squared so that the
    # closest decks clearly weigh more
    weights = [(len(cards & own) / len(cards | own)) ** 2 for cards in card_sets]
    limit = median(weights) * MAX_WEIGHT_RATIO
    weights = [min(weight, limit) for weight in weights] if limit else [1] * len(card_sets)
    total = sum(weights)

    shares = {}
    for cards, weight in zip(card_sets, weights):
        for key in cards:
            shares[key] = shares.get(key, 0) + weight

    return SimilarDecks(
        len(card_sets), {key: 100 * value / total for key, value in shares.items()}, names,
    )


def find_similar_decks(deck_cards, on_progress=lambda done, total: None, is_cancelled=lambda: False):
    """
    Compare a Commander deck with public ones (network: background thread).
    on_progress(done, total) is called while the decks download. Return
    SimilarDecks, or None without a commander or with too few decks.
    Raise ArchidektError on connection problems, Cancelled if cancelled.
    """

    def check():
        if is_cancelled():
            raise Cancelled()

    # Sorted: the same pair of partners always shares one cache file
    commanders = sorted({entry.name for entry in deck_cards if entry.section == "commander"})[:2]
    if not commanders:
        return None

    decks = _load_decks(commanders, on_progress, check)
    own_names = [
        entry.name for entry in deck_cards
        if entry.section == "main" and "Basic" not in (entry.card.type_line or "")
    ]

    similar = compare_decks(own_names, decks, commanders)
    return similar if similar.deck_count >= MIN_DECKS else None


__all__ = ["ArchidektError", "Cancelled", "SimilarDecks", "card_key", "compare_decks", "find_similar_decks"]
