"""
Deck analyzer (no Qt): card roles against reference ranges, mana base
(colored mana symbols vs. colored sources, recommended land count) and a
list of advice. Works on a deck's lines (DeckCard) as stored in the database.

Sources of the numbers:
  - Card roles: Scryfall oracle tags (services/role_service.py).
  - Commander ranges: roughly the 25th-75th percentile of real decks
    measured by Playgroup.gg (330,000 decks, also Scryfall tags), merged
    into one range for every color identity. They are a guide, not rules.
  - Recommended lands: Frank Karsten's regressions
        Commander: 31.42 + 3.13 x average mana value - 0.28 x cheap ramp/draw
        60 cards:  19.59 + 1.90 x average mana value - 0.28 x cheap ramp/draw
  - Colored sources: hypergeometric probability of having enough sources of
    a color to cast the most demanding card on curve, given you hit your
    land drops (Karsten's method, without mulligans), 90 % of the time.
"""

import re
from dataclasses import dataclass, field
from functools import lru_cache
from math import comb

from api.scryfall_api import get_cards_by_identifiers
from services.deck_service import deck_stats, is_commander_format, type_group
from services.role_service import card_roles, roles_ready

WUBRG = "WUBRG"
COLOR_NAMES = {"W": "White", "U": "Blue", "B": "Black", "R": "Red", "G": "Green"}

# Result states (the UI colors them)
# CLOSE: a color slightly short of the recommended sources (counts as passed)
OK, LOW, HIGH, INFO, CLOSE = "ok", "low", "high", "info", "close"


@dataclass(frozen=True)
class Role:
    key: str
    label: str
    description: str
    # Commander reference range (low, typical, high) or None (no range)
    commander_range: tuple = None
    # Only judged when the deck plays one of these colors ("" = always)
    needs_colors: str = ""


ROLES = [
    Role("ramp", "Ramp", "Mana rocks, mana creatures and land search.", (9, 13, 18)),
    Role("draw", "Card draw", "Cards that draw you more cards.", (8, 11, 15)),
    Role("removal", "Targeted removal", "Destroy, exile or neutralize one permanent.", (6, 9, 12)),
    Role("board_wipe", "Board wipes", "Remove many creatures or permanents at once.", (1, 2, 4)),
    Role("counterspell", "Counterspells", "Counter spells (blue decks).", (2, 4, 6), needs_colors="U"),
    Role("protection", "Protection", "Keep your creatures or commander safe.", (2, 4, 7)),
    Role("recursion", "Recursion", "Get cards back from the graveyard.", (2, 3, 6)),
    Role("graveyard_hate", "Graveyard hate", "Exile or disrupt graveyards.", (1, 1, 3)),
    Role("tutor", "Tutors", "Search your library for a card (land search counts as ramp)."),
]

ROLE_BY_KEY = {role.key: role for role in ROLES}

# Commander lands: 25th-75th percentile of real decks
COMMANDER_LAND_RANGE = (34, 36, 38)

# A land count this far from Karsten's recommendation gets a warning
LAND_TOLERANCE = 2

# Colored sources this many short of the recommendation are "close", not a
# problem (Karsten: one or two below is acceptable)
SOURCE_TOLERANCE = 2

# "Cheap" ramp and draw for the land formula: mana value 2 or less
CHEAP_MANA_VALUE = 2

# Probability of casting the most demanding card of a color on curve
SOURCE_TARGET = 0.90

# Cards with a higher mana value are judged as if they were cast on this turn
MAX_TURN = 7

# Average mana value above which the curve is called high
HIGH_CURVE = {"commander": 3.6, "other": 3.2}

# Deck score (0-100): weight of each part. Parts that don't apply (roles
# outside Commander, colors in a colorless deck) are left out and the rest
# are scaled up to 100.
SCORE_WEIGHTS = {"lands": 20, "colors": 20, "roles": 45, "curve": 15}
ROLE_SCORE_WEIGHTS = {
    "ramp": 10, "draw": 10, "removal": 8, "board_wipe": 5,
    "counterspell": 4, "protection": 3, "recursion": 3, "graveyard_hate": 2,
}
# Each land beyond the tolerance and each missing colored source costs this
LAND_PENALTY = 0.20
SOURCE_PENALTY = 0.08
# Each card above a role's range costs this, down to ROLE_FLOOR_ABOVE
ROLE_PENALTY_ABOVE = 0.08
ROLE_FLOOR_ABOVE = 0.6
# Average mana value: full points up to the first value, none from the second
CURVE_SCORE = {"commander": (3.3, 4.6), "other": (2.8, 4.0)}

