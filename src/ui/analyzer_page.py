"""
Deck analyzer page (sidebar): pick a saved deck and see what it does well
and what it lacks — card roles against reference ranges, the mana base
(colored symbols vs. colored sources, recommended land count) and advice.
The numbers come from services/analysis_service.py.
"""

import threading
from html import escape

from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtGui import QColor, QCursor, QFont, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QGridLayout,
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
from services import recommendation_service as recommend
from services.card_service import ScryfallError
from services.image_service import load_card_image, to_pixmap
from services.price_service import format_money
from services.role_service import roles_ready
from src.ui.card_check_panel import CardCheckPanel
from src.ui.decks_page import COLORLESS_COLOR, MANA_COLORS
from src.ui.loading_panel import LoadingPanel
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
CARD_MANA_SIZE = 16
# Same width for every price, so the percentages line up
PRICE_WIDTH = 62

ADD_COLOR = "#4ADE80"
CUT_COLOR = "#FBBF24"

# Card preview shown when the mouse is over a recommended card
PREVIEW_WIDTH = 244
PREVIEW_HEIGHT = 340
PREVIEW_TEXT_WIDTH = 260
PREVIEW_OFFSET = 18
# Background of the preview: dark and almost opaque, so the text of the
# page below doesn't mix with the card's text; plus a soft shadow around it
PREVIEW_BACKGROUND = QColor(14, 16, 21, 250)
PREVIEW_BORDER = QColor("#3A4050")
PREVIEW_RADIUS = 12
PREVIEW_SHADOW = 12

# Score badge: good from here, fair from here, poor below
SCORE_GOOD = 80
SCORE_FAIR = 60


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
        # Only hide, never setVisible(True): the bar has no parent yet, so
        # showing it here would flash it on screen as a separate window
        if not result.range:
            bar.hide()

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


class CardPreview(QFrame):
    """
    Floating card preview (image + name, type and rules text) shown next to
    the mouse while it is over a recommended card. The image is downloaded
    in the background the first time and kept in memory.
    """

    def __init__(self, background, parent=None):
        super().__init__(parent, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint)

        self.background = background
        self.setObjectName("cardPreview")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        # Rounded corners without the square window behind them
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        # {image url: QPixmap}
        self._pixmaps = {}
        self._card = None
        self._image_id = 0

        self.image_label = QLabel()
        self.image_label.setObjectName("cardPreviewImage")
        self.image_label.setFixedSize(PREVIEW_WIDTH, PREVIEW_HEIGHT)
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.text_label = QLabel()
        self.text_label.setObjectName("cardPreviewText")
        self.text_label.setWordWrap(True)
        self.text_label.setTextFormat(Qt.TextFormat.RichText)
        self.text_label.setFixedWidth(PREVIEW_TEXT_WIDTH)
        self.text_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

        layout = QHBoxLayout(self)
        # Room around the panel for the shadow
        shadow = PREVIEW_SHADOW
        layout.setContentsMargins(12 + shadow, 12 + shadow, 14 + shadow, 12 + shadow)
        layout.setSpacing(14)
        layout.addWidget(self.image_label, 0, Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self.text_label, 0, Qt.AlignmentFlag.AlignTop)

    def paintEvent(self, event):
        """
        The background is painted here (not by the stylesheet) because the
        window itself is transparent around the rounded corners.
        """

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)

        panel = QRectF(self.rect()).adjusted(
            PREVIEW_SHADOW, PREVIEW_SHADOW, -PREVIEW_SHADOW, -PREVIEW_SHADOW
        )

        # Soft shadow: rings that fade out away from the panel
        for step in range(PREVIEW_SHADOW, 0, -2):
            shade = QColor(0, 0, 0, int(70 * (1 - step / PREVIEW_SHADOW) ** 2) + 6)
            painter.setBrush(shade)
            painter.drawRoundedRect(
                panel.adjusted(-step, -step + 2, step, step + 2),
                PREVIEW_RADIUS + step, PREVIEW_RADIUS + step,
            )

        painter.setBrush(PREVIEW_BACKGROUND)
        painter.setPen(QPen(PREVIEW_BORDER, 1))
        painter.drawRoundedRect(panel, PREVIEW_RADIUS, PREVIEW_RADIUS)
        painter.end()

    def show_card(self, card):

        self._card = card
        self._image_id += 1
        image_id = self._image_id

        text = f"<b style='font-size:15px'>{escape(card.name)}</b>"
        if card.mana_cost:
            text += f"<br><span style='color:#8B92A5'>{escape(card.mana_cost)}</span>"
        text += f"<br><br>{escape(card.type_line or '')}"
        if card.oracle_text:
            text += "<br><br>" + escape(card.oracle_text).replace("\n", "<br>")
        self.text_label.setText(text)

        url = card.image_url
        if url and url in self._pixmaps:
            self.image_label.setPixmap(self._pixmaps[url])
        else:
            self.image_label.clear()
            self.image_label.setText("Loading image…" if url else "No image")
            if url:
                self.background.run(
                    lambda: load_card_image(url, PREVIEW_WIDTH, PREVIEW_HEIGHT),
                    on_success=lambda image: self._on_image(image_id, url, image),
                )

        self.adjustSize()
        self.move_to(QCursor.pos())
        self.show()
        self.raise_()

    def _on_image(self, image_id, url, image):

        if image is None:
            return

        pixmap = to_pixmap(image)
        self._pixmaps[url] = pixmap

        # The mouse may already be over another card
        if image_id == self._image_id and self.isVisible():
            self.image_label.setPixmap(pixmap)

    def move_to(self, position):
        """Next to the mouse, flipped to the other side near the screen edges."""

        screen = QGuiApplication.screenAt(position) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        size = self.sizeHint()

        x = position.x() + PREVIEW_OFFSET
        y = position.y() + PREVIEW_OFFSET
        if x + size.width() > area.right():
            x = position.x() - PREVIEW_OFFSET - size.width()
        if y + size.height() > area.bottom():
            y = max(area.top(), area.bottom() - size.height())

        self.move(QPoint(max(area.left(), x), y))

    def hide_card(self, card=None):
        """Hide the preview (only if it still shows `card`, when given)."""

        if card is None or card is self._card:
            self._image_id += 1
            self.hide()


