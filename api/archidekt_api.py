"""
Public decks from Archidekt, used to see what other players run with the
same commander. Their team allows reading the API and rate limits at about
40 requests per minute (https://archidekt.com/forum/thread/19112643), so
every request waits its turn here.
"""

import threading
import time

import requests

from src.config import HTTP_HEADERS, REQUEST_TIMEOUT

ARCHIDEKT_DECKS_URL = "https://archidekt.com/api/decks/v3/"
ARCHIDEKT_DECK_URL = "https://archidekt.com/api/decks/{deck_id}/"

# ~37 requests per minute, just below the limit
SECONDS_BETWEEN_REQUESTS = 1.6

# Archidekt's number for the Commander format
COMMANDER_FORMAT = 3

TOO_MANY_REQUESTS = 429
DEFAULT_RETRY_SECONDS = 10.0
MAX_RETRY_SECONDS = 30.0

_rate_lock = threading.Lock()
_last_request_at = 0.0


class ArchidektError(Exception):
    """Raised when Archidekt can't be reached or answers with an error."""


def _wait_for_turn():

    global _last_request_at

    with _rate_lock:
        wait = _last_request_at + SECONDS_BETWEEN_REQUESTS - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_request_at = time.monotonic()


def _get_json(url, params=None):
    """GET a URL; None on 404. On 429 wait and retry once."""

    for attempt in range(2):

        _wait_for_turn()

        try:
            response = requests.get(url, params=params, headers=HTTP_HEADERS, timeout=REQUEST_TIMEOUT)
        except requests.RequestException as error:
            raise ArchidektError("Could not connect to Archidekt.") from error

        if response.status_code != TOO_MANY_REQUESTS or attempt == 1:
            break

        try:
            seconds = float(response.headers.get("Retry-After", DEFAULT_RETRY_SECONDS))
        except ValueError:
            seconds = DEFAULT_RETRY_SECONDS
        time.sleep(min(max(seconds, 0), MAX_RETRY_SECONDS))

    if response.status_code == 404:
        return None
    if response.status_code != 200:
        raise ArchidektError(f"Archidekt answered with status {response.status_code}.")

    try:
        return response.json()
    except ValueError as error:
        raise ArchidektError("Archidekt returned an invalid response.") from error


def search_commander_decks(commander_names, page=1):
    """
    One page (up to 60) of public Commander decks led by the first name,
    most recently updated first. With two commanders, decks that also
    contain the second one. Return [{"id", "size", "owner"}].
    """

    params = {
        "commanderName": commander_names[0],
        "deckFormat": COMMANDER_FORMAT,
        "orderBy": "-updatedAt",
        "page": page,
    }
    if len(commander_names) > 1:
        params["cardName"] = commander_names[1]

    data = _get_json(ARCHIDEKT_DECKS_URL, params) or {}

    return [
        {
            "id": item["id"],
            "size": item.get("size") or 0,
            "owner": (item.get("owner") or {}).get("id"),
        }
        for item in data.get("results") or []
        if not item.get("theorycrafted")
    ]


def get_deck_cards(deck_id):
    """
    {card name: copies} of a deck, without its sideboard and maybeboard nor
    basic lands, and the total number of cards: (cards, total).
    ({}, 0) if the deck no longer exists.
    """

    data = _get_json(ARCHIDEKT_DECK_URL.format(deck_id=deck_id)) or {}

    # Each deck defines its own categories; some don't count as part of it
    outside = {
        category["name"] for category in data.get("categories") or []
        if not category.get("includedInDeck", True)
    }

    cards, total = {}, 0

    for line in data.get("cards") or []:
        # The first category is the one that decides where the card is
        if (line.get("categories") or [None])[0] in outside:
            continue

        oracle = (line.get("card") or {}).get("oracleCard") or {}
        name = oracle.get("name")
        if not name:
            continue

        copies = line.get("quantity") or 1
        total += copies
        if "Basic" not in (oracle.get("superTypes") or []):
            cards[name] = cards.get(name, 0) + copies

    return cards, total