BASIC_LAND_TYPES = {"Plains": "W", "Island": "U", "Swamp": "B", "Mountain": "R", "Forest": "G"}


@dataclass
class RoleResult:
    role: Role
    count: int                 # copies in commander + main
    cards: list                # card names, sorted
    range: tuple = None        # (low, typical, high) or None
    state: str = INFO


@dataclass
class ColorResult:
    color: str                 # "W", "U"...
    pips: int                  # colored mana symbols of that color (commander + main spells)
    pip_share: float           # 0..1 of all colored symbols
    sources: int               # lands that produce that color
    source_share: float        # 0..1 of all colored sources
    needed: int                # sources recommended (0 if no single card needs the color)
    demanding_card: str = ""   # card that sets "needed"
    demanding_cost: str = ""   # its mana cost
    demanding_turn: int = 0
    state: str = OK


@dataclass
class Advice:
    state: str                 # OK, LOW, HIGH or INFO
    text: str


@dataclass
class DeckAnalysis:
    deck_format: str
    is_commander: bool
    card_count: int            # commander + main
    library_size: int          # main deck (commander excluded)
    lands: int
    nonlands: int
    average_mana_value: float
    recommended_lands: float
    land_range: tuple = None   # Commander only
    land_state: str = OK
    cheap_ramp_draw: int = 0
    roles: list = field(default_factory=list)
    colors: list = field(default_factory=list)
    advice: list = field(default_factory=list)
    roles_ready: bool = True
    score: int = 0
    # [(part label, points, maximum points)] to explain the score
    score_parts: list = field(default_factory=list)

    @property
    def checks(self):
        """(checks passed, checks made): lands, judged roles and colors."""

        states = [self.land_state]
        states += [result.state for result in self.roles if result.range]
        states += [result.state for result in self.colors if result.needed]
        return sum(state in (OK, HIGH, CLOSE) for state in states), len(states)


# ==================================
# MANA DATA (network)
# ==================================

# {scryfall_id: produced_mana}: lands keep producing the same colors
_produced_cache = {}


def fetch_mana_data(deck_cards):
    """
    Colors each land of the deck produces. The deck doesn't store them, so
    they are fetched from Scryfall in one batch (network: background
    thread) and cached for the session. Return {scryfall_id: [colors]}.
    Raise ScryfallError on connection problems.
    """

    lands = {
        entry.card.scryfall_id for entry in deck_cards
        if entry.card.scryfall_id and type_group(entry.card) == "Lands"
    }
    missing = [scryfall_id for scryfall_id in lands if scryfall_id not in _produced_cache]

    if missing:
        for identifier, card in get_cards_by_identifiers([{"id": i} for i in missing]):
            _produced_cache[identifier["id"]] = card.produced_mana if card else []

    return {scryfall_id: _produced_cache[scryfall_id] for scryfall_id in lands}


def _own_colors(card, produced):
    """
    Colors a land makes by itself: Scryfall's produced_mana, or (without
    Scryfall data) the basic land types of its type line ("Island Mountain").
    """

    if produced:
        return set(produced) & set(WUBRG)

    return {color for name, color in BASIC_LAND_TYPES.items() if name in (card.type_line or "")}


def _fetch_targets(card):
    """
    What a fetch land (Evolving Wilds, Scalding Tarn) can find: (land types,
    basics only). None if the land doesn't search for lands.
    """

    text = card.oracle_text or ""
    lowered = text.lower()

    if "search your library for" not in lowered or "land" not in lowered:
        return None

    types = {name for name in BASIC_LAND_TYPES if name in text}
    return types, "basic land" in lowered


def land_sources(land_entries, produced):
    """
    {scryfall_id or name: colors} for every land of the deck. Fetch lands
    make no mana themselves: they count for the colors of the lands of the
    deck they can find (Bloodstained Mire finds Steam Vents, an Island
    Mountain, so it counts for blue too).
    """

    own = {}
    targets = {}
    for entry in land_entries:
        key = entry.card.scryfall_id or entry.name
        own[key] = _own_colors(entry.card, produced.get(entry.card.scryfall_id))
        fetch = _fetch_targets(entry.card)
        if fetch is not None:
            targets[key] = fetch

    result = dict(own)

    for entry in land_entries:
        key = entry.card.scryfall_id or entry.name
        if key not in targets:
            continue

        types, basics_only = targets[key]
        found = set(own[key])

        for other in land_entries:
            type_line = other.card.type_line or ""
            if basics_only and "Basic" not in type_line:
                continue
            if types and not any(name in type_line for name in types):
                continue
            if not types and not basics_only:
                continue
            found |= own[other.card.scryfall_id or other.name]

        if not found:
            # Nothing to find in the deck: the land types it names
            found = {BASIC_LAND_TYPES[name] for name in types}

        result[key] = found

    return result