class RecommendLine(QWidget):
    """A recommended card row that shows the card preview while hovered."""

    def __init__(self, card, preview, parent=None):
        super().__init__(parent)
        self.card = card
        self.preview = preview
        self.setObjectName("recommendLine")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMouseTracking(True)

    def enterEvent(self, event):
        self.preview.show_card(self.card)
        super().enterEvent(event)

    def mouseMoveEvent(self, event):
        if self.preview.isVisible():
            self.preview.move_to(event.globalPosition().toPoint())
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self.preview.hide_card(self.card)
        super().leaveEvent(event)

    def hideEvent(self, event):
        # Rebuilt or hidden page: don't leave the preview floating
        self.preview.hide_card(self.card)
        super().hideEvent(event)


class AnalyzerPage(QWidget):

    def __init__(self, background, settings=None, get_currency=None, parent=None):
        super().__init__(parent)

        self.background = background
        self.settings = settings
        self.get_currency = get_currency or (lambda: "EUR")
        self.deck = None
        self.entries = []
        self.result = None
        self._analysis_id = 0

        # Last recommendations: kept while the deck doesn't change
        self.recommendations = None
        self._recommend_key = None
        self._recommend_id = 0

        # While they are being prepared: event that stops the search, its
        # last progress and the animation on screen
        self._recommend_cancel = None
        self._recommend_progress = None
        self.loading_panel = None
        QApplication.instance().aboutToQuit.connect(self._stop_recommending)

        # Floating card image for the recommended cards
        self.card_preview = CardPreview(background, self)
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

        # "Recommend changes" with a price limit per proposed card
        self.price_input = QComboBox()
        self.price_input.setMinimumWidth(140)
        self.price_input.setToolTip("Most expensive card the recommendations may propose")
        self._fill_price_limits()
        self.price_input.currentIndexChanged.connect(self._on_price_limit_changed)

        self.recommend_button = QPushButton("Recommend changes")
        self.recommend_button.setObjectName("primaryButton")
        self.recommend_button.setEnabled(False)
        self.recommend_button.clicked.connect(self.recommend_changes)

        price_caption = QLabel("Max price per card:")
        price_caption.setObjectName("mutedLabel")

        status_row = QHBoxLayout()
        status_row.setSpacing(10)
        status_row.addWidget(self.status_label, 1)
        status_row.addWidget(price_caption)
        status_row.addWidget(self.price_input)
        status_row.addWidget(self.recommend_button)

        # Everything below the header scrolls
        self.content = QWidget()
        self.content.setObjectName("analyzerContent")
        self.content_layout = QVBoxLayout(self.content)
        self.content_layout.setContentsMargins(0, 0, 8, 0)
        self.content_layout.setSpacing(16)

        # "Check a card": kept between analyses (with its text and answer),
        # hidden while there is no analysis
        self.card_check = CardCheckPanel(background, self._card_line, self.content)
        self.card_check.hide()

        scroll = QScrollArea()
        scroll.setObjectName("analyzerScroll")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(self.content)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(32, 28, 32, 24)
        layout.setSpacing(12)
        layout.addLayout(header)
        layout.addLayout(status_row)
        layout.addWidget(scroll, 1)

        self.reload_decks()

    # ==================================
    # DECKS
    # ==================================

    def _fill_price_limits(self):
        """Price limits in the current currency; keeps the chosen one."""

        saved = self.price_input.currentData() if self.price_input.count() else None
        if not self.price_input.count() and self.settings is not None:
            try:
                saved = float(self.settings.value("recommend_max_price", 0)) or None
            except (TypeError, ValueError):
                saved = None

        currency = self.get_currency()
        self.price_input.blockSignals(True)
        self.price_input.clear()
        for limit in recommend.PRICE_LIMITS:
            text = "No limit" if limit is None else f"Up to {format_money(limit, currency)}"
            self.price_input.addItem(text, limit)
        index = self.price_input.findData(saved)
        self.price_input.setCurrentIndex(index if index >= 0 else 0)
        self.price_input.blockSignals(False)

    def _on_price_limit_changed(self):

        if self.settings is not None:
            self.settings.setValue("recommend_max_price", self.price_input.currentData() or 0)

        # Shown recommendations were for another limit: look again
        if self.recommendations is not None or self._recommend_cancel is not None:
            self.recommend_changes()

    def reload_decks(self):
        """Fill the deck selector (decks may have changed) and analyze again."""

        # The currency may have changed in the collection page
        self._fill_price_limits()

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
            self._stop_recommending()
            self.deck = None
            self.entries = []
            self.result = None
            self.recommend_button.setEnabled(False)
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

        # Recommendations stay only while the deck (and the limit) are the same
        if self._recommend_key != self._recommendation_key():
            self.recommendations = None
            self._stop_recommending()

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
        self.result = None
        self.recommend_button.setEnabled(False)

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

        self.result = result
        self.recommend_button.setEnabled(self._recommend_cancel is None)

        self.content_layout.addWidget(self._build_summary(result))

        self.card_check.set_deck(
            (self.deck.id, self._recommendation_key()), self.deck, self.entries, result, self.get_currency())
        self.content_layout.addWidget(self.card_check)
        self.card_check.show()

        # Placeholder where the recommendations go
        self.recommend_box = QVBoxLayout()
        self.recommend_box.setSpacing(0)
        self.content_layout.addLayout(self.recommend_box)
        if self._recommend_cancel is not None:
            self._show_loading()
        elif self.recommendations is not None:
            self._show_recommendations()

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

        # This one is reused, not deleted
        self.content_layout.removeWidget(self.card_check)
        self.card_check.hide()

        clear(self.content_layout)
        self.loading_panel = None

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
        score = QLabel(f"{result.score}/100")
        score.setObjectName("analysisScore")
        score.setAlignment(Qt.AlignmentFlag.AlignCenter)
        state = "good" if result.score >= SCORE_GOOD else "fair" if result.score >= SCORE_FAIR else "poor"
        score.setProperty("state", state)
        score.setToolTip("<br>".join(
            f"{label}: <b>{points:.0f}</b> / {maximum:.0f}" for label, points, maximum in result.score_parts
        ))

        checks = QLabel(f"{passed} / {total} checks passed")
        checks.setObjectName("mutedSmall")
        checks.setAlignment(Qt.AlignmentFlag.AlignCenter)

        score_box = QVBoxLayout()
        score_box.setSpacing(4)
        score_box.addWidget(score)
        score_box.addWidget(checks)

        text = QVBoxLayout()
        text.setSpacing(4)
        text.addWidget(name)
        text.addWidget(info)

        layout = QHBoxLayout()
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(16)
        layout.addLayout(text, 1)
        layout.addLayout(score_box)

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

    # ==================================
    # RECOMMENDATIONS
    # ==================================

    def _recommendation_key(self):
        """What the recommendations depend on: deck, its cards, price limit, currency."""

        if self.deck is None:
            return None
        cards = tuple(sorted((e.card.scryfall_id or e.name, e.quantity, e.section) for e in self.entries))
        return (self.deck.id, self.deck.format, cards, self.price_input.currentData(), self.get_currency())

    def recommend_changes(self):
        """Look for changes (network, background) for the analysis shown."""

        if self.result is None or self.deck is None:
            return

        self._stop_recommending()
        recommend_id = self._recommend_id
        self._recommend_key = self._recommendation_key()

        deck_format, entries, result = self.deck.format, self.entries, self.result
        currency, max_price = self.get_currency(), self.price_input.currentData()

        cancel = threading.Event()
        self._recommend_cancel = cancel
        self.recommendations = None

        self.recommend_button.setEnabled(False)
        set_status(self.status_label, "")
        self._show_loading()

        self.background.run(
            lambda report: recommend.recommend_changes(
                deck_format, entries, result, currency, max_price,
                on_progress=lambda done, total: report((done, total)),
                is_cancelled=cancel.is_set,
            ),
            on_success=lambda found: self._on_recommendations(recommend_id, found),
            on_error=lambda error: self._on_recommend_error(recommend_id, error),
            on_progress=lambda progress: self._on_recommend_progress(recommend_id, progress),
        )

    def _stop_recommending(self):
        """Stop the search in progress, if any; its answer will be ignored."""

        self._recommend_id += 1
        if self._recommend_cancel is not None:
            self._recommend_cancel.set()
        self._recommend_cancel = None
        self._recommend_progress = None

    def _show_loading(self):

        self._clear_recommend_box()
        self.loading_panel = LoadingPanel()
        self.loading_panel.set_progress(self._recommend_progress)
        self.loading_panel.cancelled.connect(self.hide_recommendations)
        self.recommend_box.addWidget(self.loading_panel)

    def _on_recommend_progress(self, recommend_id, progress):

        if recommend_id != self._recommend_id:
            return

        self._recommend_progress = progress
        if self.loading_panel is not None:
            self.loading_panel.set_progress(progress)

    def _on_recommendations(self, recommend_id, found):

        if recommend_id != self._recommend_id:
            return

        self._stop_recommending()
        self.recommend_button.setEnabled(self.result is not None)
        self.recommendations = found

        # Without a result the page is analyzing again: it will show them
        if self.result is not None:
            self._show_recommendations()

    def _on_recommend_error(self, recommend_id, error):

        if recommend_id != self._recommend_id:
            return

        self.hide_recommendations()
        set_status(self.status_label, f"Couldn't get recommendations: {error}", "error")

    def _clear_recommend_box(self):

        self.loading_panel = None
        while self.recommend_box.count():
            widget = self.recommend_box.takeAt(0).widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

    def _show_recommendations(self):

        self._clear_recommend_box()
        self.recommend_box.addWidget(self._build_recommendations(self.recommendations))

    def hide_recommendations(self):

        self.recommendations = None
        self._stop_recommending()
        self.recommend_button.setEnabled(self.result is not None)
        if self.result is not None:
            self._clear_recommend_box()

    def _build_recommendations(self, found):

        items = found.items
        currency = self.get_currency()
        limit = self.price_input.currentData()

        hide = QPushButton("Hide")
        hide.setObjectName("linkButton")
        hide.setCursor(Qt.CursorShape.PointingHandCursor)
        hide.clicked.connect(self.hide_recommendations)

        limit_text = "no price limit" if limit is None else f"up to {format_money(limit, currency)} per card"
        caption_row = QHBoxLayout()
        caption_row.addWidget(_caption(f"RECOMMENDED CHANGES  ·  {limit_text.upper()}"))
        caption_row.addStretch()
        caption_row.addWidget(hide)

        layout = QVBoxLayout()
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(10)
        layout.addLayout(caption_row)

        if found.warning:
            warning = QLabel(
                f"Couldn't compare with similar decks, so these are general suggestions. {found.warning}"
            )
            warning.setObjectName("mutedSmall")
            warning.setWordWrap(True)
            warning.setStyleSheet(f"color: {CUT_COLOR};")
            layout.addWidget(warning)

        if not items:
            message = QLabel("✓ Nothing to change: every check is in range.")
            message.setStyleSheet(f"color: {ADD_COLOR};")
            layout.addWidget(message)
            return styled_panel("statsPanel", layout)

        grid = QGridLayout()
        grid.setHorizontalSpacing(24)
        grid.setVerticalSpacing(18)
        for index, item in enumerate(items):
            grid.addWidget(
                self._build_recommendation(item, currency), index // 2, index % 2,
                Qt.AlignmentFlag.AlignTop,
            )
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)

        if found.similar_decks:
            source = (
                f"The percentages say how many of {found.similar_decks} public decks with your commander "
                "play each card, counting more the ones most like yours. Decks from "
                "<a href='https://archidekt.com' style='color:#60A5FA'>Archidekt</a>. "
            )
        else:
            source = (
                "Cards to add: the most played on EDHREC that are legal in the format, inside your "
                "colors and not in the deck. Cards to cut: the least played of the deck. "
            )

        note = QLabel(
            source.rstrip()
            + ("" if self.result and not self.result.is_commander else
               " Game Changers, mass land denial and extra turns are left out unless the deck is "
               "already Bracket 4.")
        )
        note.setObjectName("mutedSmall")
        note.setWordWrap(True)
        note.setOpenExternalLinks(True)
        layout.addWidget(note)

        return styled_panel("statsPanel", layout)

    def _build_recommendation(self, item, currency):

        adding = item.kind == recommend.ADD
        color = ADD_COLOR if adding else CUT_COLOR

        title = QLabel(("＋ " if adding else "− ") + item.title)
        title.setObjectName("roleName")
        title.setStyleSheet(f"color: {color};")

        reason = QLabel(item.reason)
        reason.setObjectName("mutedSmall")
        reason.setWordWrap(True)

        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(title)
        layout.addWidget(reason)

        if not item.cards:
            if item.compared:
                text = "Similar decks don't play other cards for this (within the price limit): it may be fine as it is."
            else:
                text = "No cards found with this price limit."
            empty = QLabel(text)
            empty.setObjectName("mutedLabel")
            empty.setWordWrap(True)
            layout.addWidget(empty)

        for card_or_entry in item.cards:
            card = card_or_entry if adding else card_or_entry.card
            layout.addWidget(self._card_line(
                card, currency, show_price=adding, share=item.shares.get(card.name),
            ))

        widget = QWidget()
        widget.setLayout(layout)
        widget.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        return widget

    def _card_line(self, card, currency, show_price, share=None, note=""):
        """
        One proposed card: name, mana cost, note, % of similar decks that
        play it and price (image and text on hover).
        """

        name = QLabel(card.name)
        name.setObjectName("recommendCard")

        cost = QLabel()
        pixmap = mana_pixmap(card.mana_cost, CARD_MANA_SIZE)
        if pixmap is not None:
            cost.setPixmap(pixmap)
        else:
            cost.setText(card.mana_cost or "")

        row = QHBoxLayout()
        row.setContentsMargins(8, 2, 0, 2)
        row.setSpacing(8)
        row.addWidget(name)
        row.addWidget(cost)
        if note:
            note_label = QLabel(note)
            note_label.setObjectName("mutedSmall")
            row.addWidget(note_label)
        row.addStretch()

        if share is not None:
            share_label = QLabel(f"{share:.0f}%")
            share_label.setObjectName("recommendShare")
            row.addWidget(share_label)

        if show_price:
            price = card.price(currency)
            price_label = QLabel(format_money(price, currency) if price is not None else "—")
            price_label.setObjectName("mutedLabel")
            price_label.setMinimumWidth(PRICE_WIDTH)
            price_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(price_label)

        line = RecommendLine(card, self.card_preview)
        line.setLayout(row)
        return line
