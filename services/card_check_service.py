"""
"Check a card" of the deck analyzer (network: background thread): is a card
the user has in mind a good idea for the deck, and which cards could leave
to make room for it?

First the rules (legality, colors, copies): breaking one rejects the card.
Then points for and against: how many similar decks play it (or how popular
it is, without them), whether the deck needs what it does, its cost and
whether the lands can cast it. The total gives the verdict, and every point
is explained. A card that isn't better than anything it could replace is
rejected too.
"""

from dataclasses import dataclass, field
from math import log10

from models.deck import DeckCard
from services import analysis_service as analysis
from services.bracket_service import estimate_bracket
from services.card_service import is_basic_land, search_card
from services.deck_service import copy_limit, deck_size, format_label, is_commander_format, type_group
from services.recommendation_service import HIGH_MANA_VALUE, KEEP_SHARE, MIN_SHARE, ranked_deck_cards
from services.role_service import card_roles
from services.similar_decks_service import ArchidektError, Cancelled, card_key, find_similar_decks

GOOD, POSSIBLE, REJECTED = "good", "possible", "rejected"
PRO, CON, NEUTRAL = "pro", "con", "neutral"

# Points from which a card is recommended; below zero it is rejected
GOOD_POINTS = 2

# Below this % of similar decks a card is a rarity with this commander
RARE_SHARE = 3

# Chance of casting it on curve below which its colors are a problem
MIN_CAST_CHANCE = 0.75

# 60-card decks: this much above the average mana value is out of place
MAX_ABOVE_AVERAGE = 3

MAX_REPLACEMENTS = 5


@dataclass
class Replacement:
    """A card of the deck (entry) that could leave, and why."""

    entry: DeckCard
    reason: str
    share: float = None


@dataclass
class CardCheck:
    """
    verdict: GOOD, POSSIBLE or REJECTED; headline: it in one sentence.
    reasons: [(PRO | CON | NEUTRAL, text)]. room: free slots in the deck.
    similar_decks: decks compared (0 = none); warning: why they couldn't be.
    """

    card: object
    verdict: str
    headline: str
    reasons: list = field(default_factory=list)
    replacements: list = field(default_factory=list)
    room: int = 0
    share: float = None
    similar_decks: int = 0
    warning: str = ""


def _roles_of(card):
    """Role keys of a card, counted like the analysis does."""

    roles = card_roles(card.name) & set(analysis.ROLE_BY_KEY)
    if "ramp" in roles or type_group(card) == "Lands":
        roles.discard("tutor")
    return roles


def _join(words):
    """"a", "a and b", "a, b and c"."""

    words = list(words)
    return " and ".join([", ".join(words[:-1]), words[-1]] if len(words) > 1 else words)


def _role_names(keys):
    return _join(role.label.lower() for role in analysis.ROLES if role.key in keys)


# ==================================
# RULES
# ==================================

def _broken_rule(card, deck_format, deck_cards):
    """Why the card can't be in this deck, or None."""

    label = format_label(deck_format)
    commander = is_commander_format(deck_format)

    legality = card.legalities.get(deck_format)
    if legality == "banned":
        return f"{card.name} is banned in {label}."
    if legality not in (None, "legal", "restricted"):
        return f"{card.name} is not legal in {label}."

    counted = [
        entry for entry in deck_cards
        if entry.section in (("commander", "main") if commander else ("main", "sideboard"))
    ]
    copies = sum(entry.quantity for entry in counted if card_key(entry.name) == card_key(card.name))
    limit = copy_limit(card, deck_format)
    if limit is not None and copies >= limit:
        if limit == 1:
            return f"{card.name} is already in the deck, and only one copy is allowed."
        return f"The deck already has {copies} copies of {card.name}, the maximum allowed."

    playing = [entry for entry in deck_cards if entry.section in ("commander", "main")]
    colors = analysis.deck_color_set(playing)

    if commander and any(entry.section == "commander" for entry in playing):
        outside = set(card.color_identity) - colors
        if outside:
            names = _color_names(outside)
            return f"{card.name} is outside your commander's color identity ({names})."
    elif colors:
        outside = set(analysis.strict_pips((card.mana_cost or "").split(" // ")[0])) - colors
        if outside:
            return f"{card.name} needs {_color_names(outside)} mana and your deck doesn't play that color."

    return None