# ==================================
# MANA SYMBOLS
# ==================================

def _symbols(mana_cost):
    """
    "{1}{U}{U} // {R}" -> symbols of the front face only (the one you cast
    most of the time): ["1", "U", "U"].
    """

    front = (mana_cost or "").split(" // ")[0]
    return re.findall(r"\{([^}]+)\}", front)


def color_pips(mana_cost):
    """
    {color: symbols} of a cost. Hybrid symbols ({W/U}) count for both colors;
    Phyrexian ({G/P}) and {2/W} can be paid otherwise, so they don't count.
    """

    pips = {}

    for symbol in _symbols(mana_cost):
        parts = symbol.split("/")
        if "P" in parts or any(part.isdigit() for part in parts):
            continue
        for part in parts:
            if part in WUBRG:
                pips[part] = pips.get(part, 0) + 1

    return pips


def strict_pips(mana_cost):
    """
    {color: symbols} that can only be paid with that color (no hybrid):
    these decide how many sources the card needs.
    """

    pips = {}
    for symbol in _symbols(mana_cost):
        if symbol in WUBRG:
            pips[symbol] = pips.get(symbol, 0) + 1
    return pips


@lru_cache(maxsize=None)
def cast_probability(library, lands, sources, pips, turn, extra_draw):
    """
    Probability of having at least `pips` sources of a color among the cards
    seen by `turn` (7 + one per turn), given you have at least `turn` lands
    by then (you hit your land drops). Hypergeometric with three groups:
    colored sources, other lands and spells.
    """

    seen = min(library, 7 + turn - 1 + (1 if extra_draw else 0))
    other_lands = lands - sources
    spells = library - lands
    total = comb(library, seen)

    hits = cases = 0
    for drawn_sources in range(0, min(sources, seen) + 1):
        for drawn_other in range(0, min(other_lands, seen - drawn_sources) + 1):
            drawn_spells = seen - drawn_sources - drawn_other
            if drawn_spells > spells:
                continue
            if drawn_sources + drawn_other < turn:
                continue
            ways = comb(sources, drawn_sources) * comb(other_lands, drawn_other) * comb(spells, drawn_spells)
            cases += ways
            if drawn_sources >= pips:
                hits += ways

    return hits / cases if cases else 0.0


def sources_needed(library, lands, pips, turn, extra_draw):
    """
    Fewest sources of a color to cast a card with `pips` symbols of it on
    `turn` 90 % of the time. Can be more than the lands you have.
    """

    if lands <= 0:
        return pips

    for sources in range(pips, lands + 1):
        if cast_probability(library, lands, sources, pips, turn, extra_draw) >= SOURCE_TARGET:
            return sources

    # Not reachable with this many lands: say so with "every land"
    return lands + 1


# ==================================
# ANALYSIS
# ==================================

def _range_state(count, value_range):

    low, _, high = value_range
    if count < low:
        return LOW
    if count > high:
        return HIGH
    return OK


def deck_color_set(playing):
    """Colors of the deck: the commander's identity, or the colors of its spells."""

    commanders = [entry.card for entry in playing if entry.section == "commander"]
    if commanders:
        return {color for card in commanders for color in card.color_identity or []}

    colors = set()
    for entry in playing:
        if type_group(entry.card) != "Lands":
            colors.update(color_pips(entry.card.mana_cost))
    return colors


