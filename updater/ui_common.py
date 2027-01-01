"""여러 창에서 함께 쓰는 Qt 도우미: 작업 스레드 실행, 진행 막대, 결과 메시지, 아이콘, 창을 이루는 공통 부품."""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

from PySide6.QtCore import QThread, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication, QIcon, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QMessageBox, QProgressBar, QPushButton, QVBoxLayout, QWidget,
)

from .modrinth_api import project_page_url
from .version_conflicts import VersionIssue

ICON_SIZE = 28
LIST_LIMIT = 15  # 확인 창에 나열할 최대 개수
ISSUE_LIMIT = 4  # 창 안의 충돌 경고에 나열할 최대 개수

# 창이 닫힌 뒤에도 아직 도는 작업 스레드 (도중에 지워지면 프로그램이 죽으므로 끝날 때까지 보관)
_ORPHAN_THREADS: set[QThread] = set()


class ThreadRunner:
    """QThread 작업을 시작하고 끝날 때까지 참조를 유지하는 믹스인."""

    def _init_threads(self) -> None:
        self._threads: set[QThread] = set()

    def _start(self, worker: QThread, **slots) -> None:
        """시그널 이름=슬롯으로 연결하고 시작."""
        for signal_name, slot in slots.items():
            getattr(worker, signal_name).connect(slot)
        self._threads.add(worker)
        worker.finished.connect(lambda w=worker: self._threads.discard(w))
        worker.start()

    def _stop_threads(self, wait_ms: int | None = None) -> None:
        """중단을 요청합니다. wait_ms가 없으면 기다리지 않고 신호만 끊어 따로 보관합니다."""
        for w in list(self._threads):
            if not w.isRunning():
                continue
            w.requestInterruption()
            if wait_ms is None or not w.wait(wait_ms):
                w.blockSignals(True)
                _ORPHAN_THREADS.add(w)


def has_running_threads() -> bool:
    """창이 모두 닫힌 뒤에도 끝나지 않은 작업(응답 없는 서버를 기다리는 조회 등)이 있는지."""
    return any(w.isRunning() for w in _ORPHAN_THREADS)


class BatchProgressBar(QProgressBar):
    """여러 파일을 차례로 받을 때: 파일 하나 = 100칸, 받은 바이트만큼 채움."""

    def __init__(self, width: int, parent=None):
        super().__init__(parent, textVisible=False)
        self.setFixedSize(width, 8)
        self._index = 0
        self.hide()

    def busy(self) -> None:
        """진행률을 모를 때 (왔다 갔다 하는 막대)."""
        self.setRange(0, 0)

    def start_batch(self, count: int) -> None:
        self._index = 0
        self.setRange(0, count * 100)
        self.setValue(0)

    def set_item(self, index: int) -> None:
        self._index = index
        self.setValue(index * 100)

    def set_bytes(self, received: int, total: int) -> None:
        if total:
            self.setValue(self._index * 100 + received * 100 // total)


def prerelease_only_tip(game_version: str) -> str:
    return (f"{game_version}용으로는 Alpha / Beta 버전만 있습니다.\n"
            "메인 창에서 ‘Alpha / Beta 포함’을 체크하고 ‘업데이트 확인’을 누르면 설치할 수 있습니다.")


def bullet_list(lines: list[str], limit: int = LIST_LIMIT) -> str:
    """• 항목 목록. 너무 길면 '… 외 n개'로 줄임."""
    out = [f"• {line}" for line in lines[:limit]]
    if len(lines) > limit:
        out.append(f"… 외 {len(lines) - limit}개")
    return "\n".join(out)


def issues_text(issues: Iterable[VersionIssue], action: str, limit: int = 6) -> str:
    """버전이 맞지 않게 되는 모드 경고 (action: "바꾸면", "설치하면")."""
    return (f"⚠ 이대로 {action} 버전이 맞지 않는 모드가 생겨 게임이 실행되지 않을 수 있습니다.\n"
            + bullet_list([f"{i.mod.title}  →  {i.text}" for i in issues], limit))


def result_text(ok: int, action: str, target: str = "모드를") -> str:
    return f"{ok}개 {target} {action}했습니다." if ok else f"{target} {action}하지 못했습니다."


def error_list(errors: list[tuple[str, str]], limit: int = 6, names: int = 5) -> str:
    """실패 목록. 이유가 같은 모드(인터넷 끊김 등)는 한 줄로 묶어 창이 화면보다 길어지지 않게 함."""
    groups: dict[str, list[str]] = {}
    for name, err in errors:
        groups.setdefault(err, []).append(name)
    lines = []
    for err, titles in list(groups.items())[:limit]:
        more = f" 외 {len(titles) - names}개" if len(titles) > names else ""
        lines.append(f"• {', '.join(titles[:names])}{more}: {err}")
    if rest := sum(len(t) for t in list(groups.values())[limit:]):
        lines.append(f"… 외 {rest}개")
    return "\n".join(lines)


def show_result(parent: QWidget, title: str, message: str, errors: list[tuple[str, str]],
                backup_dir: Path | None = None) -> None:
    """작업 결과 알림. 실패가 있으면 경고 창에 목록을 덧붙이고, 백업했으면 '백업 폴더 열기' 버튼을 넣습니다."""
    if backup_dir:
        message += f"\n\n기존 파일은 모드 폴더 안 backup 폴더에 보관했습니다.\n{backup_dir.name}"
    if errors:
        message += f"\n\n실패 {len(errors)}개:\n" + error_list(errors)
    has_backup = backup_dir is not None and backup_dir.is_dir()
    show_with_folder(parent, title, message, backup_dir if has_backup else None, "백업 폴더 열기", bool(errors))


def show_with_folder(parent: QWidget, title: str, message: str, folder: Path | None,
                     button: str, warning: bool = False) -> None:
    """알림 창. folder가 있으면 그 폴더를 여는 버튼을 함께 보여 줍니다."""
    box = QMessageBox(QMessageBox.Warning if warning else QMessageBox.Information, title, message,
                      QMessageBox.Ok, parent)
    box.setTextFormat(Qt.PlainText)
    box.setEscapeButton(QMessageBox.Ok)  # 버튼이 둘이면 X / Esc로 닫히지 않으므로 '확인'을 닫기 버튼으로 지정
    open_btn = box.addButton(button, QMessageBox.ActionRole) if folder else None
    box.exec()
    if open_btn is not None and box.clickedButton() is open_btn:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))


