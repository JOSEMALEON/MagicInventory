"""
Flip button for double-faced cards, shared by every card image of the app
(Search page and the deck preview).

CardFlipper puts a small capsule "⇄ 1/2" in the bottom-left corner of a
QLabel that shows a card image. It only appears when the card really has a
back face: for names like "Front // Back" the back image (.../back/... on
Scryfall) is loaded in the background and the button shows up when it
arrives. Split, adventure and omen cards share one image, so their back
URL answers 404 and they get no button.
"""

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QPushButton

from services.image_service import back_face_url, load_card_image, to_pixmap
from src.config import ASSETS_DIR


FLIP_BUTTON_HEIGHT = 24
FLIP_BUTTON_MARGIN = 8
FLIP_ICON = ASSETS_DIR / "icons" / "swap.svg"
FLIP_ICON_SIZE = 14

# Back image URLs known not to exist (split, adventure...): not asked again.
# Shared by every flipper of the app.
_NO_BACK_FACE = set()


class CardFlipper:
    """
    Front/back faces of the card shown in an image label.

    The page keeps loading the front image as before and hands it over with
    set_front(); show_card() starts looking for the back face and reset()
    forgets the card (hides the button).
    """

    def __init__(self, label, background):

        self.label = label
        self.background = background

        # Discards back images of a card the label no longer shows
        self._request_id = 0
        self._front = None
        self._back = None
        self._showing_back = False

        self.button = QPushButton("1/2", label)
        self.button.setObjectName("flipButton")
        self.button.setIcon(QIcon(str(FLIP_ICON)))
        self.button.setIconSize(QSize(FLIP_ICON_SIZE, FLIP_ICON_SIZE))
        self.button.setFixedHeight(FLIP_BUTTON_HEIGHT)
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.button.setToolTip("Switch face")
        self.button.clicked.connect(self.flip)
        self.button.hide()

    @property
    def showing_back(self):
        return self._showing_back

    def reset(self):
        """No card (or a new one): back to the front face, button hidden."""

        self._request_id += 1
        self._front = None
        self._back = None
        self._showing_back = False
        self.button.setText("1/2")
        self.button.hide()

    def show_card(self, name, image_url):
        """
        A new card is being shown: forget the previous one and, if the name
        has two faces, load its back image in the background.
        """

        self.reset()
        request_id = self._request_id

        back_url = back_face_url(image_url) if " // " in (name or "") else None

        if not back_url or back_url in _NO_BACK_FACE:
            return

        width, height = self.label.width(), self.label.height()

        self.background.run(
            lambda: load_card_image(back_url, width=width, height=height),
            on_success=lambda image: self._on_back_loaded(request_id, back_url, image),
        )

    def set_front(self, pixmap):
        """The front image of the current card has been loaded."""

        self._front = pixmap

        if not self._showing_back:
            self.label.setPixmap(pixmap)

        self._update_button()

    def _on_back_loaded(self, request_id, back_url, image):

        if image is None:
            _NO_BACK_FACE.add(back_url)
            return

        if request_id != self._request_id:
            return

        self._back = to_pixmap(image)
        self._update_button()

    def _update_button(self):
        """Show the button once both faces are there."""

        if self._front is None or self._back is None:
            return

        self._place_button()
        self.button.show()
        self.button.raise_()

    def _place_button(self):
        """Bottom-left corner of the card image (centered in the label)."""

        self.button.adjustSize()
        self.button.setFixedHeight(FLIP_BUTTON_HEIGHT)

        pixmap = self._front
        ratio = pixmap.devicePixelRatio()
        image_width = pixmap.width() / ratio
        image_height = pixmap.height() / ratio
        left = (self.label.width() - image_width) / 2
        bottom = (self.label.height() + image_height) / 2

        self.button.move(
            int(left + FLIP_BUTTON_MARGIN),
            int(bottom - FLIP_BUTTON_HEIGHT - FLIP_BUTTON_MARGIN),
        )

    def flip(self):
        """Turn the card over."""

        if self._front is None or self._back is None:
            return

        self._showing_back = not self._showing_back
        self.label.setPixmap(self._back if self._showing_back else self._front)
        self.button.setText("2/2" if self._showing_back else "1/2")