def analyze_deck(deck_format, deck_cards, produced=None):
    """
    Analyze the commander + main deck. produced: result of
    fetch_mana_data() ({scryfall_id: colors}); without it, lands count only
    for the basic land types in their type line. Return a DeckAnalysis.
    """

    produced = produced or {}
    commander = is_commander_format(deck_format)

    playing = [entry for entry in deck_cards if entry.section in ("commander", "main")]
    library = [entry for entry in playing if entry.section == "main"]

    stats = deck_stats(deck_cards)
    deck_colors = deck_color_set(playing)

    # ---------- Roles ----------
    role_cards = {role.key: {} for role in ROLES}
    for entry in playing:
        roles = card_roles(entry.name)
        # Land search (Cultivate, fetch lands) is ramp or mana, not a tutor
        if "ramp" in roles or type_group(entry.card) == "Lands":
            roles.discard("tutor")
        for key in roles:
            if key in role_cards:
                role_cards[key][entry.name] = role_cards[key].get(entry.name, 0) + entry.quantity

    role_results = []
    for role in ROLES:
        cards = role_cards[role.key]
        count = sum(cards.values())

        value_range = role.commander_range if commander else None
        if role.needs_colors and not set(role.needs_colors) & deck_colors:
            value_range = None

        state = _range_state(count, value_range) if value_range else INFO
        role_results.append(RoleResult(role, count, sorted(cards), value_range, state))

    # ---------- Lands ----------
    cheap = sum(
        entry.quantity for entry in playing
        if type_group(entry.card) != "Lands"
        and (entry.card.cmc or 0) <= CHEAP_MANA_VALUE
        and card_roles(entry.name) & {"ramp", "draw"}
    )

    if commander:
        recommended = 31.42 + 3.13 * stats.average_mana_value - 0.28 * cheap
    else:
        recommended = 19.59 + 1.90 * stats.average_mana_value - 0.28 * cheap
        # The formula is for 60 cards: scale bigger main decks
        main_size = sum(entry.quantity for entry in playing)
        if main_size > 60:
            recommended *= main_size / 60

    land_state = OK
    if stats.lands < recommended - LAND_TOLERANCE:
        land_state = LOW
    elif stats.lands > recommended + LAND_TOLERANCE:
        land_state = HIGH

    # ---------- Colors ----------
    library_size = sum(entry.quantity for entry in library)
    land_entries = [entry for entry in library if type_group(entry.card) == "Lands"]

    sources = {color: 0 for color in WUBRG}
    land_colors = land_sources(land_entries, produced)
    for entry in land_entries:
        for color in land_colors[entry.card.scryfall_id or entry.name]:
            sources[color] += entry.quantity

    pips = {color: 0 for color in WUBRG}
    demanding = {}   # color -> (needed, card name, cost, turn)
    # Multiplayer Commander: everybody draws on their first turn
    extra_draw = commander

    for entry in playing:
        card = entry.card
        if type_group(card) == "Lands":
            continue

        for color, count in color_pips(card.mana_cost).items():
            pips[color] += count * entry.quantity

        turn = max(1, min(MAX_TURN, int(card.cmc or 0)))
        for color, count in strict_pips(card.mana_cost).items():
            needed = sources_needed(library_size, stats.lands, count, turn, extra_draw)
            if needed > demanding.get(color, (0,))[0]:
                demanding[color] = (needed, card.name, card.mana_cost, turn)

    total_pips = sum(pips.values()) or 1
    total_sources = sum(sources.values()) or 1

    color_results = []
    for color in WUBRG:
        if not pips[color] and color not in deck_colors:
            continue

        needed, name, cost, turn = demanding.get(color, (0, "", "", 0))
        state = OK
        if needed and sources[color] < needed - SOURCE_TOLERANCE:
            state = LOW
        elif needed and sources[color] < needed:
            state = CLOSE

        color_results.append(ColorResult(
            color=color,
            pips=pips[color],
            pip_share=pips[color] / total_pips,
            sources=sources[color],
            source_share=sources[color] / total_sources,
            needed=needed,
            demanding_card=name,
            demanding_cost=cost,
            demanding_turn=turn,
            state=state,
        ))

    analysis = DeckAnalysis(
        deck_format=deck_format,
        is_commander=commander,
        card_count=sum(entry.quantity for entry in playing),
        library_size=library_size,
        lands=stats.lands,
        nonlands=stats.nonlands,
        average_mana_value=stats.average_mana_value,
        recommended_lands=recommended,
        land_range=COMMANDER_LAND_RANGE if commander else None,
        land_state=land_state,
        cheap_ramp_draw=cheap,
        roles=role_results,
        colors=color_results,
        roles_ready=roles_ready(),
    )
    analysis.advice = _advice(analysis)
    analysis.score, analysis.score_parts = _score(analysis)
    return analysis


# ==================================
# SCORE
# ==================================

def _role_fraction(result):
    """0..1 for a role: full inside its range, less below, a bit less above."""

    low, _, high = result.range
    if result.count < low:
        return result.count / low if low else 1.0
    if result.count > high:
        return max(ROLE_FLOOR_ABOVE, 1 - ROLE_PENALTY_ABOVE * (result.count - high))
    return 1.0