def _color_names(colors):
    return _join(analysis.COLOR_NAMES[c].lower() for c in analysis.WUBRG if c in colors)


# ==================================
# POINTS
# ==================================

def _popularity(card, similar, commander):
    """(points, reason) for how much the card is played."""

    if is_basic_land(card):
        return 0, (NEUTRAL, "Basic lands are free and always available.")

    if similar:
        share = similar.share(card.name)
        text = f"{share:.0f}% of the {similar.deck_count} similar decks play it"
        if share >= KEEP_SHARE:
            return 3, (PRO, f"{text}: a staple with your commander.")
        if share >= 25:
            return 2, (PRO, f"{text}: a common choice with your commander.")
        if share >= MIN_SHARE:
            return 1, (PRO, f"{text}: some players like it.")
        if share >= RARE_SHARE:
            return 0, (NEUTRAL, f"Only {text}.")
        return -2, (CON, f"Almost no similar deck plays it ({share:.0f}% of {similar.deck_count}). "
                         "If it's a very recent card, there may not have been time.")

    # EDHREC's rank only says something about Commander
    if not commander:
        return 0, (NEUTRAL, "There are no similar decks to compare with in this format: "
                            "only its rules, cost and colors are checked.")

    rank = card.edhrec_rank
    if rank is None or rank > 10000:
        return -1, (CON, "It's rarely played in Commander in general.")
    if rank <= 500:
        return 2, (PRO, f"One of the most played cards in Commander (number {rank} on EDHREC).")
    if rank <= 3000:
        return 1, (PRO, f"Quite played in Commander in general (number {rank} on EDHREC).")
    return 0, (NEUTRAL, f"Not very played in Commander in general (number {rank} on EDHREC).")


def _need(card, result, roles):
    """[(points, reason)] for what the card does and what the deck needs."""

    if type_group(card) == "Lands":
        found = []
        recommended = round(result.recommended_lands)
        if result.land_state == analysis.LOW:
            found.append((2, (PRO, f"You're short of lands: {result.lands}, about {recommended} recommended.")))
        elif result.land_state == analysis.HIGH:
            found.append((-1, (CON, f"You already have plenty of lands: {result.lands}, "
                                    f"about {recommended} recommended.")))
        short = {c.color for c in result.colors if c.state in (analysis.LOW, analysis.CLOSE)}
        helps = short & set(card.produced_mana)
        if helps:
            found.append((1, (PRO, f"It makes {_color_names(helps)} mana, which your deck is short of.")))
        return found

    judged = {r.role.key: r for r in result.roles if r.range and r.role.key in roles}
    low = {key for key, r in judged.items() if r.state == analysis.LOW}
    high = {key for key, r in judged.items() if r.state == analysis.HIGH}

    if low:
        return [(2, (PRO, f"Your deck is short of {_role_names(low)}, and this card gives it."))]
    if judged and high == set(judged):
        return [(-1, (CON, f"You already have more than enough {_role_names(high)}."))]
    if judged:
        return [(0, (NEUTRAL, f"It gives {_role_names(set(judged) - high)}, which your deck already covers."))]
    if result.is_commander and not roles:
        return [(0, (NEUTRAL, "It has none of the usual roles (ramp, draw, removal…): "
                              "it only makes sense if it helps your game plan."))]
    return []


