"""
Deck analyzer page (sidebar): pick a saved deck and see what it does well
and what it lacks — card roles against reference ranges, the mana base
(colored symbols vs. colored sources, recommended land count) and advice.
The numbers come from services/analysis_service.py.
"""

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from services import analysis_service as analysis
from services import deck_service as decks
from services.card_service import ScryfallError
from services.role_service import roles_ready
from src.ui.decks_page import COLORLESS_COLOR, MANA_COLORS
from src.ui.widgets import mana_pixmap, set_status, styled_panel

STATE_COLORS = {
    analysis.OK: "#4ADE80",
    analysis.LOW: "#FBBF24",
    analysis.HIGH: "#38BDF8",
    analysis.CLOSE: "#FCD34D",
    analysis.INFO: "#A3A9B8",
}

STATE_TEXT = {
    analysis.OK: "In range",
    analysis.LOW: "Below range",
    analysis.HIGH: "Above range",
    analysis.CLOSE: "Slightly low",
    analysis.INFO: "",
}

TRACK_COLOR = QColor("#242833")
BAND_COLOR = QColor(59, 130, 246, 70)
TYPICAL_COLOR = QColor("#60A5FA")
MUTED_COLOR = QColor("#8B92A5")

MANA_SYMBOL_SIZE = 22


