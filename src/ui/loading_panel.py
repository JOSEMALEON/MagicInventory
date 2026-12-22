"""
LoadingPanel: animation shown while the deck is compared with similar ones.
Five orbs with the colors of mana circle around while the bar below fills
with the decks compared so far.
"""

import math

from PySide6.QtCore import QElapsedTimer, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QRadialGradient
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from src.ui.decks_page import MANA_COLORS

FRAME_MS = 33
TURN_SECONDS = 2.6
TRAIL_STEPS = 7

BAR_TRACK = QColor("#242833")
BAR_START = QColor("#2563EB")
BAR_END = QColor("#38BDF8")


class _Animated(QWidget):
    """Widget repainted ~30 times per second, only while it is visible."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._clock = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setInterval(FRAME_MS)
        self._timer.timeout.connect(self._tick)

    def _tick(self):
        self.update()

    def seconds(self):
        return self._clock.elapsed() / 1000 if self._clock.isValid() else 0

    def showEvent(self, event):
        if not self._clock.isValid():
            self._clock.start()
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)


class ManaOrbs(_Animated):
    """The five colors of mana circling, each one with a fading trail."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(84, 84)

    def paintEvent(self, event):

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)

        center = QPointF(self.width() / 2, self.height() / 2)
        turn = 2 * math.pi * self.seconds() / TURN_SECONDS
        # The circle breathes a little
        distance = 28 + 3 * math.sin(self.seconds() * 2.4)

        for index, letter in enumerate("WUBRG"):
            angle = turn + index * 2 * math.pi / 5 - math.pi / 2

            for step in range(TRAIL_STEPS, -1, -1):
                color = QColor(MANA_COLORS[letter])
                color.setAlphaF(1.0 if step == 0 else 0.30 * (1 - step / (TRAIL_STEPS + 1)))
                position = angle - step * 0.10
                point = center + QPointF(math.cos(position), math.sin(position)) * distance

                if step == 0:
                    glow = QRadialGradient(point, 13)
                    soft = QColor(color)
                    soft.setAlpha(90)
                    glow.setColorAt(0, soft)
                    soft.setAlpha(0)
                    glow.setColorAt(1, soft)
                    painter.setBrush(glow)
                    painter.drawEllipse(point, 13, 13)

                radius = 6.5 - step * 0.55
                painter.setBrush(color)
                painter.drawEllipse(point, radius, radius)

        painter.end()


class ProgressStrip(_Animated):
    """Thin bar that moves smoothly to its value; without one, a light runs along it."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(8)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.target = None
        self._shown = 0.0

    def set_value(self, fraction):
        """0-1, or None when the progress is unknown."""
        self.target = fraction

    def _tick(self):
        if self.target is not None:
            self._shown += (self.target - self._shown) * 0.12
        super()._tick()

    def paintEvent(self, event):

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)

        width, height = self.width(), self.height()
        painter.setBrush(BAR_TRACK)
        painter.drawRoundedRect(QRectF(0, 0, width, height), height / 2, height / 2)

        if self.target is None:
            length = width * 0.28
            left = (self.seconds() / 1.5 % 1) * (width + length) - length
            right = min(width, left + length)
            left = max(0, left)
        else:
            left, right = 0, max(height, width * self._shown)

        if right > left:
            gradient = QLinearGradient(left, 0, right, 0)
            gradient.setColorAt(0, BAR_START)
            gradient.setColorAt(1, BAR_END)
            painter.setBrush(gradient)
            painter.drawRoundedRect(QRectF(left, 0, right - left, height), height / 2, height / 2)

        painter.end()


class LoadingPanel(QFrame):

    cancelled = Signal()

    def __init__(self, title="Preparing recommendations…", framed=True, parent=None):
        """framed: with its own panel background (False inside another panel)."""

        super().__init__(parent)
        self.title = title
        if framed:
            self.setObjectName("statsPanel")
            self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        self.title_label = QLabel(title)
        self.title_label.setObjectName("roleName")

        self.detail_label = QLabel()
        self.detail_label.setObjectName("mutedSmall")
        self.detail_label.setWordWrap(True)

        self.bar = ProgressStrip()

        cancel = QPushButton("Cancel")
        cancel.setObjectName("linkButton")
        cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel.clicked.connect(self.cancelled)

        title_row = QHBoxLayout()
        title_row.addWidget(self.title_label)
        title_row.addStretch()
        title_row.addWidget(cancel)

        texts = QVBoxLayout()
        texts.setSpacing(8)
        texts.addStretch()
        texts.addLayout(title_row)
        texts.addWidget(self.bar)
        texts.addWidget(self.detail_label)
        texts.addStretch()

        layout = QHBoxLayout(self)
        layout.setContentsMargins(*((20, 14, 20, 14) if framed else (0, 0, 0, 0)))
        layout.setSpacing(20)
        layout.addWidget(ManaOrbs())
        layout.addLayout(texts, 1)

        self.set_progress(None)

    def set_progress(self, progress):
        """progress: (decks done, total), or None while the total is unknown."""

        if progress is None or not progress[1]:
            self.title_label.setText(self.title)
            self.detail_label.setText("Looking for cards that fit your deck.")
            self.bar.set_value(None)
            return

        done, total = progress
        self.bar.set_value(done / total)

        if done >= total:
            self.title_label.setText("Choosing the best cards…")
            self.detail_label.setText("Checking prices, legality and what your deck needs.")
        else:
            self.title_label.setText(f"Comparing with similar decks…  {done} / {total}")
            self.detail_label.setText(
                "The first time for a commander takes about a minute; then it's saved for a week."
            )