def _score(analysis):
    """
    Deck score from 0 to 100: lands, colored sources, card roles (Commander)
    and curve, each 0..1 times its weight. Return (score, parts).
    """

    fractions = {}

    difference = abs(analysis.lands - analysis.recommended_lands)
    fractions["lands"] = max(0.0, 1 - LAND_PENALTY * max(0.0, difference - LAND_TOLERANCE))

    judged_colors = [result for result in analysis.colors if result.needed]
    if judged_colors:
        fractions["colors"] = sum(
            max(0.0, 1 - SOURCE_PENALTY * max(0, result.needed - result.sources))
            for result in judged_colors
        ) / len(judged_colors)

    judged_roles = [r for r in analysis.roles if r.range and r.role.key in ROLE_SCORE_WEIGHTS]
    if judged_roles:
        total_weight = sum(ROLE_SCORE_WEIGHTS[r.role.key] for r in judged_roles)
        fractions["roles"] = sum(
            ROLE_SCORE_WEIGHTS[r.role.key] * _role_fraction(r) for r in judged_roles
        ) / total_weight

    good, bad = CURVE_SCORE["commander" if analysis.is_commander else "other"]
    mana_value = analysis.average_mana_value
    fractions["curve"] = min(1.0, max(0.0, (bad - mana_value) / (bad - good)))

    weight_sum = sum(SCORE_WEIGHTS[key] for key in fractions)
    labels = {"lands": "Lands", "colors": "Colored sources", "roles": "Card roles", "curve": "Mana curve"}

    parts = []
    for key in SCORE_WEIGHTS:
        if key in fractions:
            maximum = SCORE_WEIGHTS[key] * 100 / weight_sum
            parts.append((labels[key], fractions[key] * maximum, maximum))

    score = round(sum(points for _, points, _ in parts))
    return score, parts


# ==================================
# ADVICE
# ==================================

def _plural(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


def _advice(analysis):
    """Plain-language findings, problems first."""

    problems, notes, good = [], [], []

    recommended = round(analysis.recommended_lands)
    if analysis.land_state == LOW:
        problems.append(Advice(LOW, (
            f"Only {_plural(analysis.lands, 'land')}: about {recommended} are recommended for an "
            f"average mana value of {analysis.average_mana_value:.2f}"
            f" and {analysis.cheap_ramp_draw} cheap ramp/draw spells. Add "
            f"{_plural(recommended - analysis.lands, 'land')} or more cheap ramp."
        )))
    elif analysis.land_state == HIGH:
        notes.append(Advice(HIGH, (
            f"{_plural(analysis.lands, 'land')}: about {recommended} are recommended. "
            f"You could cut {analysis.lands - recommended} for spells."
        )))
    else:
        good.append(Advice(OK, f"Land count is right ({analysis.lands}, recommended ~{recommended})."))

    if analysis.roles_ready:
        for result in analysis.roles:
            if not result.range:
                continue
            low, typical, high = result.range
            label = result.role.label.lower()
            if result.state == LOW:
                problems.append(Advice(LOW, (
                    f"Few {label}: {result.count} (most decks run {low}–{high}, typically {typical})."
                )))
            elif result.state == HIGH:
                notes.append(Advice(HIGH, (
                    f"Lots of {label}: {result.count} (most decks run {low}–{high})."
                )))

    for result in analysis.colors:
        if result.state == LOW:
            problems.append(Advice(LOW, (
                f"{COLOR_NAMES[result.color]} sources: {result.sources} of ~{result.needed} needed to cast "
                f"{result.demanding_card} on turn {result.demanding_turn} reliably."
            )))
        elif result.state == CLOSE:
            notes.append(Advice(INFO, (
                f"{COLOR_NAMES[result.color]} sources: {result.sources}, slightly below the ~{result.needed} "
                f"recommended for {result.demanding_card} on turn {result.demanding_turn}."
            )))

    curve_limit = HIGH_CURVE["commander" if analysis.is_commander else "other"]
    if analysis.average_mana_value > curve_limit:
        notes.append(Advice(INFO, (
            f"High curve: average mana value {analysis.average_mana_value:.2f}. "
            "More cheap spells or ramp will make it smoother."
        )))

    tutors = next((r for r in analysis.roles if r.role.key == "tutor"), None)
    if tutors and tutors.count >= 5:
        notes.append(Advice(INFO, (
            f"{tutors.count} tutors make the deck very consistent; casual tables may see it as strong."
        )))

    if not problems:
        good.append(Advice(OK, "No problems found in the checks."))

    return problems + notes + good


__all__ = [
    "ROLES", "ROLE_BY_KEY", "COLOR_NAMES", "OK", "LOW", "HIGH", "INFO", "CLOSE",
    "RoleResult", "ColorResult", "Advice", "DeckAnalysis",
    "fetch_mana_data", "land_sources", "analyze_deck", "sources_needed", "color_pips",
]
