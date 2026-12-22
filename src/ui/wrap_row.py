"""
WrapRow: two groups of widgets side by side; when the window is too narrow
for both, the second group goes below the first one instead of overlapping.
"""

from PySide6.QtCore import QEvent, QSize
from PySide6.QtWidgets import QBoxLayout, QSizePolicy, QWidget


class WrapRow(QWidget):

    def __init__(self, left_layout, right_layout, spacing=14, parent=None):
        super().__init__(parent)

        # Never taller than its content: the free height is for the table
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

        self._left = QWidget()
        self._right = QWidget()

        self._layout = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(spacing)

        for group, layout, stretch in ((self._left, left_layout, 1), (self._right, right_layout, 0)):
            layout.setContentsMargins(0, 0, 0, 0)
            group.setLayout(layout)
            self._layout.addWidget(group, stretch)

    def minimumSizeHint(self):
        # The widest group is enough: they can always be stacked
        width = max(self._left.minimumSizeHint().width(), self._right.minimumSizeHint().width())
        return QSize(width, super().minimumSizeHint().height())

    def _update_direction(self):

        needed = self._left.sizeHint().width() + self._layout.spacing() + self._right.sizeHint().width()

        if needed <= self.width():
            direction = QBoxLayout.Direction.LeftToRight
        else:
            direction = QBoxLayout.Direction.TopToBottom

        if direction != self._layout.direction():
            self._layout.setDirection(direction)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_direction()

    def event(self, event):
        # A text inside changed its width (e.g. the collection value)
        if event.type() == QEvent.Type.LayoutRequest:
            self._update_direction()
        return super().event(event)