def plural(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


def _caption(text):
    label = QLabel(text)
    label.setObjectName("fieldLabel")
    return label


class RangeBar(QWidget):
    """
    A horizontal track with the usual range shaded, a tick at the typical
    value and a dot at the deck's count, colored by its state.
    """

    def __init__(self, parent=None, minimum=0, maximum=None):
        super().__init__(parent)
        self.count = 0
        self.value_range = None
        self.state = analysis.INFO
        # Shown scale; maximum None = fit the range and the count
        self.minimum = minimum
        self.maximum = maximum
        self.setFixedHeight(22)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_data(self, count, value_range, state):
        self.count = count
        self.value_range = value_range
        self.state = state
        self.update()

    def _maximum(self):
        if self.maximum is not None:
            return max(self.maximum, self.count)
        high = self.value_range[2] if self.value_range else 0
        return max(high * 1.5, self.count * 1.15, 4)

    def paintEvent(self, event):

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        margin = 8
        width = self.width() - 2 * margin
        middle = self.height() / 2
        maximum = self._maximum()
        minimum = min(self.minimum, self.count)
        span = max(1, maximum - minimum)

        def x_of(value):
            return margin + width * (min(max(value, minimum), maximum) - minimum) / span

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(TRACK_COLOR)
        painter.drawRoundedRect(QRectF(margin, middle - 3, width, 6), 3, 3)

        if self.value_range:
            low, typical, high = self.value_range
            painter.setBrush(BAND_COLOR)
            painter.drawRoundedRect(QRectF(x_of(low), middle - 5, max(4, x_of(high) - x_of(low)), 10), 4, 4)

            painter.setPen(QPen(TYPICAL_COLOR, 2))
            painter.drawLine(int(x_of(typical)), int(middle - 7), int(x_of(typical)), int(middle + 7))

        color = QColor(STATE_COLORS.get(self.state, "#A3A9B8"))
        painter.setPen(QPen(QColor("#111318"), 2))
        painter.setBrush(color)
        painter.drawEllipse(QRectF(x_of(self.count) - 6, middle - 6, 12, 12))

        painter.end()


class ShareBars(QWidget):
    """
    Two thin bars for one color: share of the deck's colored mana symbols
    (what the spells ask for) and share of its colored sources (what the
    lands give).
    """

    def __init__(self, color, parent=None):
        super().__init__(parent)
        self.color = QColor(color)
        self.pip_share = 0.0
        self.source_share = 0.0
        self.setFixedHeight(34)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_data(self, pip_share, source_share):
        self.pip_share = pip_share
        self.source_share = source_share
        self.update()

    def paintEvent(self, event):

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        font = QFont()
        font.setPixelSize(11)
        painter.setFont(font)

        label_width = 64
        value_width = 40
        bar_width = max(10, self.width() - label_width - value_width)

        rows = [("Symbols", self.pip_share, 1.0), ("Sources", self.source_share, 0.55)]
        for index, (label, share, opacity) in enumerate(rows):
            top = 2 + index * 16

            painter.setPen(MUTED_COLOR)
            painter.drawText(QRectF(0, top, label_width, 14),
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, label)

            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(TRACK_COLOR)
            painter.drawRoundedRect(QRectF(label_width, top + 3, bar_width, 8), 4, 4)

            fill = QColor(self.color)
            fill.setAlphaF(opacity)
            painter.setBrush(fill)
            painter.drawRoundedRect(QRectF(label_width, top + 3, max(0, bar_width * share), 8), 4, 4)

            painter.setPen(QColor("#E8EAF0"))
            painter.drawText(QRectF(label_width + bar_width, top, value_width, 14),
                             Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{share:.0%}")

        painter.end()


class RoleRow(QWidget):
    """
    One card role: name, count, range bar and the cards (hidden until
    "Show cards" is clicked).
    """

    def __init__(self, result, parent=None):
        super().__init__(parent)

        role = result.role
        color = STATE_COLORS.get(result.state, "#A3A9B8")

        name = QLabel(role.label)
        name.setObjectName("roleName")
        name.setToolTip(role.description)

        count = QLabel(str(result.count))
        count.setObjectName("roleCount")
        count.setStyleSheet(f"color: {color};")
        count.setFixedWidth(34)
        count.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        bar = RangeBar()
        bar.set_data(result.count, result.range, result.state)
        # Without a reference range the bar says nothing: leave it out
        bar.setVisible(bool(result.range))

        if result.range:
            low, typical, high = result.range
            detail_text = f"Most decks {low}–{high} · typical {typical}"
            state_text = STATE_TEXT.get(result.state, "")
        else:
            detail_text = role.description
            state_text = ""

        detail = QLabel(detail_text)
        detail.setObjectName("mutedSmall")

        state = QLabel(state_text)
        state.setObjectName("roleState")
        state.setStyleSheet(f"color: {color};")

        self.cards_label = QLabel(", ".join(result.cards) if result.cards else "No cards.")
        self.cards_label.setObjectName("roleCards")
        self.cards_label.setWordWrap(True)
        self.cards_label.setVisible(False)

        self.toggle = QPushButton("Show cards")
        self.toggle.setObjectName("linkButton")
        self.toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle.setEnabled(bool(result.cards))
        self.toggle.clicked.connect(self._toggle_cards)

        top = QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(name)
        top.addStretch()
        top.addWidget(state)
        top.addWidget(count)

        bottom = QHBoxLayout()
        bottom.setSpacing(10)
        bottom.addWidget(detail)
        bottom.addStretch()
        bottom.addWidget(self.toggle)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 6)
        layout.setSpacing(2)
        layout.addLayout(top)
        layout.addWidget(bar)
        layout.addLayout(bottom)
        layout.addWidget(self.cards_label)

    def _toggle_cards(self):
        visible = not self.cards_label.isVisible()
        self.cards_label.setVisible(visible)
        self.toggle.setText("Hide cards" if visible else "Show cards")


class ColorRow(QWidget):
    """
    One color of the mana base: symbol, symbols vs. sources share, and how
    many sources it has against what its most demanding card needs.
    """

    def __init__(self, result, parent=None):
        super().__init__(parent)

        color_hex = MANA_COLORS.get(result.color, COLORLESS_COLOR)

        symbol = QLabel()
        pixmap = mana_pixmap("{" + result.color + "}", MANA_SYMBOL_SIZE)
        if pixmap is not None:
            symbol.setPixmap(pixmap)
        else:
            symbol.setText(result.color)
        symbol.setFixedWidth(MANA_SYMBOL_SIZE + 6)

        name = QLabel(analysis.COLOR_NAMES[result.color])
        name.setObjectName("roleName")

        state_color = STATE_COLORS.get(result.state, "#A3A9B8")
        sources = QLabel(f"{result.sources} sources")
        sources.setObjectName("roleState")
        sources.setStyleSheet(f"color: {state_color};")

        bars = ShareBars(color_hex)
        bars.set_data(result.pip_share, result.source_share)

        if result.needed:
            needed_text = (
                f"~{result.needed} recommended to cast {result.demanding_card} "
                f"on turn {result.demanding_turn} (90 %)"
            )
            if result.state == analysis.OK:
                needed_text = "✓ " + needed_text
        else:
            needed_text = "No card needs only this color."

        needed = QLabel(needed_text)
        needed.setObjectName("mutedSmall")
        needed.setWordWrap(True)
        if result.demanding_cost:
            needed.setToolTip(f"{result.demanding_card}  {result.demanding_cost}")

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(symbol)
        top.addWidget(name)
        top.addStretch()
        top.addWidget(sources)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 6)
        layout.setSpacing(4)
        layout.addLayout(top)
        layout.addWidget(bars)
        layout.addWidget(needed)