def _cost(card, result):
    """[(points, reason)] for its mana value and colors."""

    if type_group(card) == "Lands":
        return []

    found = []
    mana_value = card.cmc or 0
    limit = analysis.HIGH_CURVE["commander" if result.is_commander else "other"]

    if result.average_mana_value > limit:
        average = f"average mana value {result.average_mana_value:.2f}"
        if mana_value >= HIGH_MANA_VALUE:
            found.append((-1, (CON, f"It costs {mana_value:.0f} and your deck is already expensive ({average}).")))
        elif mana_value <= 2:
            found.append((1, (PRO, f"It's cheap, and your deck is rather expensive ({average}).")))

    if not result.is_commander and mana_value >= result.average_mana_value + MAX_ABOVE_AVERAGE:
        found.append((-1, (CON, f"It costs {mana_value:.0f}, much more than the rest of the deck "
                                f"(average mana value {result.average_mana_value:.2f}).")))

    # Color with the worst chance of being castable on curve
    sources = {color.color: color.sources for color in result.colors}
    turn = max(1, min(analysis.MAX_TURN, int(mana_value)))
    chances = []
    if result.lands:
        for color, pips in analysis.strict_pips((card.mana_cost or "").split(" // ")[0]).items():
            chances.append((analysis.cast_probability(
                result.library_size, result.lands, min(sources.get(color, 0), result.lands),
                pips, turn, result.is_commander,
            ), color))
    if chances and min(chances)[0] < MIN_CAST_CHANCE:
        chance, color = min(chances)
        found.append((-1, (CON, f"Hard to cast: with {sources.get(color, 0)} {_color_names({color})} sources you'd "
                                f"have its colors on turn {turn} only {chance * 100:.0f}% of the time.")))

    return found


def _bracket_change(card, deck_cards):
    """(points, reason) if the card moves the deck to a higher bracket, else None."""

    before = estimate_bracket(deck_cards)
    after = estimate_bracket(deck_cards + [DeckCard(None, "main", card)])
    if before is None or after is None or after.bracket <= before.bracket:
        return None

    return -1, (CON, f"It would move your deck from {before.short_label} to {after.short_label}.")


# ==================================
# REPLACEMENTS
# ==================================

def _strength(name, rank, similar):
    """
    0-100, how good a card is for the deck: % of similar decks that play it
    (EDHREC's rank breaks ties), or its rank alone without similar decks.
    """

    general = max(0.0, 100 * (1 - log10(max(rank, 1)) / 4.5)) if rank else 0.0
    return similar.share(name) + general / 100 if similar else general


def _find_replacements(card, roles, deck_cards, result, similar, fills_need):
    """
    Cards of the main deck weaker than the proposed one, best swaps first:
    the ones that do the same, that the deck has too many of or that
    similar decks don't play. Never the only ones covering something the
    deck is short of.
    """

    ranks = ranked_deck_cards(deck_cards) if result.is_commander else {}
    strength = _strength(card.name, card.edhrec_rank, similar)
    if fills_need:
        # What the deck lacks is worth more than a card nobody plays
        strength = max(strength, MIN_SHARE)

    is_land = type_group(card) == "Lands"
    states = {r.role.key: r.state for r in result.roles if r.range}
    land_colors = {color.color: color for color in result.colors}
    found = []

    for entry in deck_cards:
        other = entry.card
        if entry.section != "main" or card_key(other.name) == card_key(card.name):
            continue

        # Lands for lands and spells for spells, unless the land count is off
        other_is_land = type_group(other) == "Lands"
        if other_is_land and (result.land_state == analysis.LOW or
                              (not is_land and result.land_state != analysis.HIGH)):
            continue
        if not other_is_land and is_land and result.land_state != analysis.LOW:
            continue

        basic = is_basic_land(other)
        weakness = 0.0 if basic else _strength(other.name, ranks.get(entry.id), similar)
        if result.is_commander and (weakness >= strength or (similar and weakness >= KEEP_SHARE)):
            continue

        reasons = []
        points = (strength - weakness) / 20 if result.is_commander else 0

        if basic:
            colors = {c for name, c in analysis.BASIC_LAND_TYPES.items() if name in (other.type_line or "")}
            made = [land_colors[c] for c in colors if c in land_colors]
            if any(c.state in (analysis.LOW, analysis.CLOSE) for c in made) and not colors <= set(card.produced_mana):
                continue
            spare = [c for c in made if c.needed and c.sources > c.needed]
            if spare:
                points += 2
                reasons.append(f"you have {_color_names({c.color for c in spare})} sources to spare")
            else:
                reasons.append("a basic land")
        else:
            other_roles = _roles_of(other)
            if any(states.get(key) == analysis.LOW for key in other_roles - roles):
                continue

            same = other_roles & roles
            if same:
                points += 2
                reasons.append(f"also {_role_names(same)}")
            extra = {key for key in other_roles - same if states.get(key) == analysis.HIGH}
            if extra:
                points += 1.5
                reasons.append(f"you have {_role_names(extra)} to spare")

        if not is_land and not other_is_land:
            difference = (other.cmc or 0) - (card.cmc or 0)
            if abs(difference) <= 1:
                points += 1
                reasons.append("similar cost")
            elif difference > 1:
                points += 0.5
                reasons.append(f"costs {difference:.0f} more")
            if type_group(other) == type_group(card):
                points += 0.5

        if result.is_commander and not similar and not basic:
            reasons.append("less played in Commander")

        # Without anything to compare with, only cards that do the same
        if not result.is_commander and not other_is_land and not other_roles & roles:
            continue

        text = ", ".join(reasons) or "less played in similar decks"
        found.append((points, Replacement(
            entry, text[0].upper() + text[1:],
            similar.share(other.name) if similar and not basic else None,
        )))

    found.sort(key=lambda item: -item[0])
    return [replacement for _, replacement in found[:MAX_REPLACEMENTS]]


