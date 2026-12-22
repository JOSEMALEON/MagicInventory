"""
"Recommend changes" of the deck analyzer (network: call it from a
background thread). For every part of the analysis that needs a change it
proposes cards to add (legal in the format, inside the deck's colors and
under the chosen price per card) or cards of the deck that could be cut.

Commander decks are compared with public decks of the same commander
(similar_decks_service): only cards those decks play are proposed, and the
ones they don't play are the first cut. Scryfall's most played cards
(EDHREC rank) are used when there is nothing to compare with (other
formats, rare commanders, no connection to Archidekt).

Game Changers, mass land denial and extra turns are only proposed for decks
that are already Bracket 4, so following the advice doesn't move the deck
to a higher bracket.
"""

from dataclasses import dataclass, field

from api.scryfall_api import get_cards_by_identifiers, search_cards
from services import analysis_service as analysis
from services.deck_service import is_commander_format, type_group
from services.role_service import ROLE_QUERIES, card_roles
from services.similar_decks_service import ArchidektError, Cancelled, card_key, find_similar_decks

# Price limits per card for the selector (None = no limit)
PRICE_LIMITS = [None, 0.5, 1, 2, 5, 10, 20, 50]

# Cards proposed per change
MIN_SUGGESTIONS = 4
MAX_SUGGESTIONS = 8

# Cards with mana value from here are cut candidates when the curve is high
HIGH_MANA_VALUE = 6

# Cards of similar decks: how many are looked up, the least share (%) of
# those decks that must play them, and the same for the "popular" list
MAX_CANDIDATES = 90
MIN_SHARE = 12
POPULAR_COUNT = 12
POPULAR_MIN_SHARE = 25

# A card played by at least this % of similar decks is never a cut
KEEP_SHARE = 50

# Scryfall rejects searches over 1000 characters
MAX_QUERY_LENGTH = 950

BASIC_NAMES = {"plains", "island", "swamp", "mountain", "forest", "wastes"}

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

    # Whether it comes from similar decks, and {card name: % that play it}
    compared: bool = False
    shares: dict = field(default_factory=dict)


@dataclass
class RecommendationResult:
    """
    items: [Recommendation]. similar_decks: public decks compared (0 = none).
    warning: why the comparison couldn't be made, if it failed.
    """

    items: list = field(default_factory=list)
    similar_decks: int = 0
    warning: str = ""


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


def ranked_deck_cards(deck_cards):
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


def _find_candidates(similar, exclude, base):
    """
    Cards that similar decks play and ours doesn't, the most played first.
    Searching them by name with the usual filters leaves out the ones that
    are too expensive, not legal or too strong.
    """

    keys = sorted(
        (key for key, share in similar.shares.items() if share >= MIN_SHARE and key not in exclude),
        key=lambda key: -similar.shares[key],
    )[:MAX_CANDIDATES]

    # As many names per search as fit
    queries, names = [], ""
    for key in keys:
        name = f'!"{similar.names[key].split(" // ")[0]}"'
        longer = f"{names} or {name}" if names else name
        if names and len(base) + len(longer) + 3 > MAX_QUERY_LENGTH:
            queries.append(names)
            longer = name
        names = longer
    if names:
        queries.append(names)

    wanted = set(keys)
    found = {}
    for names in queries:
        for card in search_cards(f"{base} ({names})"):
            if card_key(card.name) in wanted:
                found[card_key(card.name)] = card

    return [found[key] for key in keys if key in found]


def _least_played(entries, ranks, count, similar=None):
    """
    The `count` least played cards: in similar decks if there are any
    (leaving out what most of them play), then on EDHREC (unranked first).
    """

    if similar:
        entries = [entry for entry in entries if similar.share(entry.name) < KEEP_SHARE]

    def key(entry):
        rank = ranks.get(entry.id)
        share = similar.share(entry.name) if similar else 0
        return (share, -(rank if rank is not None else 10 ** 9))

    return sorted(entries, key=key)[:count]


def _suggestion_count(missing):
    return max(MIN_SUGGESTIONS, min(MAX_SUGGESTIONS, missing + 2))


