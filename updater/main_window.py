"""메인 창: 화면 구성과 작업 흐름(버전 목록 → 업데이트 확인 → 업데이트)."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QMainWindow, QMessageBox, QProgressBar, QPushButton, QVBoxLayout, QWidget,
)

from . import theme
from .config import APP_SUBTITLE, APP_TITLE, LOADER, new_backup_dir
from .mod_table import ModTable
from .mods import LocalMod, Status
from .settings import AppSettings
from .workers import IconWorker, ScanWorker, TagsWorker, UpdateWorker

CONFIRM_LIST_LIMIT = 15  # 업데이트 확인 창에 나열할 최대 모드 수


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_TITLE)
        self.resize(1000, 680)
        self.settings = AppSettings()
        self.mods: list[LocalMod] = []
        self.releases: list[str] = []
        self.theme_name = theme.normalize(self.settings.theme)
        self._threads: set[QThread] = set()
        self._busy = False
        self._scan_prerelease = False
        self._update_index = 0
        self._backup_dir: Path | None = None

        self._build_ui()
        self.folder_edit.setText(str(self.settings.folder))
        self.backup_check.setChecked(self.settings.backup)
        self._apply_theme(self.theme_name)
        self._start(TagsWorker(), done=self._on_tags, failed=self._on_tags_failed)

    # ================================================================ 화면 구성
    def _build_ui(self):
        root = QWidget(objectName="root")
        self.setCentralWidget(root)
        lay = QVBoxLayout(root)
        lay.setContentsMargins(22, 18, 22, 16)
        lay.setSpacing(14)
        lay.addLayout(self._build_header())
        lay.addWidget(self._build_settings_card())
        lay.addLayout(self._build_toolbar())
        self.table = ModTable()
        self.table.selection_changed.connect(self._update_action_button)
        lay.addWidget(self.table, 1)
        lay.addLayout(self._build_footer())

    def _build_header(self) -> QHBoxLayout:
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(QLabel(APP_TITLE, objectName="title"))
        titles.addWidget(QLabel(APP_SUBTITLE, objectName="muted"))
        # 글자(라이트 모드/다크 모드)가 바뀌어도 크기가 흔들리지 않도록 최소 너비 고정
        self.theme_btn = QPushButton(objectName="small", toolTip="라이트 / 다크 테마 전환",
                                     minimumWidth=100)
        self.theme_btn.clicked.connect(lambda: self._apply_theme(theme.other(self.theme_name)))
        header = QHBoxLayout()
        header.addLayout(titles, 1)
        header.addWidget(self.theme_btn, 0, Qt.AlignTop)
        return header

    def _build_settings_card(self) -> QFrame:
        card = QFrame(objectName="card")
        grid = QGridLayout(card)
        grid.setContentsMargins(16, 14, 16, 14)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)

        # 경로는 '찾아보기…'로만 지정 (직접 입력 불가)
        self.folder_edit = QLineEdit(placeholderText="mods 폴더 경로", readOnly=True)
        self.folder_edit.setFocusPolicy(Qt.NoFocus)
        self.browse_btn = QPushButton("찾아보기…")
        self.browse_btn.clicked.connect(self._browse)
        open_btn = QPushButton("폴더 열기")
        open_btn.clicked.connect(self._open_folder)
        grid.addWidget(QLabel("모드 폴더", objectName="field"), 0, 0)
        grid.addWidget(self.folder_edit, 0, 1)
        grid.addWidget(self.browse_btn, 0, 2)
        grid.addWidget(open_btn, 0, 3)

        self.gv_combo = QComboBox(minimumWidth=130, maxVisibleItems=10)
        # 버전 목록을 불러오기 전(또는 실패 시)에는 설치된 모드로 자동 감지
        self.gv_combo.addItem("자동 감지", None)
        self.prerelease_check = QCheckBox(
            "Alpha / Beta 포함",
            toolTip="체크하면 모드의 Alpha / Beta 버전도 업데이트 대상으로 봅니다.\n"
                    "기본은 Release 버전만 확인합니다.")
        self.checked_version_label = QLabel("확인 버전: -", objectName="muted")
        self.scan_btn = QPushButton("업데이트 확인", objectName="primary")
        self.scan_btn.clicked.connect(self._scan)

        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(self.gv_combo)
        row.addSpacing(6)
        row.addWidget(self.prerelease_check)
        row.addSpacing(6)
        row.addWidget(self.checked_version_label, 1)
        row.addWidget(self.scan_btn)
        grid.addWidget(QLabel("게임 버전", objectName="field"), 1, 0)
        grid.addLayout(row, 1, 1, 1, 3)
        grid.setColumnStretch(1, 1)
        return card

    def _build_toolbar(self) -> QHBoxLayout:
        self.only_outdated = QCheckBox("업데이트 가능한 모드만")
        self.only_outdated.toggled.connect(lambda on: self.table.set_outdated_only(on))
        self.summary_label = QLabel("", objectName="muted")
        self.select_all_btn = QPushButton("전체 선택", objectName="small")
        self.select_all_btn.clicked.connect(lambda: self.table.set_all_checked(True))
        self.select_none_btn = QPushButton("선택 해제", objectName="small")
        self.select_none_btn.clicked.connect(lambda: self.table.set_all_checked(False))

        tools = QHBoxLayout()
        tools.setSpacing(10)
        tools.addWidget(self.only_outdated)
        tools.addStretch(1)
        tools.addWidget(self.summary_label)
        tools.addSpacing(6)
        tools.addWidget(self.select_all_btn)
        tools.addWidget(self.select_none_btn)
        return tools

    def _build_footer(self) -> QHBoxLayout:
        self.status_label = QLabel("폴더를 선택하고 ‘업데이트 확인’을 누르세요.", objectName="muted")
        self.progress = QProgressBar(textVisible=False)
        self.progress.setFixedSize(220, 8)
        self.progress.hide()
        self.backup_check = QCheckBox(
            "기존 파일 백업", toolTip="mods 폴더 안의 'backup 날짜-시간' 폴더로 이전 파일을 옮깁니다.")
        self.update_btn = QPushButton("선택 항목 업데이트", objectName="primary", enabled=False)
        self.update_btn.clicked.connect(self._update_selected)

        bottom = QHBoxLayout()
        bottom.setSpacing(12)
        bottom.addWidget(self.status_label, 1)
        bottom.addWidget(self.progress)
        bottom.addWidget(self.backup_check)
        bottom.addWidget(self.update_btn)
        return bottom

    # ================================================================ 공통
    @property
    def folder(self) -> Path:
        return Path(self.folder_edit.text().strip())

    def _save_settings(self):
        self.settings.folder = self.folder
        self.settings.backup = self.backup_check.isChecked()

    def _start(self, worker: QThread, **slots):
        """시그널 이름=슬롯으로 연결하고 시작. 끝날 때까지 참조를 유지합니다."""
        for signal_name, slot in slots.items():
            getattr(worker, signal_name).connect(slot)
        self._threads.add(worker)
        worker.finished.connect(lambda w=worker: self._threads.discard(w))
        worker.start()

    def _set_busy(self, busy: bool, text: str = ""):
        self._busy = busy
        for w in (self.scan_btn, self.browse_btn, self.folder_edit, self.gv_combo, self.prerelease_check,
                  self.select_all_btn, self.select_none_btn, self.backup_check, self.table):
            w.setEnabled(not busy)
        self.progress.setVisible(busy)
        if busy:
            self.progress.setRange(0, 0)
        self._update_action_button()
        if text:
            self.status_label.setText(text)

    def _apply_theme(self, name: str):
        self.theme_name = theme.normalize(name)
        colors = theme.apply(QApplication.instance(), self.theme_name)
        self.table.set_theme_colors(colors)
        # 버튼에는 '바꿀 대상' 테마를 표시
        self.theme_btn.setText("라이트 모드" if self.theme_name == "dark" else "다크 모드")
        self.settings.theme = self.theme_name

    def _update_action_button(self):
        n = len(self.table.checked_mods())
        self.update_btn.setText(f"선택 항목 업데이트 ({n})" if n else "선택 항목 업데이트")
        self.update_btn.setEnabled(n > 0 and not self._busy)

    def _update_summary(self):
        counts = {s: 0 for s in Status}
        for m in self.mods:
            counts[m.status] += 1
        parts = [f"전체 {len(self.mods)}", f"업데이트 {counts[Status.OUTDATED]}",
                 f"최신 {counts[Status.UP_TO_DATE]}"]
        if counts[Status.INCOMPATIBLE]:
            parts.append(f"호환 없음 {counts[Status.INCOMPATIBLE]}")
        if counts[Status.UNKNOWN]:
            parts.append(f"미등록 {counts[Status.UNKNOWN]}")
        self.summary_label.setText("  ·  ".join(parts) if self.mods else "")

    # ================================================================ 게임 버전 목록
    def _on_tags(self, releases: list[str]):
        self.releases = releases
        if not releases:
            return
        self.gv_combo.clear()
        for v in releases:  # 최신순
            self.gv_combo.addItem(v, v)
        self.gv_combo.setCurrentIndex(0)  # 기본값: 최신 릴리스

    def _on_tags_failed(self, msg: str):
        self.status_label.setText(f"게임 버전 목록을 불러오지 못했습니다: {msg}")

    # ================================================================ 폴더
    def _browse(self):
        path = QFileDialog.getExistingDirectory(self, "mods 폴더 선택", str(self.folder))
        if path:
            self.folder_edit.setText(path)

    def _open_folder(self):
        if self.folder.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.folder)))

    # ================================================================ 업데이트 확인
    def _scan(self):
        if not self.folder.is_dir():
            QMessageBox.warning(self, "폴더 없음", f"폴더를 찾을 수 없습니다:\n{self.folder}")
            return
        self._save_settings()
        self._scan_prerelease = self.prerelease_check.isChecked()
        self._set_busy(True, "검사 시작…")
        worker = ScanWorker(self.folder, LOADER, self.gv_combo.currentData(),
                            self.releases, self._scan_prerelease)
        self._start(worker, progress=self._on_scan_progress,
                    done=self._on_scan_done, failed=self._on_scan_failed)

    def _on_scan_progress(self, i: int, n: int, text: str):
        if n:
            self.progress.setRange(0, n)
            self.progress.setValue(i)
        else:
            self.progress.setRange(0, 0)
        self.status_label.setText(text)

    def _on_scan_failed(self, msg: str):
        self._set_busy(False, "검사 실패")
        QMessageBox.critical(self, "오류", msg)

    def _on_scan_done(self, mods: list[LocalMod], game_version: str):
        self.mods = mods
        self.table.set_mods(mods)
        self._update_summary()
        self._set_busy(False)

        suffix = " (Alpha / Beta 포함)" if game_version and self._scan_prerelease else ""
        self.checked_version_label.setText(f"확인 버전: {game_version or '-'}{suffix}")
        if not mods:
            self.status_label.setText("이 폴더에 .jar 파일이 없습니다.")
            return
        if game_version:
            self.status_label.setText(f"검사 완료 · {datetime.now():%H:%M:%S}")
        else:
            self.status_label.setText("게임 버전을 감지하지 못했습니다. 직접 선택 후 다시 확인하세요.")

        urls = {m.project_id: m.project["icon_url"] for m in mods
                if m.project and m.project.get("icon_url") and not self.table.has_icon(m.project_id)}
        if urls:
            self._start(IconWorker(urls), icon_ready=self.table.set_icon)

    # ================================================================ 업데이트
    def _update_selected(self):
        mods = self.table.checked_mods()
        if not mods or not self._confirm_update(mods):
            return
        self._save_settings()
        self._backup_dir = new_backup_dir(self.folder) if self.backup_check.isChecked() else None
        self._update_index = 0
        self._set_busy(True, "업데이트 시작…")
        self.progress.setRange(0, len(mods) * 100)
        self._start(UpdateWorker(mods, self._backup_dir), progress=self._on_update_progress,
                    file_progress=self._on_file_progress, done=self._on_update_done)

    def _confirm_update(self, mods: list[LocalMod]) -> bool:
        lines = [f"• {m.title}  {m.current_version} → {m.latest_version}"
                 for m in mods[:CONFIRM_LIST_LIMIT]]
        if len(mods) > CONFIRM_LIST_LIMIT:
            lines.append(f"… 외 {len(mods) - CONFIRM_LIST_LIMIT}개")
        text = (f"{len(mods)}개 모드를 업데이트할까요?\n\n" + "\n".join(lines)
                + "\n\n게임이 실행 중이면 먼저 종료하세요.")
        return QMessageBox.question(self, "업데이트", text) == QMessageBox.Yes

    def _on_update_progress(self, i: int, n: int, title: str):
        self._update_index = i
        self.progress.setValue(i * 100)
        self.status_label.setText(f"다운로드 중 ({i + 1}/{n}) · {title}")

    def _on_file_progress(self, received: int, total: int):
        if total:
            self.progress.setValue(self._update_index * 100 + received * 100 // total)

    def _on_update_done(self, ok: int, errors: list):
        self._set_busy(False, f"업데이트 완료: 성공 {ok}, 실패 {len(errors)}")
        msg = f"{ok}개 모드를 업데이트했습니다."
        if self._backup_dir and ok:
            msg += f"\n이전 파일은 여기에 백업했습니다:\n{self._backup_dir}"
        if errors:
            msg += "\n\n실패:\n" + "\n".join(f"• {title}: {err}" for title, err in errors)
            QMessageBox.warning(self, "업데이트 결과", msg)
        else:
            QMessageBox.information(self, "업데이트 결과", msg)
        self._scan()  # 결과 반영

    # ================================================================ 종료
    def closeEvent(self, event):
        self._save_settings()
        for w in list(self._threads):
            w.requestInterruption()
            w.wait(5000)
        super().closeEvent(event)