def dialog_layout(dialog: QDialog, spacing: int = 10) -> QVBoxLayout:
    """모든 창이 같은 여백을 쓰는 세로 배치."""
    lay = QVBoxLayout(dialog)
    lay.setContentsMargins(20, 18, 20, 16)
    lay.setSpacing(spacing)
    return lay


def dialog_buttons(dialog: QDialog, ok_text: str, danger: bool = False) -> tuple[QHBoxLayout, QPushButton]:
    """오른쪽 아래의 취소 / 확인 버튼 줄. danger면 빨간 버튼이고, Enter로 바로 실행되지 않게 기본 버튼으로 두지 않음."""
    row = QHBoxLayout()
    row.addStretch(1)
    cancel = QPushButton("취소")
    cancel.clicked.connect(dialog.reject)
    ok = QPushButton(ok_text, objectName="danger" if danger else "primary", default=not danger)
    ok.clicked.connect(dialog.accept)
    row.addWidget(cancel)
    row.addWidget(ok)
    return row, ok


class WarnBox(QFrame):
    """테두리가 있는 경고 상자."""

    def __init__(self, text: str = ""):
        super().__init__(objectName="warnBox")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        self.label = QLabel(text, objectName="warn")
        lay.addWidget(self.label)


class IssueBox(WarnBox):
    """체크한 모드를 설치하면 버전이 맞지 않게 될 때만 보이는 경고 상자."""

    def __init__(self):
        super().__init__()
        self.label.setTextFormat(Qt.PlainText)
        self.label.setWordWrap(True)
        self.hide()

    def show_issues(self, issues: list[VersionIssue]) -> None:
        if issues:
            self.label.setText(issues_text(issues, "설치하면", ISSUE_LIMIT))
        self.setVisible(bool(issues))


def open_project_page(project: dict) -> None:
    QDesktopServices.openUrl(QUrl(project_page_url(project)))


def rounded_icon(data: bytes, size: int = ICON_SIZE, radius: int = 7) -> QIcon | None:
    """이미지 바이트 → 모서리가 둥근 정사각형 아이콘."""
    src = QPixmap()
    if not src.loadFromData(data):
        return None
    ratio = QGuiApplication.instance().devicePixelRatio()  # 화면 배율이 높으면 그만큼 촘촘하게 그림
    pixels = round(size * ratio)
    src = src.scaled(pixels, pixels, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    src.setDevicePixelRatio(ratio)
    out = QPixmap(pixels, pixels)
    out.setDevicePixelRatio(ratio)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(0, 0, size, size, radius, radius)
    p.setClipPath(path)
    p.drawPixmap(0, 0, src)
    p.end()
    return QIcon(out)
