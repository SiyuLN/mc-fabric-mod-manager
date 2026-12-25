"""모드 목록 파일(.mrpack) 내보내기 / 가져오기 창."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QPushButton, QTreeWidgetItem, QVBoxLayout,
)

from .links import LinkTree
from .modpack import ImportItem, ImportPlan, installed_file, suggest_game_version, supports
from .modrinth_api import project_page_url
from .mods import LocalMod
from .ui_common import ICON_SIZE, ThreadRunner, bullet_list, issues_text, rounded_icon
from .workers import IconWorker

LIST_LIMIT = 6
ISSUE_LIMIT = 4
MAX_ROWS = 9  # 이보다 많으면 스크롤
REST_HEIGHT = 600  # 가져오기 창에서 경고가 모두 나올 때 목록을 뺀 나머지 높이


def _max_rows(screen_height: int) -> int:
    """작은 화면에서도 창이 화면 안에 들어오도록 목록에 보여 줄 최대 줄 수."""
    return max(3, min(MAX_ROWS, (screen_height - REST_HEIGHT) // (ICON_SIZE + 12)))


def _buttons(dialog: QDialog, ok_text: str) -> tuple[QHBoxLayout, QPushButton]:
    row = QHBoxLayout()
    row.addStretch(1)
    cancel = QPushButton("취소")
    cancel.clicked.connect(dialog.reject)
    ok = QPushButton(ok_text, objectName="primary", default=True)
    ok.clicked.connect(dialog.accept)
    row.addWidget(cancel)
    row.addWidget(ok)
    return row, ok


def _warn_box(text: str) -> QFrame:
    box = QFrame(objectName="warnBox")
    lay = QVBoxLayout(box)
    lay.setContentsMargins(12, 10, 12, 10)
    lay.addWidget(QLabel(text, objectName="warn"))
    return box


class _ImportTree(LinkTree):
    def is_link(self, index) -> bool:
        """Modrinth에 등록된 모드의 이름만 링크."""
        return super().is_link(index) and bool(index.data(Qt.UserRole).project)


class ExportDialog(QDialog):
    def __init__(self, parent, mods: list[LocalMod], checked_version: str, releases: list[str]):
        super().__init__(parent)
        self.setWindowTitle("목록 내보내기")
        self.setMinimumWidth(520)
        self.mods = mods
        self.registered = [m for m in mods if installed_file(m)]
        unregistered = [m for m in mods if not installed_file(m)]

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        lay.addWidget(QLabel(f"{len(mods)}개 모드의 목록을 내보냅니다.", objectName="dialogTitle"))
        lay.addWidget(QLabel("받는 사람은 이 프로그램의 ‘목록 가져오기’나 Modrinth App, Prism Launcher 등에서\n"
                             "파일을 열어 같은 버전의 모드를 한 번에 설치할 수 있습니다.", objectName="muted"))

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        self.name_edit = QLineEdit("내 모드 목록", maxLength=60)
        self.name_edit.textChanged.connect(self._refresh)
        self.gv_combo = QComboBox(maxVisibleItems=10)
        suggested = suggest_game_version(self.registered, checked_version, releases)
        self.gv_combo.addItems(releases or ([suggested] if suggested else []))
        self.gv_combo.setCurrentText(suggested)
        self.gv_combo.currentTextChanged.connect(self._refresh)
        self.support_label = QLabel(objectName="muted")
        grid.addWidget(QLabel("목록 이름", objectName="field"), 0, 0)
        grid.addWidget(self.name_edit, 0, 1, 1, 2)
        grid.addWidget(QLabel("게임 버전", objectName="field"), 1, 0)
        grid.addWidget(self.gv_combo, 1, 1)
        grid.addWidget(self.support_label, 1, 2)
        grid.setColumnStretch(2, 1)
        lay.addLayout(grid)

        if copies := [m for m in mods if m.copies]:
            lay.addWidget(_warn_box("⚠ 같은 모드가 여러 개 있어 받는 사람에게도 중복으로 설치됩니다.\n"
                                    "하나만 남기고 삭제한 뒤 내보내는 것이 좋습니다.\n"
                                    + bullet_list([m.path.name for m in copies], LIST_LIMIT)))
        self.include_check = QCheckBox("이 모드들의 .jar 파일도 함께 넣기")
        self.include_check.toggled.connect(self._refresh)
        if unregistered:
            lay.addWidget(_warn_box(
                f"Modrinth에 없는 모드 {len(unregistered)}개는 파일을 함께 넣지 않으면 목록에서 빠집니다.\n"
                + bullet_list([m.path.name for m in unregistered], LIST_LIMIT)))
            lay.addWidget(self.include_check)
            lay.addWidget(QLabel("재배포를 금지한 모드도 있으니, 다른 사람에게 줄 때는 확인하세요.", objectName="muted"))

        row, self.ok_btn = _buttons(self, "저장…")
        lay.addSpacing(4)
        lay.addLayout(row)
        self._refresh()

    @property
    def name(self) -> str:
        return self.name_edit.text().strip()

    @property
    def game_version(self) -> str:
        return self.gv_combo.currentText()

    @property
    def include_unregistered(self) -> bool:
        return self.include_check.isChecked()

    @property
    def exported_count(self) -> int:
        return len(self.mods) if self.include_unregistered else len(self.registered)

    def _refresh(self, *_):
        ok = sum(supports(m, self.game_version) for m in self.registered)
        self.support_label.setText(f"모드 {len(self.registered)}개 중 {ok}개가 이 버전을 지원" if self.registered else "")
        self.ok_btn.setEnabled(bool(self.name and self.game_version and self.exported_count))


class ImportDialog(ThreadRunner, QDialog):
    COL_NAME, COL_VERSION, COL_STATE = range(3)

    def __init__(self, parent, plan: ImportPlan, backup: bool, colors: dict):
        super().__init__(parent)
        self.setWindowTitle("목록 가져오기")
        self.resize(760, 0)
        self.plan, self.colors = plan, colors
        self._init_threads()

        pack = plan.pack
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        title = QLabel(pack.name, objectName="dialogTitle", textFormat=Qt.PlainText, wordWrap=True)
        lay.addWidget(title)
        done = sum(i.installed for i in plan.items)
        lay.addWidget(QLabel(f"Fabric · {pack.game_version} · 모드 {len(plan.items)}개"
                             + (f" (이미 설치됨 {done}개)" if done else ""),
                             objectName="muted", textFormat=Qt.PlainText))

        self.tree = self._build_tree()
        lay.addWidget(self.tree)

        # 체크한 모드를 설치하면 버전이 맞지 않게 될 때만 보이는 경고
        self.issue_box = _warn_box("")
        self.issue_label = self.issue_box.findChild(QLabel)
        self.issue_label.setTextFormat(Qt.PlainText)
        self.issue_label.setWordWrap(True)
        self.issue_box.hide()
        self._checked: list[ImportItem] | None = None  # 마지막으로 충돌을 확인한 선택
        lay.addWidget(self.issue_box)
        if any(not i.version and not i.installed for i in plan.items):
            lay.addWidget(_warn_box("⚠ 주황색 모드는 Modrinth에 등록되지 않아 안전한지 확인할 수 없습니다.\n"
                                    "파일을 준 사람을 믿을 수 있을 때만 체크하세요."))
        if bad := plan.mismatched:
            lay.addWidget(_warn_box(f"⚠ 폴더에 이미 있는 모드 {len(bad)}개는 {pack.game_version}용이 아닐 수 있습니다.\n"
                                    + bullet_list([m.title for m in bad], LIST_LIMIT)))
        notes = []
        if any(i.replaces for i in plan.items):
            notes.append("버전이 다른 모드는 목록의 버전으로 바꾸고, 이전 파일은 "
                         + ("backup 폴더로 옮깁니다." if backup else "삭제합니다. (‘기존 파일 백업’ 꺼짐)"))
        if plan.others:
            notes.append(f"목록에 없는 기존 모드 {len(plan.others)}개는 그대로 둡니다.")
        if pack.skipped:
            notes.append(f"설정 파일 등 모드가 아닌 항목 {pack.skipped}개는 가져오지 않습니다.")
        notes.append("게임이 실행 중이면 먼저 종료하세요.")
        lay.addWidget(QLabel("\n".join(notes), objectName="muted"))

        row, self.ok_btn = _buttons(self, "설치")
        lay.addSpacing(4)
        lay.addLayout(row)
        self._refresh()
        self.tree.itemChanged.connect(self._refresh)

        urls = {i.project["id"]: i.project["icon_url"] for i in plan.items
                if i.project and i.project.get("icon_url")}
        if urls:
            self._start(IconWorker(urls), icon_ready=self._on_icon)

    def _build_tree(self) -> LinkTree:
        t = _ImportTree()
        t.setRootIsDecorated(False)
        t.setHeaderLabels(["모드", "버전", "상태"])
        t.setIconSize(QSize(ICON_SIZE, ICON_SIZE))
        t.setFocusPolicy(Qt.NoFocus)
        t.setSelectionMode(LinkTree.NoSelection)
        for item in self.plan.items:
            t.addTopLevelItem(self._row(item))
        h = t.header()
        h.setStretchLastSection(False)
        h.setSectionResizeMode(self.COL_NAME, QHeaderView.Stretch)
        for col, width in ((self.COL_VERSION, 190), (self.COL_STATE, 220)):
            h.setSectionResizeMode(col, QHeaderView.Interactive)
            t.setColumnWidth(col, width)
        t.link_clicked.connect(self._open_page)
        rows = min(max(len(self.plan.items), 2), _max_rows(self.screen().availableGeometry().height()))
        t.setFixedHeight(h.sizeHint().height() + (ICON_SIZE + 12) * rows + 2 * t.frameWidth() + 2)
        return t

    def _row(self, item: ImportItem) -> QTreeWidgetItem:
        row = QTreeWidgetItem([item.title, item.version_number or "—", ""])
        row.setData(self.COL_NAME, Qt.UserRole, item)
        row.setToolTip(self.COL_VERSION, item.file.filename)
        row.setSizeHint(self.COL_NAME, QSize(0, ICON_SIZE + 12))  # 아이콘이 없어도 같은 높이
        row.setCheckState(self.COL_NAME, Qt.Unchecked)
        if item.installed:
            row.setFlags(Qt.ItemIsUserCheckable)
            text, color, tip = "설치됨", "muted", ""
        else:
            row.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
            old = ", ".join(m.current_version or m.path.name for m in item.replaces)
            text = f"교체 (현재 {old})" if old else "새로 설치"
            tip = "바뀌는 파일:\n" + "\n".join(f"• {m.path.name}" for m in item.replaces) if old else ""
            color = "text"
            if item.version:
                row.setCheckState(self.COL_NAME, Qt.Checked)
            else:  # 출처를 확인할 수 없는 파일은 직접 골라야 설치
                color = "notice"
                text += " · Modrinth 미등록"
        row.setText(self.COL_STATE, text)
        row.setToolTip(self.COL_STATE, f"{text}\n\n{tip}" if tip else text)
        row.setForeground(self.COL_STATE, QColor(self.colors[color]))
        return row

    def _rows(self):
        return [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]

    def chosen(self) -> list[ImportItem]:
        return [r.data(self.COL_NAME, Qt.UserRole) for r in self._rows()
                if r.flags() & Qt.ItemIsEnabled and r.checkState(self.COL_NAME) == Qt.Checked]

    def _refresh(self, *_):
        chosen = self.chosen()
        if chosen != self._checked:  # 아이콘이 도착할 때도 불리므로 선택이 바뀌었을 때만
            self._checked = chosen
            self._show_issues(chosen)
        n = len(chosen)
        self.ok_btn.setText(f"설치 ({n})" if n else "설치")
        self.ok_btn.setEnabled(n > 0)

    def _show_issues(self, chosen: list[ImportItem]):
        issues = self.plan.issues(chosen)
        if issues:
            self.issue_label.setText(issues_text(issues, "설치하면", ISSUE_LIMIT))
        self.issue_box.setVisible(bool(issues))
        self.layout().activate()
        self.resize(self.width(), 0)  # 경고가 사라지면 창 높이도 다시 줄임

    def _open_page(self, row: QTreeWidgetItem):
        if project := row.data(self.COL_NAME, Qt.UserRole).project:
            QDesktopServices.openUrl(QUrl(project_page_url(project)))

    def _on_icon(self, project_id: str, data: bytes):
        if icon := rounded_icon(data):
            for r in self._rows():
                project = r.data(self.COL_NAME, Qt.UserRole).project
                if project and project["id"] == project_id:
                    r.setIcon(self.COL_NAME, icon)

    def done(self, result: int):
        self._stop_threads()
        super().done(result)
