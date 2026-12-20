from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication
from src.ui.main_window import MainWindow
from src.config import STYLES_PATH, ASSETS_DIR, APP_ICON_PATH
import sys


def set_windows_app_id():

    # Without its own AppUserModelID, Windows groups the app under
    # python.exe in the taskbar and shows Python's icon instead of ours
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("MagicInventory.App")


def load_styles(app):

    with open(STYLES_PATH, "r", encoding="utf-8") as f:
        styles = f.read()

    # Qt resolves url() relative to the working directory, so use absolute paths
    app.setStyleSheet(styles.replace("@ASSETS@", ASSETS_DIR.as_posix()))


def run_app():

    set_windows_app_id()

    app = QApplication(sys.argv)
    app.setWindowIcon(QIcon(str(APP_ICON_PATH)))

    load_styles(app)

    window = MainWindow()
    window.showMaximized()

    sys.exit(app.exec())


if __name__ == "__main__":
    run_app()
