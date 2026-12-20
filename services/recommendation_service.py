"""
"Recommend changes" of the deck analyzer (network: call it from a
background thread). For every part of the analysis that needs a change it
proposes cards to add (Scryfall searches sorted by how much they are played
on EDHREC, legal in the format, inside the deck's colors and under the
chosen price per card) or cards of the deck that could be cut (the least
played ones on EDHREC).

Game Changers, mass land denial and extra turns are only proposed for decks
that are already Bracket 4, so following the advice doesn't move the deck
to a higher bracket.
"""

from dataclasses import dataclass, field

from api.scryfall_api import get_cards_by_identifiers, search_cards
from services import analysis_service as analysis
from services.deck_service import is_commander_format, type_group
from services.role_service import ROLE_QUERIES, card_roles

# Price limits per card for the selector (None = no limit)
PRICE_LIMITS = [None, 0.5, 1, 2, 5, 10, 20, 50]

# Cards proposed per change
MIN_SUGGESTIONS = 4
MAX_SUGGESTIONS = 8

# Cards with mana value from here are cut candidates when the curve is high
HIGH_MANA_VALUE = 6

ADD, CUT = "add", "cut"


@dataclass
class Recommendation:
    """
    One change: title ("Card draw: add 3"), why, and the cards. kind ADD
    -> cards are Card objects from Scryfall; kind CUT -> cards of the deck.
    """

    key: str
    kind: str
    title: str
    reason: str
    cards: list = field(default_factory=list)


# ==================================
# HELPERS
# ==================================

def _deck_colors(deck_cards):
    """Letters of the deck's colors for "id<=" (commander identity or spell colors)."""

    playing = [entry for entry in deck_cards if entry.section in ("commander", "main")]
    return "".join(sorted(analysis.deck_color_set(playing), key="WUBRG".index)) or "C"


def _base_query(deck_format, colors, currency, max_price, allow_strong):
    """Filters shared by every search: format, colors, price, bracket."""

    parts = [f"f:{deck_format}", f"id<={colors}", "game:paper"]

    if max_price is not None:
        field_name = "usd" if currency == "USD" else "eur"
        parts += [f"{field_name}<={max_price:g}", f"prefer:{field_name}-low"]

    if not allow_strong:
        parts += ["-is:gamechanger", "-otag:mass-land-denial", "-otag:extra-turn"]

    return " ".join(parts)


def _search(query, exclude, count):
    """The first `count` cards of a search that aren't in the deck."""

    found = []
    for card in search_cards(query):
        if card.name.lower() in exclude:
            continue
        found.append(card)
        if len(found) >= count:
            break
    return found


def _ranked_deck_cards(deck_cards):
    """
    {deck line id: edhrec rank} of the deck's cards, fetched in one batch
    (the database doesn't store it). Unranked cards get None.
    """

    entries = [entry for entry in deck_cards if entry.card.scryfall_id]
    results = get_cards_by_identifiers([{"id": entry.card.scryfall_id} for entry in entries])

    return {
        entry.id: (card.edhrec_rank if card else None)
        for entry, (_, card) in zip(entries, results)
    }


def _least_played(entries, ranks, count):
    """The `count` least played cards on EDHREC (unranked first)."""

    def key(entry):
        rank = ranks.get(entry.id)
        return -(rank if rank is not None else 10 ** 9)

    return sorted(entries, key=key)[:count]


def _suggestion_count(missing):
    return max(MIN_SUGGESTIONS, min(MAX_SUGGESTIONS, missing + 2))


