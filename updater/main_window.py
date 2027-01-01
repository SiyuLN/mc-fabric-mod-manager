"""메인 창: 화면 구성과 작업 흐름(버전 목록 → 업데이트 확인 → 업데이트)."""
from __future__ import annotations

import re
from datetime import datetime
from functools import partial
from pathlib import Path

from PySide6.QtCore import QStandardPaths, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QMainWindow, QMessageBox, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from . import theme
from .add_dialog import AddModDialog
from .config import APP_SUBTITLE, APP_TITLE, APP_VERSION, LOADER, new_backup_dir
from .delete_dialog import DeleteDialog
from .dependencies import DependencyIndex
from .installer import remove_mod
from .mod_table import EMPTY_HINT, ModTable
from .modpack import ImportPlan, export_pack, plan_import
from .modrinth_api import ModrinthError, get_release_versions
from .mods import LocalMod, Status
from .pack_dialogs import ExportDialog, ImportDialog
from .settings import AppSettings
from .ui_common import BatchProgressBar, ThreadRunner, result_text, show_result, show_with_folder
from .update_dialog import UpdateDialog, is_change_only
from .workers import BatchWorker, IconWorker, ScanWorker, TaskWorker, import_worker, update_worker

WINDOW_SIZE = (1100, 680)
PACK_FILTER = "모드 목록 (*.mrpack)"
NO_JARS_TEXT = "이 폴더에 .jar 파일이 없습니다."
RECHECK_TEXT = "  ·  선택이 바뀌었습니다. 다시 확인하세요."
DEPS_TIP = ("목록의 모드에 필요하지만 설치되지 않은 의존 모드를 설치합니다.\n"
            "모드를 우클릭하면 그 모드의 의존 모드만 설치할 수 있습니다.")