def _plural(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


# ==================================
# RECOMMENDATIONS
# ==================================

def recommend_changes(deck_format, deck_cards, result, currency="EUR", max_price=None,
                      on_progress=lambda done, total: None, is_cancelled=lambda: False):
    """
    Changes for a DeckAnalysis (result) of the deck. max_price: price limit
    per proposed card in `currency` (None = no limit).
    on_progress(done, total): similar decks downloaded so far.
    Return a RecommendationResult. Raise ScryfallError on connection
    problems, Cancelled if is_cancelled() becomes true.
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

    # ---------- Similar decks ----------
    similar, warning = None, ""
    if commander:
        try:
            similar = find_similar_decks(deck_cards, on_progress, is_cancelled)
        except ArchidektError as error:
            warning = str(error)
        if similar:
            on_progress(similar.deck_count, similar.deck_count)

    candidates = _find_candidates(similar, in_deck, base) if similar else []

    def suggest(query, count, fits):
        """
        Up to `count` cards for one change: the candidates that fit or,
        without similar decks, a general search.
        """

        if is_cancelled():
            raise Cancelled()
        if not similar:
            return _search(query, in_deck, count)

        return [card for card in candidates if fits(card)][:count]

    popular = [card for card in candidates if similar.share(card.name) >= POPULAR_MIN_SHARE]
    if popular:
        recommendations.append(Recommendation(
            "popular", ADD, "Popular in similar decks",
            f"Played in many of the {similar.deck_count} public decks with your commander and missing "
            "in yours. The decks most like yours count more.",
            popular[:POPULAR_COUNT],
        ))

    def deck_ranks():
        nonlocal ranks
        if ranks is None:
            ranks = ranked_deck_cards(deck_cards)
        return ranks

    where = "in similar decks" if similar else "on EDHREC"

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
            suggest(
                query, _suggestion_count(missing),
                lambda card: type_group(card) == "Lands" and set(card.produced_mana) & set(colors),
            ),
        ))

    elif result.land_state == analysis.HIGH:
        extra = result.lands - recommended
        lands = [e for e in playing if e.section == "main" and type_group(e.card) == "Lands"]
        surplus = _surplus_color(result)
        basics = [e for e in lands if "Basic" in (e.card.type_line or "")]
        if surplus:
            preferred = [e for e in basics if surplus in _basic_color(e.card)]
            basics = preferred or basics
        land_cuts = basics or _least_played(lands, deck_ranks(), extra, similar)
        recommendations.append(Recommendation(
            "lands", CUT, f"Lands: cut {extra}",
            f"{result.lands} lands, about {recommended} recommended. Cut lands of the color with the "
            "most sources to spare and add spells.",
            land_cuts[:max(extra, 1)],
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
            suggest(
                query, _suggestion_count(missing),
                lambda card, color=color, others=others: (
                    type_group(card) == "Lands" and color in card.produced_mana
                    and (not others or set(others) & set(card.produced_mana))
                ),
            ),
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
                suggest(
                    query, _suggestion_count(missing),
                    lambda card, key=role.key: (
                        type_group(card) != "Lands" and key in card_roles(card.name)
                        and not (key == "draw" and "ramp" in card_roles(card.name))
                    ),
                ),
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
                f"These are the least played {where}; their slots could go to a role you lack.",
                _least_played(entries, deck_ranks(), extra, similar),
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
                _least_played(expensive, deck_ranks(), 4, similar),
            ))

    # Nothing left to cut: similar decks play all those cards too
    recommendations = [item for item in recommendations if item.kind == ADD or item.cards]

    if similar:
        for item in recommendations:
            item.compared = True
            # Basic lands are left out of the comparison: they have no share
            item.shares = {
                card.name: similar.share(card.name) for card in item.cards
                if card_key(card.name) not in BASIC_NAMES
            }

    return RecommendationResult(recommendations, similar.deck_count if similar else 0, warning)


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


__all__ = [
    "PRICE_LIMITS", "ADD", "CUT", "Cancelled", "Recommendation", "RecommendationResult",
    "ranked_deck_cards", "recommend_changes",
]