def _plural(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


# ==================================
# RECOMMENDATIONS
# ==================================

def recommend_changes(deck_format, deck_cards, result, currency="EUR", max_price=None):
    """
    Changes for a DeckAnalysis (result) of the deck. max_price: price limit
    per proposed card in `currency` (None = no limit).
    Return [Recommendation]. Raise ScryfallError on connection problems.
    """

    commander = is_commander_format(deck_format)
    colors = _deck_colors(deck_cards)

    playing = [entry for entry in deck_cards if entry.section in ("commander", "main")]
    in_deck = {entry.name.lower() for entry in deck_cards}
    for entry in deck_cards:
        in_deck.update(face.lower() for face in entry.name.split(" // "))

    # Stronger cards only for decks that are already Bracket 4 (or not Commander)
    allow_strong = not commander
    if commander:
        from services.bracket_service import estimate_bracket
        bracket = estimate_bracket(deck_cards)
        allow_strong = bracket is not None and bracket.bracket >= 4

    base = _base_query(deck_format, colors, currency, max_price, allow_strong)
    recommendations = []
    ranks = None

    def deck_ranks():
        nonlocal ranks
        if ranks is None:
            ranks = _ranked_deck_cards(deck_cards)
        return ranks

    # ---------- Lands ----------
    recommended = round(result.recommended_lands)
    deck_color_letters = [c for c in colors if c in "WUBRG"]

    if result.land_state == analysis.LOW:
        missing = recommended - result.lands
        produces = " or ".join(f"produces:{c.lower()}" for c in deck_color_letters)
        query = f"{base} t:land -t:basic" + (f" ({produces})" if produces else "")
        recommendations.append(Recommendation(
            "lands", ADD, f"Lands: add {missing}",
            f"{result.lands} lands, about {recommended} recommended. These lands make your colors; "
            "basic lands are a free option too. Cheap ramp also helps.",
            _search(query, in_deck, _suggestion_count(missing)),
        ))

    elif result.land_state == analysis.HIGH:
        extra = result.lands - recommended
        lands = [e for e in playing if e.section == "main" and type_group(e.card) == "Lands"]
        surplus = _surplus_color(result)
        basics = [e for e in lands if "Basic" in (e.card.type_line or "")]
        if surplus:
            preferred = [e for e in basics if surplus in _basic_color(e.card)]
            basics = preferred or basics
        candidates = basics or _least_played(lands, deck_ranks(), extra)
        recommendations.append(Recommendation(
            "lands", CUT, f"Lands: cut {extra}",
            f"{result.lands} lands, about {recommended} recommended. Cut lands of the color with the "
            "most sources to spare and add spells.",
            candidates[:max(extra, 1)],
        ))

    # ---------- Colored sources ----------
    for color_result in result.colors:
        if color_result.state not in (analysis.LOW, analysis.CLOSE):
            continue

        color = color_result.color
        missing = color_result.needed - color_result.sources
        others = [c for c in deck_color_letters if c != color]
        query = f"{base} t:land -t:basic produces:{color.lower()}"
        if others:
            # Lands that also make another color of the deck
            query += " (" + " or ".join(f"produces:{c.lower()}" for c in others) + ")"

        surplus = _surplus_color(result, exclude=color)
        reason = (
            f"{color_result.sources} {analysis.COLOR_NAMES[color].lower()} sources, ~{color_result.needed} "
            f"recommended for {color_result.demanding_card} on turn {color_result.demanding_turn}."
        )
        if surplus:
            reason += f" Swap basics of {analysis.COLOR_NAMES[surplus].lower()} (it has sources to spare) for these."
        else:
            reason += " Swap some basic lands for these."

        recommendations.append(Recommendation(
            f"color_{color}", ADD,
            f"{analysis.COLOR_NAMES[color]} sources: add {_plural(missing, 'source')}",
            reason,
            _search(query, in_deck, _suggestion_count(missing)),
        ))

    # ---------- Card roles ----------
    for role_result in result.roles:
        if not role_result.range or role_result.state not in (analysis.LOW, analysis.HIGH):
            continue

        role = role_result.role
        low, typical, high = role_result.range

        if role_result.state == analysis.LOW:
            missing = max(typical, low) - role_result.count
            query = f"{base} {ROLE_QUERIES[role.key]} -t:land"
            if role.key == "draw":
                # Mana rocks that cycle aren't what a deck short of card draw needs
                query += " -otag:ramp"
            recommendations.append(Recommendation(
                role.key, ADD, f"{role.label}: add {missing}",
                f"{role_result.count} in the deck; most decks run {low}–{high} (typically {typical}).",
                _search(query, in_deck, _suggestion_count(missing)),
            ))
        else:
            extra = role_result.count - high
            entries = [
                e for e in playing
                if e.section == "main" and role.key in card_roles(e.name)
                and type_group(e.card) != "Lands"
            ]
            recommendations.append(Recommendation(
                role.key, CUT, f"{role.label}: could cut {extra}",
                f"{role_result.count} in the deck; most decks run {low}–{high}. "
                "These are the least played on EDHREC; their slots could go to a role you lack.",
                _least_played(entries, deck_ranks(), extra),
            ))

    # ---------- Curve ----------
    limit = analysis.HIGH_CURVE["commander" if commander else "other"]
    if result.average_mana_value > limit:
        expensive = [
            e for e in playing
            if e.section == "main" and type_group(e.card) != "Lands"
            and (e.card.cmc or 0) >= HIGH_MANA_VALUE
        ]
        if expensive:
            recommendations.append(Recommendation(
                "curve", CUT, "Mana curve: cut expensive cards",
                f"Average mana value {result.average_mana_value:.2f} (above {limit}). These cost "
                f"{HIGH_MANA_VALUE} or more and are the least played; swap them for cheaper spells.",
                _least_played(expensive, deck_ranks(), 4),
            ))

    return recommendations


def _basic_color(card):
    return {c for name, c in analysis.BASIC_LAND_TYPES.items() if name in (card.type_line or "")}


def _surplus_color(result, exclude=None):
    """The color with the most sources above what it needs, or None."""

    best, best_surplus = None, 0
    for color_result in result.colors:
        if color_result.color == exclude:
            continue
        surplus = color_result.sources - color_result.needed
        if surplus > best_surplus:
            best, best_surplus = color_result.color, surplus
    return best


__all__ = ["PRICE_LIMITS", "ADD", "CUT", "Recommendation", "recommend_changes"]