class MainWindow(ThreadRunner, QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_TITLE)
        self.settings = AppSettings()
        self.mods: list[LocalMod] = []
        self.dep_index = DependencyIndex([], {})
        self._checked_gv = ""  # 마지막으로 업데이트 확인한 게임 버전 (모드 추가 검색 기준)
        self.releases: list[str] = []
        self.theme_name = theme.normalize(self.settings.theme)
        self._init_threads()
        self._busy = False
        self._scan_prerelease = False     # 마지막으로 확인한 기준에 Alpha / Beta가 포함됐는지
        self._pending_prerelease = False  # 지금 확인 중인 기준 (성공하면 위로 옮김)
        self._backup_dir: Path | None = None
        self._change_only = False  # 이번 업데이트가 모두 낮은 게임 버전용으로 바꾸는 것인지
        self._exported_count = 0
        self._import_gv = ""  # 가져온 목록 파일의 게임 버전

        self._build_ui()
        self.folder_edit.setText(str(self.settings.folder))
        self.backup_check.setChecked(self.settings.backup)
        self._apply_theme(self.theme_name)
        self._fit_initial_size()
        self._load_releases()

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
        self.table.rows_selected.connect(self._update_delete_button)
        self.table.delete_requested.connect(self._delete_selected)
        # 표는 키보드 포커스를 받지 않으므로 창 전체의 단축키로 (선택한 모드가 없으면 아무 일도 없음)
        QShortcut(QKeySequence(Qt.Key_Delete), self, activated=self._delete_selected)
        self.table.install_deps_requested.connect(lambda: self._open_deps_dialog(self.table.selected_mods()))
        # 표와 그 아래 정보 줄(개수 · 색 설명)은 한 덩어리로 가깝게
        table_box = QVBoxLayout()
        table_box.setSpacing(6)
        table_box.addWidget(self.table, 1)
        table_box.addLayout(self._build_info_row())
        lay.addLayout(table_box, 1)
        lay.addLayout(self._build_footer())

    def _build_header(self) -> QHBoxLayout:
        titles = QVBoxLayout()
        titles.setSpacing(2)
        self.title_label = QLabel(objectName="title")
        titles.addWidget(self.title_label)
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
        self.folder_edit = QLineEdit(placeholderText="모드 폴더 경로", readOnly=True)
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
            toolTip="체크하면 정식(Release) 버전뿐 아니라 Alpha / Beta 버전도 찾습니다.\n"
                    "‘업데이트 확인’을 누르면 적용되고, 모드 추가와 의존 모드 설치에도 함께 적용됩니다.")
        self.checked_version_label = QLabel("확인한 버전: —", objectName="muted")
        self.gv_combo.currentIndexChanged.connect(self._update_checked_label)
        self.prerelease_check.toggled.connect(self._update_checked_label)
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
        self.add_btn = QPushButton("모드 추가", objectName="small", enabled=False,
                                   toolTip="Modrinth에서 모드를 검색해 설치합니다.\n‘업데이트 확인’ 후 사용할 수 있습니다.")
        self.add_btn.clicked.connect(lambda: self._open_add_dialog())
        self.delete_btn = QPushButton("모드 삭제", objectName="small", enabled=False,
                                      toolTip="목록에서 선택한 모드를 삭제합니다.\n"
                                              "Ctrl / Shift로 여러 개를 고를 수 있고, Delete 키나 우클릭으로도 삭제됩니다.")
        self.delete_btn.clicked.connect(self._delete_selected)
        self.deps_btn = QPushButton("의존 모드 설치", objectName="small", enabled=False,
                                    toolTip=DEPS_TIP)
        self.deps_btn.clicked.connect(lambda: self._open_deps_dialog(self.mods))
        self.import_btn = QPushButton("목록 가져오기", objectName="small",
                                      toolTip="다른 사람에게 받은 모드 목록 파일(.mrpack)을 열어\n"
                                              "현재 모드 폴더에 같은 버전의 모드를 설치합니다.")
        self.import_btn.clicked.connect(self._import_pack)
        self.export_btn = QPushButton("목록 내보내기", objectName="small", enabled=False,
                                      toolTip="설치된 모드의 이름과 버전 정보를 작은 파일(.mrpack)로 저장합니다.\n"
                                              "다른 사람에게 보내거나 백업용으로 쓸 수 있습니다.\n"
                                              "‘업데이트 확인’ 후 사용할 수 있습니다.")
        self.export_btn.clicked.connect(self._export_pack)
        self.legend_label = QLabel(objectName="muted",
                                   toolTip="목록에서 모드 하나를 선택하면 그 모드에 필요한 모드와\n"
                                           "그 모드를 사용하는 모드가 색으로 표시됩니다.")
        self.only_outdated = QCheckBox("업데이트 가능한 모드만 보기")
        self.only_outdated.toggled.connect(lambda on: self.table.set_outdated_only(on))
        self.summary_label = QLabel("", objectName="muted")
        self.select_all_btn = QPushButton("전체 체크", objectName="small", enabled=False)
        self.select_all_btn.clicked.connect(lambda: self.table.set_all_checked(True))
        self.select_none_btn = QPushButton("체크 해제", objectName="small", enabled=False)
        self.select_none_btn.clicked.connect(lambda: self.table.set_all_checked(False))

        tools = QHBoxLayout()
        tools.setSpacing(10)
        tools.addWidget(self.add_btn)
        tools.addWidget(self.delete_btn)
        tools.addWidget(self.deps_btn)
        tools.addSpacing(8)
        tools.addWidget(self.import_btn)
        tools.addWidget(self.export_btn)
        tools.addSpacing(8)
        tools.addStretch(1)
        tools.addWidget(self.only_outdated)
        tools.addSpacing(8)
        tools.addWidget(self.select_all_btn)
        tools.addWidget(self.select_none_btn)
        return tools

    def _build_info_row(self) -> QHBoxLayout:
        """표 바로 아래: 왼쪽 개수 표시, 오른쪽 의존 관계 색 설명."""
        info = QHBoxLayout()
        info.setContentsMargins(4, 0, 4, 0)
        info.addWidget(self.summary_label)
        info.addStretch(1)
        info.addWidget(self.legend_label)
        return info

    def _build_footer(self) -> QHBoxLayout:
        self.status_label = QLabel("폴더를 선택하고 ‘업데이트 확인’을 누르세요.", objectName="muted")
        self.progress = BatchProgressBar(220)
        self.backup_check = QCheckBox(
            "기존 파일 백업", toolTip="모드를 업데이트, 교체, 삭제할 때 기존 파일을 지우지 않고\n"
                                      "모드 폴더 안의 ‘backup 날짜-시간’ 폴더로 옮깁니다.")
        self.update_btn = QPushButton("체크한 모드 업데이트", objectName="primary", enabled=False)
        self.update_btn.clicked.connect(self._update_selected)

        # 다운로드 중인 모드 이름처럼 길이를 알 수 없는 글은 창을 넓히지 않고 잘리게 함
        self.status_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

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

    def _set_busy(self, busy: bool, text: str = ""):
        self._busy = busy
        for w in (self.scan_btn, self.browse_btn, self.folder_edit, self.gv_combo, self.prerelease_check,
                  self.backup_check, self.table):
            w.setEnabled(not busy)
        for w in (self.select_all_btn, self.select_none_btn):
            w.setEnabled(not busy and bool(self.mods))
        self.add_btn.setEnabled(not busy and bool(self._checked_gv))
        self.import_btn.setEnabled(not busy)
        self.export_btn.setEnabled(not busy and bool(self.mods))
        self._update_deps_button()
        self._update_delete_button()
        self.progress.setVisible(busy)
        if busy:
            self.progress.busy()
        self._update_action_button()
        if text:
            self.status_label.setText(text)

    def _show_failure(self, title: str, msg: str):
        self._set_busy(False, title)
        QMessageBox.critical(self, title, msg)

    def _start_batch(self, worker: BatchWorker, text: str, done):
        """여러 모드를 차례로 내려받는 작업 시작 (업데이트, 목록 가져오기)."""
        self._set_busy(True, text)
        self.progress.start_batch(len(worker.items))
        self._start(worker, progress=self._on_batch_progress, file_progress=self.progress.set_bytes, done=done)

    def _on_batch_progress(self, i: int, n: int, title: str):
        self.progress.set_item(i)
        self.status_label.setText(f"다운로드 중 ({i + 1}/{n}) · {title}")

    def _new_backup_dir(self) -> Path | None:
        """‘기존 파일 백업’이 켜져 있으면 이번 작업에서 쓸 백업 폴더."""
        return new_backup_dir(self.folder) if self.backup_check.isChecked() else None

    def _apply_theme(self, name: str):
        self.theme_name = theme.normalize(name)
        colors = theme.apply(QApplication.instance(), self.theme_name)
        self.title_label.setText(
            f"{APP_TITLE} <span style='font-size:10pt; font-weight:400; color:{colors['muted']}'>v{APP_VERSION}</span>")
        self.legend_label.setText(
            f"<span style='color:{colors['dep_mark']}'>■</span> 필요한 모드&nbsp;&nbsp;"
            f"<span style='color:{colors['user_mark']}'>■</span> 사용하는 모드")
        self.table.set_theme_colors(colors)
        self._update_checked_label()
        # 버튼에는 '바꿀 대상' 테마를 표시
        self.theme_btn.setText("라이트 모드" if self.theme_name == "dark" else "다크 모드")
        self.settings.theme = self.theme_name

    def _fit_initial_size(self):
        """글자가 가장 길어지는 경우(개수 표시, 버튼 숫자, 진행 막대 등)를 미리 넣어 보고
        그때 필요한 너비로 시작해서, 사용 중에 창이 저절로 넓어지지 않게 합니다."""
        worst = [
            (self.summary_label, "  ·  ".join(
                f"{k} 999" for k in ("전체", "중복", "업데이트", "버전 변경", "최신", "호환 없음", "미등록"))),
            (self.delete_btn, "모드 삭제 (999)"),
            (self.deps_btn, "의존 모드 설치 (999)"),
            (self.update_btn, "체크한 모드 업데이트 (999)"),
            (self.checked_version_label, f"확인한 버전: 88.88.88 (Alpha / Beta 포함){RECHECK_TEXT}"),
            (self.theme_btn, max("라이트 모드", "다크 모드", key=len)),
        ]
        saved = [(w, w.text()) for w, _ in worst]
        for w, text in worst:
            w.setText(text)
        self.progress.show()
        self.centralWidget().layout().activate()
        width = self.minimumSizeHint().width()
        self.progress.hide()
        for w, text in saved:
            w.setText(text)
        width = max(WINDOW_SIZE[0], width + 10)
        if screen := self.screen():  # 작은 화면(배율 큰 노트북 등)에서는 화면 안에 들어오게
            width = min(width, screen.availableGeometry().width() - 40)
        self.resize(width, WINDOW_SIZE[1])

    def _update_action_button(self):
        n = len(self.table.checked_mods())
        self.update_btn.setText(f"체크한 모드 업데이트 ({n})" if n else "체크한 모드 업데이트")
        self.update_btn.setEnabled(n > 0 and not self._busy)

    def _update_checked_label(self, *_):
        """목록이 어떤 기준으로 확인한 것인지 표시. 그 뒤에 게임 버전이나 Alpha / Beta 선택을 바꿨으면 다시 확인하도록 안내."""
        text, tip = f"확인한 버전: {self._checked_gv or '—'}", ""
        if self._checked_gv:
            if self._scan_prerelease:
                text += " (Alpha / Beta 포함)"
            selected = self.gv_combo.currentData()  # None = 자동 감지
            if (selected and selected != self._checked_gv
                    or self.prerelease_check.isChecked() != self._scan_prerelease):
                color = theme.THEMES[self.theme_name]["notice"]
                text += f"<span style='color:{color}'>{RECHECK_TEXT.replace(' ', '&nbsp;')}</span>"
                tip = ("목록과 모드 추가, 업데이트는 아직 이전에 확인한 기준을 따릅니다.\n"
                       "‘업데이트 확인’을 누르면 새로 선택한 기준이 적용됩니다.")
        self.checked_version_label.setText(text)
        self.checked_version_label.setToolTip(tip)

    def _update_summary(self):
        counts = {s: 0 for s in Status}
        for m in self.mods:
            counts[m.status] += 1
        parts = [f"전체 {len(self.mods)}"]
        if counts[Status.DUPLICATE]:
            parts.append(f"중복 {counts[Status.DUPLICATE]}")
        parts.append(f"업데이트 {counts[Status.OUTDATED]}")
        if counts[Status.CHANGE]:
            parts.append(f"버전 변경 {counts[Status.CHANGE]}")
        parts.append(f"최신 {counts[Status.UP_TO_DATE]}")
        if counts[Status.INCOMPATIBLE]:
            parts.append(f"호환 없음 {counts[Status.INCOMPATIBLE]}")
        if counts[Status.UNKNOWN]:
            parts.append(f"미등록 {counts[Status.UNKNOWN]}")
        self.summary_label.setText("  ·  ".join(parts) if self.mods else "")

    # ================================================================ 게임 버전 목록
    def _load_releases(self):
        self._start(TaskWorker(get_release_versions), done=self._on_tags, failed=self._on_tags_failed)

    def _on_tags(self, releases: list[str]):
        self.releases = releases
        self.status_label.setToolTip("")
        if not releases:
            return
        self.gv_combo.clear()
        for v in releases:  # 최신순
            self.gv_combo.addItem(v, v)
        # 마지막으로 확인한 버전. 처음 실행했거나 목록에 없으면 최신 릴리스
        self.gv_combo.setCurrentIndex(max(0, self.gv_combo.findData(self.settings.game_version)))

    def _on_tags_failed(self, msg: str):
        self.status_label.setText("게임 버전 목록을 불러오지 못했습니다. ‘업데이트 확인’을 누르면 다시 시도합니다.")
        self.status_label.setToolTip(msg)

    # ================================================================ 폴더
    def _browse(self):
        path = QFileDialog.getExistingDirectory(self, "모드 폴더 선택", str(self.folder))
        if path and Path(path) != self.folder:
            self.folder_edit.setText(str(Path(path)))
            self._save_settings()
            self._clear_mods()

    def _clear_mods(self):
        """다른 폴더를 고르면 이전 폴더의 모드에 작업하지 않도록 목록을 비웁니다."""
        self.mods, self.dep_index, self._checked_gv = [], DependencyIndex([], {}), ""
        self.table.set_placeholder(EMPTY_HINT)
        self.table.set_mods([], self.dep_index)
        self._update_summary()
        self._update_checked_label()
        self._set_busy(False, "폴더를 바꿨습니다. ‘업데이트 확인’을 누르세요.")

    def _warn_no_folder(self):
        # 보이지 않는 줄바꿈 방지 문자를 넣어 'C:' 뒤에서 경로가 끊기지 않게 함
        path = str(self.folder).replace(":", ":\u2060")
        QMessageBox.warning(self, "폴더 없음", f"폴더를 찾을 수 없습니다. ‘찾아보기…’로 다시 골라 주세요.\n\n{path}")

    def _open_folder(self):
        if self.folder.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.folder)))
        else:
            self._warn_no_folder()

    # ================================================================ 업데이트 확인
    def _scan(self):
        if not self.folder.is_dir():
            self._warn_no_folder()
            return
        self._save_settings()
        self._pending_prerelease = self.prerelease_check.isChecked()
        self._set_busy(True, "업데이트 확인 시작…")
        self.table.set_placeholder("모드를 확인하는 중…")
        worker = ScanWorker(self.folder, LOADER, self.gv_combo.currentData(),
                            self.releases, self._pending_prerelease)
        self._start(worker, progress=self._on_scan_progress,
                    done=self._on_scan_done, failed=self._on_scan_failed)

    def _on_scan_progress(self, i: int, n: int, text: str):
        if n:
            self.progress.setRange(0, n)
            self.progress.setValue(i)
        else:
            self.progress.busy()
        self.status_label.setText(text)

    def _on_scan_failed(self, msg: str):
        self.table.set_placeholder(EMPTY_HINT)
        self._show_failure("업데이트 확인 실패", msg)

    def _on_scan_done(self, mods: list[LocalMod], game_version: str, projects: dict):
        self.mods = mods
        self.dep_index = DependencyIndex(mods, projects)
        self._checked_gv = game_version
        self._scan_prerelease = self._pending_prerelease
        if game_version:
            self.settings.game_version = game_version
        self.table.set_placeholder(EMPTY_HINT if mods else NO_JARS_TEXT)
        self.table.set_mods(mods, self.dep_index, game_version)
        self._update_summary()
        self._set_busy(False)
        if not self.releases:  # 시작할 때 버전 목록을 못 받았으면(인터넷 끊김 등) 다시 받기
            self._load_releases()

        self._update_checked_label()
        self.status_label.setText(self._scan_result_text())
        urls = {m.project_id: m.project["icon_url"] for m in mods
                if m.project and m.project.get("icon_url") and not self.table.has_icon(m.project_id)}
        if urls:
            self._start(IconWorker(urls), icon_ready=self.table.set_icon)

    def _scan_result_text(self) -> str:
        if not self.mods:
            return NO_JARS_TEXT
        if not self._checked_gv:
            return "게임 버전을 알아내지 못했습니다. 게임 버전을 직접 선택하고 다시 확인하세요."
        conflicts = sum(self.dep_index.has_conflict(m) for m in self.mods)
        return (f"업데이트 확인 완료 · {datetime.now():%H:%M:%S}"
                + (f" · 충돌하는 모드 {conflicts}개" if conflicts else "")
                + (" · Fabric API가 없습니다" if self.dep_index.lacks_fabric_api else ""))

    # ================================================================ 업데이트
    def _update_selected(self):
        mods = self.table.checked_mods()
        if not mods or not self._confirm_update(mods):
            return
        self._save_settings()
        self._backup_dir = self._new_backup_dir()
        self._change_only = is_change_only(mods)
        self._start_batch(update_worker(mods, self._backup_dir),
                          "버전 변경 시작…" if self._change_only else "업데이트 시작…", self._on_update_done)

    def _confirm_update(self, mods: list[LocalMod]) -> bool:
        issues = self.dep_index.versions.new_issues({m.path for m in mods})
        dialog = UpdateDialog(self, mods, self.table.icons, self.backup_check.isChecked(), issues)
        return dialog.exec() == QDialog.Accepted

    def _on_update_done(self, ok: int, errors: list):
        if self._change_only:
            name, text = "버전 변경", result_text(ok, "변경", "모드의 버전을")
        else:
            name, text = "업데이트", result_text(ok, "업데이트")
        self._set_busy(False, f"{name} 완료: 성공 {ok}, 실패 {len(errors)}")
        show_result(self, f"{name} 결과", text, errors, self._backup_dir if ok else None)
        self._scan()  # 결과 반영

    # ================================================================ 추가 / 삭제
    def _update_delete_button(self, *_):
        n = len(self.table.selected_mods())
        self.delete_btn.setText(f"모드 삭제 ({n})" if n > 1 else "모드 삭제")
        self.delete_btn.setEnabled(n > 0 and not self._busy)

    def _update_deps_button(self):
        missing = self.dep_index.missing_dependencies(self.mods)
        required = sum(d.kind == "required" for d in missing)
        self.deps_btn.setText(f"의존 모드 설치 ({len(missing)})" if missing else "의존 모드 설치")
        self.deps_btn.setEnabled(bool(missing) and not self._busy and bool(self._checked_gv))
        count = f"\n\n설치되지 않은 의존 모드: 필수 {required}개, 선택 {len(missing) - required}개" if missing else ""
        self.deps_btn.setToolTip(DEPS_TIP + count)

    def _open_add_dialog(self, preset=None):
        """모드 추가 창. preset(미설치 의존 모드 목록)을 주면 검색 대신 그 목록으로 시작."""
        if self._busy or not self._checked_gv:
            return
        dialog = AddModDialog(self, self.folder, self._checked_gv, self._scan_prerelease,
                              self.dep_index.installed_ids, theme.THEMES[self.theme_name], preset,
                              self.dep_index)
        dialog.exec()
        if dialog.installed_count:
            self._scan()  # 목록에 반영

    def _open_deps_dialog(self, mods: list[LocalMod]):
        if missing := self.dep_index.missing_dependencies(mods):
            self._open_add_dialog(missing)

    def _delete_selected(self):
        mods = self.table.selected_mods()
        if self._busy or not mods:
            return
        dialog = DeleteDialog(self, mods, self.dep_index, self.backup_check.isChecked())
        if dialog.exec() != QDialog.Accepted:
            return
        targets = dialog.removal()
        backup_dir = self._new_backup_dir()
        errors = []
        for m in targets:
            try:
                remove_mod(m, backup_dir)
            except ModrinthError as e:
                errors.append((m.title, str(e)))
        ok = len(targets) - len(errors)
        show_result(self, "삭제 결과", result_text(ok, "삭제"), errors, backup_dir if ok else None)
        self._scan()  # 목록에 반영

    # ================================================================ 모드 목록 파일 (.mrpack)
    def _export_pack(self):
        if self._busy or not self.mods:
            return
        dialog = ExportDialog(self, self.mods, self._checked_gv, self.releases)
        if dialog.exec() != QDialog.Accepted:
            return
        documents = QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation)
        filename = re.sub(r'[<>:"/\\|?*]', "_", dialog.name) + ".mrpack"
        path, _ = QFileDialog.getSaveFileName(self, "목록 내보내기", str(Path(documents) / filename), PACK_FILTER)
        if not path:
            return
        self._exported_count = dialog.exported_count
        self._set_busy(True, "모드 목록 저장 중…")
        self._start(TaskWorker(partial(export_pack, Path(path), dialog.name, dialog.game_version,
                                       self.mods, dialog.include_unregistered)),
                    done=self._on_export_done, failed=self._on_export_failed)

    def _on_export_done(self, path: Path):
        self._set_busy(False, f"목록 내보내기 완료 · {path.name}")
        show_with_folder(self, "목록 내보내기", f"{self._exported_count}개 모드의 목록을 저장했습니다.\n\n{path.name}",
                         path.parent, "폴더 열기")

    def _on_export_failed(self, msg: str):
        self._show_failure("목록 내보내기 실패", msg)

    def _import_pack(self):
        if self._busy:
            return
        if not self.folder.parent.is_dir():  # mods 폴더 자체는 없으면 설치할 때 만듦
            self._warn_no_folder()
            return
        documents = QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation)
        path, _ = QFileDialog.getOpenFileName(self, "목록 가져오기", documents, PACK_FILTER)
        if not path:
            return
        self._set_busy(True, "모드 목록을 확인하는 중…")
        self._start(TaskWorker(partial(plan_import, Path(path), self.folder)),
                    done=self._on_import_planned, failed=self._on_import_failed)

    def _on_import_failed(self, msg: str):
        self._show_failure("목록 가져오기 실패", msg)

    def _on_import_planned(self, plan: ImportPlan):
        self._set_busy(False, "모드 목록 확인 완료")
        if not plan.items:
            QMessageBox.information(self, "목록 가져오기", "이 파일에는 설치할 모드가 없습니다.")
            return
        dialog = ImportDialog(self, plan, self.backup_check.isChecked(), theme.THEMES[self.theme_name])
        if dialog.exec() != QDialog.Accepted:
            return
        items = dialog.chosen()
        self._save_settings()
        self._import_gv = plan.pack.game_version
        self._backup_dir = self._new_backup_dir()
        self._start_batch(import_worker(items, plan.pack.path, self.folder, self._backup_dir), "모드 설치 시작…",
                          self._on_import_done)

    def _on_import_done(self, ok: int, errors: list):
        self._set_busy(False, f"목록 가져오기 완료: 성공 {ok}, 실패 {len(errors)}")
        replaced = self._backup_dir is not None and self._backup_dir.is_dir()
        show_result(self, "목록 가져오기", result_text(ok, "설치"), errors,
                    self._backup_dir if replaced else None)
        if (i := self.gv_combo.findData(self._import_gv)) >= 0:  # 가져온 목록의 게임 버전으로 확인
            self.gv_combo.setCurrentIndex(i)
        if self.folder.is_dir():
            self._scan()

    # ================================================================ 종료
    def closeEvent(self, event):
        self._save_settings()
        self.settings.sync()
        self.hide()  # 진행 중인 작업이 멈출 때까지 기다리는 동안 멈춘 창이 보이지 않게
        self._stop_threads(wait_ms=5000)
        super().closeEvent(event)
