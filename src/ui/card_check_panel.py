"""
CardCheckPanel: "Check a card" of the deck analyzer. The user types a card
and gets a verdict for the deck, the reasons, and the cards it could
replace (or why the change is not a good idea).
"""

import threading

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget,
)

from services import card_check_service as checks
from services.image_service import load_card_image, to_pixmap
from services.price_service import format_money
from src.ui.loading_panel import LoadingPanel
from src.ui.widgets import set_status

IMAGE_WIDTH, IMAGE_HEIGHT = 172, 240

VERDICT_TEXT = {
    checks.GOOD: "✓ Recommended",
    checks.POSSIBLE: "~ Optional",
    checks.REJECTED: "✗ Not recommended",
}

REASON_MARKS = {checks.PRO: ("＋", "#4ADE80"), checks.CON: ("−", "#F87171"), checks.NEUTRAL: ("•", "#8B92A5")}


def _text(text, name):

    label = QLabel(text)
    label.setObjectName(name)
    label.setWordWrap(True)
    return label


class CardCheckPanel(QFrame):

    def __init__(self, background, build_card_line, parent=None):
        """build_card_line(card, currency, show_price, share) -> row widget."""

        super().__init__(parent)
        self.setObjectName("statsPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        self.background = background
        self.build_card_line = build_card_line

        # Deck being analyzed, and a key that changes when its cards do
        self.deck = self.result = self._key = None
        self.entries = []
        self.currency = "EUR"

        self._check_id = 0
        self._cancel = None
        self._loading = None
        self._body = None

        caption = QLabel("CHECK A CARD")
        caption.setObjectName("fieldLabel")

        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("Card you're thinking of adding, e.g. Skullclamp")
        self.name_input.setClearButtonEnabled(True)
        self.name_input.setMaxLength(150)
        self.name_input.returnPressed.connect(self.check)

        self.check_button = QPushButton("Check card")
        self.check_button.setObjectName("primaryButton")
        self.check_button.clicked.connect(self.check)

        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(self.name_input, 1)
        row.addWidget(self.check_button)

        self.status_label = QLabel()
        self.status_label.setObjectName("statusLabel")
        self.status_label.setWordWrap(True)
        self.status_label.hide()

        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(20, 16, 20, 16)
        self.main_layout.setSpacing(10)
        self.main_layout.addWidget(caption)
        self.main_layout.addLayout(row)
        self.main_layout.addWidget(self.status_label)

        QApplication.instance().aboutToQuit.connect(self.stop)

    def set_deck(self, key, deck, entries, result, currency):
        """Deck to check cards for. The last answer stays only if key is the same."""

        if key != self._key:
            self.clear()
        self._key = key
        self.deck, self.entries, self.result, self.currency = deck, entries, result, currency

    # ==================================
    # CHECK
    # ==================================

    def check(self):

        name = self.name_input.text().strip()
        if not name or self.result is None:
            self.name_input.setFocus()
            return

        self.clear()
        check_id = self._check_id
        cancel = self._cancel = threading.Event()
        deck_format, entries, result = self.deck.format, self.entries, self.result

        self.check_button.setEnabled(False)
        self._loading = LoadingPanel(title="Checking the card…", framed=False)
        self._loading.cancelled.connect(self.clear)
        self.main_layout.addWidget(self._loading)

        self.background.run(
            lambda report: checks.check_card(
                name, deck_format, entries, result,
                on_progress=lambda done, total: report((done, total)),
                is_cancelled=cancel.is_set,
            ),
            on_success=lambda found: self._on_checked(check_id, name, found),
            on_error=lambda error: self._on_error(check_id, error),
            on_progress=lambda progress: self._on_progress(check_id, progress),
        )

    def stop(self):
        """Stop the check in progress, if any; its answer will be ignored."""

        self._check_id += 1
        if self._cancel is not None:
            self._cancel.set()
        self._cancel = None

    def clear(self):
        """Stop and remove the answer shown."""

        self.stop()
        for widget in (self._loading, self._body):
            if widget is not None:
                widget.hide()
                self.main_layout.removeWidget(widget)
                widget.deleteLater()
        self._loading = self._body = None
        self.check_button.setEnabled(True)
        self._set_message("")

    def _set_message(self, text, state="info"):
        set_status(self.status_label, text, state)
        self.status_label.setVisible(bool(text))

    def _on_progress(self, check_id, progress):
        if check_id == self._check_id and self._loading is not None:
            self._loading.set_progress(progress)

    def _on_error(self, check_id, error):
        if check_id == self._check_id:
            self.clear()
            self._set_message(f"Couldn't check the card: {error}", "error")

    def _on_checked(self, check_id, name, found):

        if check_id != self._check_id:
            return

        self.clear()
        if found is None:
            self._set_message(
                f"No single card matches “{name}”. Check the spelling or type more of its name.", "error")
            return

        self._body = self._build_answer(found)
        self.main_layout.addWidget(self._body)

    # ==================================
    # ANSWER
    # ==================================

    def _build_answer(self, found):

        card = found.card

        image = QLabel()
        image.setFixedSize(IMAGE_WIDTH, IMAGE_HEIGHT)
        image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        image.setObjectName("cardPreviewImage")
        self._load_image(image, card.image_url)

        verdict = QLabel(VERDICT_TEXT[found.verdict])
        verdict.setObjectName("cardVerdict")
        verdict.setProperty("state", found.verdict)

        close = QPushButton("Clear")
        close.setObjectName("linkButton")
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.clicked.connect(self.clear)

        top = QHBoxLayout()
        top.setSpacing(12)
        top.addWidget(verdict)
        price = card.price(self.currency)
        if price is not None:
            price_label = QLabel(format_money(price, self.currency))
            price_label.setObjectName("mutedLabel")
            top.addWidget(price_label)
        top.addStretch()
        top.addWidget(close)

        texts = QVBoxLayout()
        texts.setSpacing(6)
        texts.addLayout(top)
        texts.addWidget(_text(found.headline, "cardVerdictText"))

        for kind, reason in found.reasons:
            mark, color = REASON_MARKS[kind]
            bullet = QLabel(mark)
            bullet.setStyleSheet(f"color: {color};")
            bullet.setFixedWidth(16)
            line = QHBoxLayout()
            line.setSpacing(6)
            line.addWidget(bullet, 0, Qt.AlignmentFlag.AlignTop)
            line.addWidget(_text(reason, "adviceText"), 1)
            texts.addLayout(line)

        if found.warning:
            texts.addWidget(_text(
                f"Couldn't compare with similar decks, so this is a general opinion. {found.warning}",
                "mutedSmall"))

        if found.verdict != checks.REJECTED:
            self._add_replacements(texts, found)

        if found.similar_decks:
            source = _text(
                "Percentages: similar public decks that play each card, from "
                "<a href='https://archidekt.com' style='color:#60A5FA'>Archidekt</a>.", "mutedSmall")
            source.setOpenExternalLinks(True)
            texts.addWidget(source)
        texts.addStretch()

        body = QWidget()
        layout = QHBoxLayout(body)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.setSpacing(20)
        layout.addWidget(image, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(texts, 1)
        return body

    def _add_replacements(self, texts, found):

        texts.addSpacing(6)

        if found.room:
            slots = "1 free slot" if found.room == 1 else f"{found.room} free slots"
            texts.addWidget(_text(f"Your deck has {slots}: you can add it without taking anything out.", "adviceText"))

        if not found.replacements:
            if not found.room:
                texts.addWidget(_text("No card of the deck is a clear swap for it.", "mutedLabel"))
            return

        title = "IF YOU'D RATHER SWAP IT FOR A CARD" if found.room else "IT COULD REPLACE"
        caption = QLabel(title)
        caption.setObjectName("fieldLabel")
        texts.addWidget(caption)

        for replacement in found.replacements:
            texts.addWidget(self.build_card_line(
                replacement.entry.card, self.currency, False, replacement.share, replacement.reason))

    def _load_image(self, label, url):

        check_id = self._check_id

        def show(image):
            # The answer (and its label) may be gone by now
            if image is not None and check_id == self._check_id:
                label.setPixmap(to_pixmap(image))

        self.background.run(lambda: load_card_image(url, IMAGE_WIDTH, IMAGE_HEIGHT), on_success=show)
