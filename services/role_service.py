"""
Card roles for the deck analyzer: what each card does in a deck (ramp,
card draw, removal...). They come from Scryfall's oracle tags (the community
tagger), the same source other analyzers use, so they are much more
reliable than guessing from the card text.

The name lists are downloaded once and kept in cache/card_roles.json,
refreshed weekly at startup (about 100 search pages: ~1 minute in the
background, respecting Scryfall's limit of 2 searches per second).
A card can have several roles (a card that ramps and draws counts in both).
"""

import json
import os
import tempfile
from datetime import datetime, timedelta

from api.scryfall_api import search_card_names
from src.config import BASE_DIR

ROLES_FILE = BASE_DIR / "cache" / "card_roles.json"

# Scryfall's tagger changes slowly: refresh weekly
ROLES_MAX_AGE = timedelta(days=7)

# role key -> Scryfall search
ROLE_QUERIES = {
    "ramp": "otag:ramp",
    "draw": "otag:draw",
    "removal": "otag:spot-removal",
    "board_wipe": "otag:board-wipe",
    "counterspell": "otag:counterspell",
    "protection": "otag:protection",
    "tutor": "otag:tutor",
    "recursion": "otag:recursion",
    "graveyard_hate": "otag:graveyard-hate",
}

_roles = None
_name_sets = None


def _read_roles():

    global _roles

    if _roles is None:
        try:
            _roles = json.loads(ROLES_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _roles = {}

    return _roles


def roles_ready():
    """True when every role list is on disk."""

    data = _read_roles()
    return all(key in data for key in ROLE_QUERIES)


def roles_need_update():

    if not roles_ready():
        return True

    try:
        fetched = datetime.fromisoformat(_read_roles().get("fetched_at", ""))
    except ValueError:
        return True

    return datetime.now() - fetched > ROLES_MAX_AGE


def update_roles():
    """
    Download every role list from Scryfall (network: background thread,
    about a minute). Raise ScryfallError on failure; the old lists are kept.
    """

    global _roles, _name_sets

    new = {key: sorted(search_card_names(query)) for key, query in ROLE_QUERIES.items()}
    new["fetched_at"] = datetime.now().isoformat(timespec="seconds")

    ROLES_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=ROLES_FILE.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        json.dump(new, file, indent=1)
    os.replace(temp_name, ROLES_FILE)

    _roles = new
    _name_sets = None
    return True


def _role_name_sets():
    """{role: set of lowercase names}, built once."""

    global _name_sets

    if _name_sets is None:
        data = _read_roles()
        _name_sets = {
            key: {name.lower() for name in data.get(key, [])}
            for key in ROLE_QUERIES
        }

    return _name_sets


def card_roles(card_name):
    """
    Set of role keys of a card ("ramp", "draw"...). Double-faced cards:
    "Front // Back" also matches if one of its faces is in a list.
    Empty while the lists aren't downloaded.
    """

    lowered = (card_name or "").lower()
    faces = lowered.split(" // ")

    return {
        key for key, names in _role_name_sets().items()
        if lowered in names or any(face in names for face in faces)
    }


__all__ = ["ROLE_QUERIES", "roles_ready", "roles_need_update", "update_roles", "card_roles"]
