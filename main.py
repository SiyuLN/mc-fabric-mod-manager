"""MC Fabric Mod Manager — 실행 진입점."""
import os
import sys

from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from updater.config import APP_TITLE, ASSETS_DIR
from updater.main_window import MainWindow
from updater.ui_common import has_running_threads


def install_korean(app: QApplication) -> None:
    """Qt 기본 버튼(Yes/No/OK, 파일 선택 창 등)을 한국어로. exe에서는 assets에 넣은 번역 파일도 찾습니다."""
    translator = QTranslator(app)
    for folder in (QLibraryInfo.path(QLibraryInfo.TranslationsPath), str(ASSETS_DIR / "translations")):
        if translator.load(QLocale(QLocale.Korean, QLocale.SouthKorea), "qtbase", "_", folder):
            app.installTranslator(translator)
            return


def main() -> int:
    app = QApplication(sys.argv)
    install_korean(app)
    app.setApplicationName(APP_TITLE)
    app.setWindowIcon(QIcon(str(ASSETS_DIR / "app.png")))
    app.setStyle("Fusion")
    win = MainWindow()  # 저장된 테마를 적용
    win.show()
    code = app.exec()
    if has_running_threads():  # 도는 스레드를 둔 채 정리하면 비정상 종료되므로 정리 없이 바로 끝냄
        os._exit(code)
    return code


if __name__ == "__main__":
    sys.exit(main())