# ==================================
# CHECK
# ==================================

def evaluate_card(card, deck_format, deck_cards, result, similar=None):
    """The CardCheck of a card that doesn't break any rule."""

    roles = _roles_of(card)
    need = _need(card, result, roles)

    scored = [_popularity(card, similar, result.is_commander)]
    scored += need + _cost(card, result)
    if result.is_commander:
        change = _bracket_change(card, deck_cards)
        if change:
            scored.append(change)

    points = sum(value for value, _ in scored)
    # The most important first
    reasons = [reason for _, reason in sorted(scored, key=lambda item: -abs(item[0]))]

    check = CardCheck(
        card, POSSIBLE, "", reasons,
        room=max(0, deck_size(deck_format) - result.card_count),
        share=similar.share(card.name) if similar else None,
        similar_decks=similar.deck_count if similar else 0,
    )

    if points < 0:
        check.verdict = REJECTED
        check.headline = f"Better not: {card.name} wouldn't improve this deck."
        return check

    fills_need = any(value > 0 for value, _ in need)
    check.replacements = _find_replacements(card, roles, deck_cards, result, similar, fills_need)

    if not check.replacements and not check.room and result.is_commander:
        check.verdict = REJECTED
        check.headline = f"Better not: {card.name} isn't better than any card it could replace."
        return check

    if points >= GOOD_POINTS:
        check.verdict = GOOD
        check.headline = f"Good idea: {card.name} fits this deck."
    else:
        check.headline = f"It could work, but {card.name} isn't a clear improvement."
    return check


def check_card(name, deck_format, deck_cards, result,
               on_progress=lambda done, total: None, is_cancelled=lambda: False):
    """
    Look the card up by name and judge it for the deck (result: its
    DeckAnalysis). Return a CardCheck, or None if there is no such card.
    Raise ScryfallError on connection problems, Cancelled if cancelled.
    """

    card = search_card(name)
    if card is None:
        return None

    broken = _broken_rule(card, deck_format, deck_cards)
    if broken:
        return CardCheck(card, REJECTED, broken)

    similar, warning = None, ""
    if result.is_commander:
        try:
            similar = find_similar_decks(deck_cards, on_progress, is_cancelled)
        except ArchidektError as error:
            warning = str(error)

    if is_cancelled():
        raise Cancelled()

    check = evaluate_card(card, deck_format, deck_cards, result, similar)
    check.warning = warning
    return check


__all__ = [
    "GOOD", "POSSIBLE", "REJECTED", "PRO", "CON", "NEUTRAL", "Cancelled", "CardCheck",
    "Replacement", "check_card", "evaluate_card",
]
