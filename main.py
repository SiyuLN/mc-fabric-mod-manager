"""Minecraft Fabric Mod Updater with Modrinth — 실행 진입점."""
import sys

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from updater.config import APP_TITLE, ASSETS_DIR
from updater.main_window import MainWindow


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName(APP_TITLE)
    app.setWindowIcon(QIcon(str(ASSETS_DIR / "app.png")))
    app.setStyle("Fusion")
    win = MainWindow()  # 저장된 테마를 적용
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