class AnalyzerPage(QWidget):

    def __init__(self, background, settings=None, parent=None):
        super().__init__(parent)

        self.background = background
        self.settings = settings
        self.deck = None
        self.entries = []
        self._analysis_id = 0
        # Set if the card roles couldn't be downloaded
        self.roles_error = None

        title = QLabel("Deck analyzer")
        title.setObjectName("pageTitle")

        self.deck_input = QComboBox()
        self.deck_input.setMinimumWidth(300)
        self.deck_input.currentIndexChanged.connect(self._on_deck_selected)

        refresh_button = QPushButton("Analyze again")
        refresh_button.clicked.connect(self.analyze)

        header = QHBoxLayout()
        header.setSpacing(12)
        header.addWidget(title)
        header.addStretch()
        header.addWidget(QLabel("Deck:"))
        header.addWidget(self.deck_input)
        header.addWidget(refresh_button)

        self.status_label = QLabel()
        self.status_label.setObjectName("statusLabel")
        self.status_label.setWordWrap(True)

        # Everything below the header scrolls
        self.content = QWidget()
        self.content.setObjectName("analyzerContent")
        self.content_layout = QVBoxLayout(self.content)
        self.content_layout.setContentsMargins(0, 0, 8, 0)
        self.content_layout.setSpacing(16)

        scroll = QScrollArea()
        scroll.setObjectName("analyzerScroll")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(self.content)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(32, 28, 32, 24)
        layout.setSpacing(12)
        layout.addLayout(header)
        layout.addWidget(self.status_label)
        layout.addWidget(scroll, 1)

        self.reload_decks()

    # ==================================
    # DECKS
    # ==================================

    def reload_decks(self):
        """Fill the deck selector (decks may have changed) and analyze again."""

        saved_id = self.deck.id if self.deck else None
        if saved_id is None and self.settings is not None:
            try:
                saved_id = int(self.settings.value("analyzer_deck_id", 0)) or None
            except (TypeError, ValueError):
                saved_id = None

        self.deck_input.blockSignals(True)
        self.deck_input.clear()
        for deck in decks.get_decks():
            self.deck_input.addItem(f"{deck.name}  ·  {decks.format_label(deck.format)}", deck.id)
        index = self.deck_input.findData(saved_id)
        self.deck_input.setCurrentIndex(index if index >= 0 else 0)
        self.deck_input.blockSignals(False)

        self._on_deck_selected()

    def _on_deck_selected(self):

        deck_id = self.deck_input.currentData()

        if deck_id is None:
            self.deck = None
            self.entries = []
            self._clear_content()
            message = QLabel("Create a deck in the Decks page to analyze it here.")
            message.setObjectName("mutedLabel")
            self.content_layout.addWidget(message)
            self.content_layout.addStretch()
            set_status(self.status_label, "")
            return

        if self.settings is not None:
            self.settings.setValue("analyzer_deck_id", deck_id)

        self.analyze()

    # ==================================
    # ANALYSIS
    # ==================================

    def analyze(self):
        """
        Read the deck and fetch its lands' colors (network, background),
        then draw the analysis.
        """

        deck_id = self.deck_input.currentData()
        if deck_id is None:
            return

        self.deck = decks.get_deck(deck_id)
        if self.deck is None:
            self.reload_decks()
            return

        self.entries = decks.get_deck_cards(deck_id)

        self._analysis_id += 1
        analysis_id = self._analysis_id
        entries = self.entries

        set_status(self.status_label, "Analyzing…", "info")

        self.background.run(
            lambda: analysis.fetch_mana_data(entries),
            on_success=lambda produced: self._show_analysis(analysis_id, produced),
            on_error=lambda error: self._on_mana_data_error(analysis_id, error),
        )

    def _on_mana_data_error(self, analysis_id, error):

        if analysis_id != self._analysis_id:
            return

        self._show_analysis(analysis_id, {})

        if isinstance(error, ScryfallError):
            set_status(
                self.status_label,
                "Couldn't reach Scryfall: land colors are estimated from their land types.",
                "error",
            )
        else:
            set_status(self.status_label, f"Couldn't read the lands' colors: {error}", "error")

    def _show_analysis(self, analysis_id, produced):

        if analysis_id != self._analysis_id or self.deck is None:
            return

        self._clear_content()

        # Without the card roles the land count and the checks would be wrong
        if not roles_ready():
            if self.roles_error:
                text, state = (
                    f"Couldn't download the card roles from Scryfall ({self.roles_error}). "
                    "Restart the app with an internet connection to try again.", "error")
            else:
                text, state = (
                    "Downloading card roles from Scryfall (only the first time, about a minute)… "
                    "The analysis will appear when it finishes.", "info")
            set_status(self.status_label, text, state)
            self.content_layout.addStretch()
            return

        result = analysis.analyze_deck(self.deck.format, self.entries, produced)
        if self.status_label.property("state") != "error":
            set_status(self.status_label, "")

        if not result.card_count:
            message = QLabel("This deck has no cards yet.")
            message.setObjectName("mutedLabel")
            self.content_layout.addWidget(message)
            self.content_layout.addStretch()
            return

        self.content_layout.addWidget(self._build_summary(result))

        columns = QHBoxLayout()
        columns.setSpacing(16)

        left = QVBoxLayout()
        left.setSpacing(16)
        left.addWidget(self._build_advice(result))
        left.addWidget(self._build_roles(result))
        left.addStretch()

        right = QVBoxLayout()
        right.setSpacing(16)
        right.addWidget(self._build_lands(result))
        right.addWidget(self._build_colors(result))
        right.addStretch()

        columns.addLayout(left, 3)
        columns.addLayout(right, 2)

        self.content_layout.addLayout(columns)
        self.content_layout.addStretch()

    def on_roles_ready(self):
        """The card roles finished downloading: analyze again."""

        self.roles_error = None
        if self.deck is not None:
            self.analyze()

    def on_roles_error(self, error):
        """The card roles couldn't be downloaded (old ones are kept if any)."""

        self.roles_error = str(error)
        if self.deck is not None:
            self.analyze()

    def _clear_content(self):

        def clear(layout):
            while layout.count():
                item = layout.takeAt(0)
                widget = item.widget()
                if widget is not None:
                    widget.hide()
                    widget.setParent(None)
                    widget.deleteLater()
                elif item.layout() is not None:
                    clear(item.layout())

        clear(self.content_layout)

    # ==================================
    # PANELS
    # ==================================

    def _build_summary(self, result):

        name = QLabel(self.deck.name)
        name.setObjectName("deckTitle")

        commanders = [e.name for e in self.entries if e.section == "commander"]
        parts = [decks.format_label(self.deck.format)]
        if commanders:
            parts.append(" + ".join(commanders))
        parts += [
            plural(result.card_count, "card"),
            f"{plural(result.lands, 'land')}",
            f"average mana value {result.average_mana_value:.2f}",
        ]
        info = QLabel("  ·  ".join(parts))
        info.setObjectName("mutedLabel")
        info.setWordWrap(True)

        passed, total = result.checks
        score = QLabel(f"{passed} / {total} checks passed")
        score.setObjectName("analysisScore")
        ratio = passed / total if total else 1
        score.setProperty("state", "good" if ratio >= 0.8 else "fair" if ratio >= 0.5 else "poor")

        text = QVBoxLayout()
        text.setSpacing(4)
        text.addWidget(name)
        text.addWidget(info)

        layout = QHBoxLayout()
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(16)
        layout.addLayout(text, 1)
        layout.addWidget(score, 0, Qt.AlignmentFlag.AlignVCenter)

        return styled_panel("statsPanel", layout)

    def _build_advice(self, result):

        layout = QVBoxLayout()
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(8)
        layout.addWidget(_caption("WHAT TO LOOK AT"))

        for item in result.advice:
            color = STATE_COLORS.get(item.state, "#A3A9B8")
            bullet = QLabel("●")
            bullet.setStyleSheet(f"color: {color}; font-size: 10px;")
            bullet.setFixedWidth(14)
            bullet.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
            bullet.setContentsMargins(0, 4, 0, 0)

            text = QLabel(item.text)
            text.setObjectName("adviceText")
            text.setWordWrap(True)

            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(bullet)
            row.addWidget(text, 1)
            layout.addLayout(row)

        return styled_panel("statsPanel", layout)

    def _build_roles(self, result):

        layout = QVBoxLayout()
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(4)

        caption = "CARD ROLES"
        if not result.is_commander:
            caption += "  (REFERENCE RANGES ONLY FOR COMMANDER)"
        layout.addWidget(_caption(caption))

        for role_result in result.roles:
            layout.addWidget(RoleRow(role_result))

        note = QLabel(
            "Roles from Scryfall's card tags; a card can have several. "
            "Ranges: what most real decks run (Playgroup.gg data) — a guide, not a rule."
        )
        note.setObjectName("mutedSmall")
        note.setWordWrap(True)
        layout.addSpacing(6)
        layout.addWidget(note)

        return styled_panel("statsPanel", layout)

    def _build_lands(self, result):

        recommended = round(result.recommended_lands)
        color = STATE_COLORS.get(result.land_state, "#A3A9B8")

        count = QLabel(str(result.lands))
        count.setObjectName("landCount")
        count.setStyleSheet(f"color: {color};")

        label = QLabel("lands")
        label.setObjectName("mutedLabel")

        recommended_label = QLabel(f"Recommended ~{recommended}")
        recommended_label.setObjectName("roleName")

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(count)
        top.addWidget(label, 0, Qt.AlignmentFlag.AlignBottom)
        top.addStretch()
        top.addWidget(recommended_label)

        bar = RangeBar(minimum=recommended - 12, maximum=recommended + 8)
        low = recommended - 2
        bar.set_data(result.lands, (low, recommended, recommended + 2), result.land_state)

        formula = (
            f"Frank Karsten's formula: average mana value {result.average_mana_value:.2f}, "
            f"{plural(result.cheap_ramp_draw, 'cheap ramp/draw spell')} (mana value ≤ 2)."
        )
        if result.land_range:
            formula += f" Most Commander decks run {result.land_range[0]}–{result.land_range[2]}."
        explanation = QLabel(formula)
        explanation.setObjectName("mutedSmall")
        explanation.setWordWrap(True)

        layout = QVBoxLayout()
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(6)
        layout.addWidget(_caption("LANDS"))
        layout.addLayout(top)
        layout.addWidget(bar)
        layout.addWidget(explanation)

        return styled_panel("statsPanel", layout)

    def _build_colors(self, result):

        layout = QVBoxLayout()
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(4)
        layout.addWidget(_caption("COLORED MANA"))

        if not result.colors:
            message = QLabel("Colorless deck: no colored mana needed.")
            message.setObjectName("mutedLabel")
            layout.addWidget(message)
        else:
            for color_result in result.colors:
                layout.addWidget(ColorRow(color_result))

            note = QLabel(
                "Symbols: share of the colored mana symbols in your spells. "
                "Sources: share of the lands that make each color. Recommended sources: "
                "enough to cast the most demanding card of the color on curve 90 % of the time "
                "when you hit your land drops."
            )
            note.setObjectName("mutedSmall")
            note.setWordWrap(True)
            layout.addSpacing(6)
            layout.addWidget(note)

        return styled_panel("statsPanel", layout)
