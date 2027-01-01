"""모드 목록 표 위젯."""
from __future__ import annotations

from html import escape
from pathlib import Path

from PySide6.QtCore import QModelIndex, QPersistentModelIndex, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QIcon, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView, QHeaderView, QMenu, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTableWidget,
    QTableWidgetItem,
)

from .dependencies import DependencyIndex
from .environment import version_environment
from .links import LinkMixin
from .modrinth_api import primary_file
from .mods import LocalMod, Status
from .ui_common import ICON_SIZE, open_project_page, prerelease_only_tip, rounded_icon
from .version_conflicts import VersionIssue

STATUS_LABEL = {
    Status.OUTDATED: "↑  업데이트 가능",
    Status.CHANGE: "↓  버전 변경",
    Status.UP_TO_DATE: "✓  최신",
    Status.INCOMPATIBLE: "호환 버전 없음",
    Status.UNKNOWN: "Modrinth 미등록",
    Status.DUPLICATE: "⚠  중복",
}
STATUS_ORDER = {s: i for i, s in enumerate((Status.DUPLICATE, Status.OUTDATED, Status.CHANGE, Status.INCOMPATIBLE,
                                            Status.UP_TO_DATE, Status.UNKNOWN))}
CHANGE_TIP = "설치된 모드보다 낮은 게임 버전을 선택했습니다.\n선택한 게임 버전용으로 바꾸려면 직접 체크하세요."
TIP_LIMIT = 15  # 툴팁에 나열할 '사용하는 모드'의 최대 개수
KIND_LABEL = {"required": "필수", "optional": "선택"}
# 목록이 비어 있을 때의 안내
EMPTY_HINT = "‘업데이트 확인’을 누르면 폴더의 모드가 여기에 표시됩니다."
NO_OUTDATED_HINT = "업데이트할 모드가 없습니다."
# 의존 관계 칸의 상태 → 글자색 (테마 색 이름)
DEPS_OK, DEPS_NOTICE, DEPS_WARN = "muted", "notice", "warn"


def duplicate_tooltip(mod: LocalMod) -> str:
    files = "\n".join(f"• {m.path.name}" for m in sorted([mod, *mod.copies], key=lambda m: m.path.name.lower()))
    return (f"같은 모드가 {len(mod.copies) + 1}개 있습니다.\n{files}\n\n"
            "하나만 남기고 삭제하세요. 정리한 뒤에 업데이트할 수 있습니다.")


def blocked_tooltip(issue: VersionIssue) -> str:
    return ("업데이트하면 다른 모드와 버전이 맞지 않게 되어 체크하지 않았습니다.\n"
            f"• {issue.mod.title}  →  {issue.text}\n\n"
            "그래도 업데이트하려면 직접 체크하세요.")


def dependency_tooltip(mod: LocalMod, index: DependencyIndex, colors: dict | None = None) -> str:
    """마우스를 올리면 나오는 설명 (HTML). 미설치 의존 모드는 색으로 구분(필수 빨강, 선택 주황)."""
    colors = colors or {}
    lines: list[str] = []

    def entry(text: str, color_key: str | None = None) -> str:
        line = f"&nbsp;&nbsp;• {escape(text)}"
        color = colors.get(color_key) if color_key else None
        return f"<span style='color:{color}'>{line}</span>" if color else line

    if issues := index.versions.issues(mod):
        lines.append("버전이 맞지 않는 모드 (게임이 실행되지 않을 수 있음)")
        lines += [entry(i.text, DEPS_WARN) for i in issues]
    if needs := index.needs(mod):
        lines.append("이 모드에 필요한 모드")
        for d in needs:
            text = f"{index.title(d.project_id)} — {KIND_LABEL[d.kind]}"
            if index.is_installed(d.project_id):
                lines.append(entry(text))
            else:
                lines.append(entry(f"{text} (미설치)", DEPS_WARN if d.kind == "required" else DEPS_NOTICE))
    if users := index.users(mod):
        lines.append("이 모드를 사용하는 모드")
        lines += [entry(f"{u.title} — {KIND_LABEL[k]}") for u, k in users[:TIP_LIMIT]]
        if len(users) > TIP_LIMIT:
            lines.append(f"&nbsp;&nbsp;… 외 {len(users) - TIP_LIMIT}개")
    if conflicts := index.conflicts(mod):
        lines.append("함께 쓸 수 없는 모드 (설치됨)")
        lines += [entry(index.title(pid), DEPS_WARN) for pid in conflicts]
    if not lines:
        return "의존 관계 없음" if mod.current else "Modrinth 정보가 없어 의존 관계를 알 수 없습니다."
    return "<p style='white-space:pre'>" + "<br>".join(lines) + "</p>"


class _HighlightDelegate(QStyledItemDelegate):
    """스타일시트가 칸 배경색(BackgroundRole)을 무시하므로 직접 칠합니다.
    선택된 행도 선택 배경을 직접 칠하고 '선택' 상태를 뺀 채 그려서, 글자색(의존 관계·상태 색)이 그대로 남습니다.
    (체크박스 칸은 선택할 수 없는 항목이라 이름 칸의 선택 여부를 봅니다.)"""
    _selected = False  # 지금 그리는 칸이 선택된 행인지

    def paint(self, painter, option, index):
        table = self.parent()
        sel = table.selectionModel()
        if table._colors and sel and sel.isSelected(index.siblingAtColumn(ModTable.COL_NAME)):
            painter.fillRect(option.rect, QColor(table._colors["sel_bg"]))
            opt = QStyleOptionViewItem(option)
            opt.state &= ~QStyle.State_Selected
            self._selected = True
            try:
                super().paint(painter, opt, index)
            finally:
                self._selected = False
            return
        brush = index.data(Qt.BackgroundRole)
        if brush is not None:
            painter.fillRect(option.rect, brush)
        super().paint(painter, option, index)

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        if self._selected:  # 관련 모드 배경색이 선택 배경을 덮지 않게
            option.backgroundBrush = QBrush()
        if self.parent().is_hovered(index):  # 마우스가 올라간 모드 이름(링크)
            option.font.setUnderline(True)


class ModTable(LinkMixin, QTableWidget):
    COL_CHECK, COL_NAME, COL_ENV, COL_CURRENT, COL_LATEST, COL_DEPS, COL_STATUS = range(7)
    NAME_COLUMN = COL_NAME
    HEADERS = ["", "모드", "환경", "현재 버전", "최신 버전", "의존 관계", "상태"]

    selection_changed = Signal()       # 업데이트 체크 상태가 바뀜
    rows_selected = Signal(int)        # 선택(하이라이트)된 행 수
    delete_requested = Signal()        # 우클릭 → 삭제
    install_deps_requested = Signal()  # 우클릭 → 선택한 모드의 미설치 의존 모드 설치

    def __init__(self, parent=None):
        super().__init__(0, len(self.HEADERS), parent)
        self._mods: list[LocalMod] = []
        self._index: DependencyIndex | None = None
        self._game_version = ""  # 목록을 확인한 게임 버전
        self._blocked: dict[Path, VersionIssue] = {}   # 업데이트하면 충돌하는 모드와 그 이유
        self._icons: dict[str, QIcon] = {}             # project_id -> 아이콘 (스캔 간 유지)
        self._rows_by_project: dict[str, list[int]] = {}
        self._colors: dict | None = None
        self._outdated_only = False
        self._placeholder = EMPTY_HINT
        self._init_links()
        self._setup()
        self.itemChanged.connect(lambda _item: self.selection_changed.emit())
        self.itemSelectionChanged.connect(self._on_row_selection)
        self.customContextMenuRequested.connect(self._show_menu)

    def _setup(self):
        self.setHorizontalHeaderLabels(self.HEADERS)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(42)
        self.setShowGrid(False)
        self.setAlternatingRowColors(True)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)  # Ctrl / Shift로 여러 개
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setIconSize(QSize(ICON_SIZE, ICON_SIZE))
        self.setWordWrap(False)
        self.setFocusPolicy(Qt.NoFocus)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.setItemDelegate(_HighlightDelegate(self))
        h = self.horizontalHeader()
        h.setHighlightSections(False)
        h.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        h.setSectionResizeMode(self.COL_CHECK, QHeaderView.Fixed)
        self.setColumnWidth(self.COL_CHECK, 40)
        h.setSectionResizeMode(self.COL_NAME, QHeaderView.Stretch)
        for col, width in ((self.COL_ENV, 100), (self.COL_CURRENT, 165), (self.COL_LATEST, 165),
                           (self.COL_DEPS, 135), (self.COL_STATUS, 130)):
            h.setSectionResizeMode(col, QHeaderView.Interactive)
            self.setColumnWidth(col, width)

    # ---------- 데이터 ----------
    def set_placeholder(self, text: str) -> None:
        """표가 비어 있을 때 가운데에 보일 안내 문구."""
        self._placeholder = text
        self.viewport().update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if any(not self.isRowHidden(r) for r in range(self.rowCount())):
            return
        text = NO_OUTDATED_HINT if self.rowCount() and self._outdated_only else self._placeholder
        if not text:
            return
        painter = QPainter(self.viewport())
        if self._colors:
            painter.setPen(QColor(self._colors["muted"]))
        painter.drawText(self.viewport().rect(), Qt.AlignCenter, text)
        painter.end()

    def set_mods(self, mods: list[LocalMod], index: DependencyIndex, game_version: str = "") -> None:
        self._mods = mods
        self._blocked = index.versions.blocked_updates()
        self._game_version = game_version
        self._index = index
        self._rows_by_project.clear()
        ordered = sorted(mods, key=lambda m: (STATUS_ORDER[m.status], m.title.lower(), m.path.name.lower()))
        with QSignalBlocker(self):
            self.clearSelection()
            self._set_hover(QModelIndex())
            self.setRowCount(0)
            self.setRowCount(len(ordered))
            for row, mod in enumerate(ordered):
                self._fill_row(row, mod)
            self._recolor()
        self._apply_filter()
        self.selection_changed.emit()
        self._on_row_selection()

    def _fill_row(self, row: int, mod: LocalMod) -> None:
        if pid := mod.project_id:
            self._rows_by_project.setdefault(pid, []).append(row)
        self.setItem(row, self.COL_CHECK, self._check_item(mod))
        self.setItem(row, self.COL_NAME, self._name_item(mod))
        env = version_environment(mod.current, mod.info)
        env_item = QTableWidgetItem(env.label)
        env_item.setToolTip(env.tip)
        self.setItem(row, self.COL_ENV, env_item)
        current = QTableWidgetItem(mod.current_version or "—")
        current.setToolTip(mod.path.name)
        self.setItem(row, self.COL_CURRENT, current)
        self.setItem(row, self.COL_LATEST, self._latest_item(mod))
        self.setItem(row, self.COL_DEPS, self._deps_item(mod))
        self.setItem(row, self.COL_STATUS, self._status_item(mod))

    def _check_item(self, mod: LocalMod) -> QTableWidgetItem:
        """바꿀 버전이 없으면 비활성화된 체크박스로 표시. 버전 변경과 충돌하는 업데이트는 직접 골라야 함."""
        item = QTableWidgetItem()
        item.setData(Qt.UserRole, mod)
        outdated = mod.status is Status.OUTDATED
        replaceable = outdated or mod.status is Status.CHANGE
        item.setFlags(Qt.ItemIsUserCheckable | (Qt.ItemIsEnabled if replaceable else Qt.NoItemFlags))
        item.setCheckState(Qt.Checked if outdated and mod.path not in self._blocked else Qt.Unchecked)
        return item

    def _name_item(self, mod: LocalMod) -> QTableWidgetItem:
        item = QTableWidgetItem(mod.title)
        if mod.project_id in self._icons:
            item.setIcon(self._icons[mod.project_id])
        return item

    def _latest_item(self, mod: LocalMod) -> QTableWidgetItem:
        item = QTableWidgetItem(mod.latest_version or "—")
        if file := primary_file(mod.latest):
            item.setToolTip(file["filename"])
        if mod.status is Status.OUTDATED:
            font = item.font()
            font.setBold(True)
            item.setFont(font)
        return item

    def _status_item(self, mod: LocalMod) -> QTableWidgetItem:
        text, tip = STATUS_LABEL[mod.status], ""
        if blocked := self._blocked.get(mod.path):
            text, tip = "↑  충돌 예상", blocked_tooltip(blocked)
        elif mod.status is Status.CHANGE:
            tip = CHANGE_TIP
        elif mod.status is Status.DUPLICATE:
            tip = duplicate_tooltip(mod)
        elif mod.status is Status.INCOMPATIBLE and mod.prerelease_only:
            text, tip = "정식 버전 없음", prerelease_only_tip(self._game_version)
        item = QTableWidgetItem(text)
        item.setToolTip(tip)
        return item

    def _deps_item(self, mod: LocalMod) -> QTableWidgetItem:
        index = self._index
        parts = []
        if needs := index.needs(mod):
            parts.append(f"필요 {len(needs)}")
        if users := index.users(mod):
            parts.append(f"사용처 {len(users)}")
        # 충돌이 아니면 글자는 개수만, 문제는 색으로 구분 (자세한 내용은 마우스를 올리면 나오는 설명에)
        if index.has_conflict(mod):
            parts = ["⚠  충돌"]
            level = DEPS_WARN
        elif index.missing_required(mod):
            level = DEPS_WARN    # 필수 의존 모드 없음: 빨강
        elif index.missing_optional(mod):
            level = DEPS_NOTICE  # 선택 의존 모드만 미설치: 주황
        else:
            level = DEPS_OK
        item = QTableWidgetItem(" · ".join(parts) or "—")
        item.setData(Qt.UserRole, level)  # 글자색은 _recolor에서 테마에 맞춰
        item.setToolTip(dependency_tooltip(mod, index, self._colors))
        return item

    def mod_at(self, row: int) -> LocalMod:
        return self.item(row, self.COL_CHECK).data(Qt.UserRole)

    def selected_mods(self) -> list[LocalMod]:
        """하이라이트(선택)된 행의 모드들 — 삭제 대상."""
        rows = self._selected_rows()
        return [self.mod_at(r) for r in rows]

    # ---------- 업데이트 체크 ----------
    def _is_checkable(self, row: int) -> bool:
        flags = self.item(row, self.COL_CHECK).flags()
        return bool(flags & Qt.ItemIsEnabled) and bool(flags & Qt.ItemIsUserCheckable)

    def checked_mods(self) -> list[LocalMod]:
        return [self.mod_at(r) for r in range(self.rowCount())
                if self._is_checkable(r) and self.item(r, self.COL_CHECK).checkState() == Qt.Checked]

    def set_all_checked(self, checked: bool) -> None:
        """보이는 행 중 체크 가능한 것만."""
        with QSignalBlocker(self):
            for r in range(self.rowCount()):
                if self._is_checkable(r) and not self.isRowHidden(r):
                    self.item(r, self.COL_CHECK).setCheckState(Qt.Checked if checked else Qt.Unchecked)
        self.selection_changed.emit()

    # ---------- 표시 ----------
    def set_outdated_only(self, enabled: bool) -> None:
        self._outdated_only = enabled
        self._apply_filter()
        self._on_row_selection()  # 숨긴 행은 선택에서 빠지므로 삭제 버튼과 색 표시도 맞춤

    def _apply_filter(self) -> None:
        for r in range(self.rowCount()):
            self.setRowHidden(r, self._outdated_only and self.mod_at(r).status is not Status.OUTDATED)

    def set_theme_colors(self, colors: dict) -> None:
        self._colors = colors
        with QSignalBlocker(self):
            self._recolor()
        self._on_row_selection()

    def _recolor(self) -> None:
        """항목에 직접 지정하는 색(환경, 상태, 최신 버전, 의존 관계)을 현재 테마에 맞춤."""
        if not self._colors:
            return
        for r in range(self.rowCount()):
            mod = self.mod_at(r)
            status = mod.status
            self.item(r, self.COL_ENV).setForeground(QColor(self._colors["muted"]))
            if status is Status.OUTDATED:
                self.item(r, self.COL_LATEST).setForeground(QColor(self._colors["strong"]))
            color = self._colors["notice"] if mod.path in self._blocked else self._colors["status"][status]
            self.item(r, self.COL_STATUS).setForeground(QColor(color))
            deps = self.item(r, self.COL_DEPS)
            deps.setForeground(QColor(self._colors[deps.data(Qt.UserRole)]))
            deps.setToolTip(dependency_tooltip(mod, self._index, self._colors))

    def _on_row_selection(self) -> None:
        """모드 하나를 고르면 그 모드가 필요로 하는 모드 / 그 모드를 쓰는 모드를 색으로 표시."""
        rows = self._selected_rows()
        self.rows_selected.emit(len(rows))
        with QSignalBlocker(self):
            for r in range(self.rowCount()):
                self._set_row_background(r, QBrush())
            if len(rows) == 1 and self._index and self._colors:
                self._highlight_related(self.mod_at(rows[0]))
        self.viewport().update()  # 체크박스 칸의 선택 배경도 다시 그리기

    def _highlight_related(self, mod: LocalMod) -> None:
        needs = {d.project_id for d in self._index.needs(mod)}
        users = {u.path for u, _ in self._index.users(mod)}
        for r in range(self.rowCount()):
            other = self.mod_at(r)
            if self._index.project_id(other) in needs:
                self._set_row_background(r, QColor(self._colors["dep_bg"]))
            elif other.path in users:
                self._set_row_background(r, QColor(self._colors["user_bg"]))

    def _set_row_background(self, row: int, background: QBrush | QColor) -> None:
        for c in range(self.columnCount()):
            self.item(row, c).setBackground(background)

    @property
    def icons(self) -> dict[str, QIcon]:
        """받아 둔 아이콘: project_id -> 아이콘"""
        return self._icons

    def has_icon(self, project_id: str) -> bool:
        return project_id in self._icons

    def set_icon(self, project_id: str, data: bytes) -> None:
        if not (icon := rounded_icon(data)):
            return
        self._icons[project_id] = icon
        for row in self._rows_by_project.get(project_id, []):
            self.item(row, self.COL_NAME).setIcon(icon)

    # ---------- 동작 ----------
    def _check_cell_at(self, event, button=Qt.LeftButton) -> int | None:
        """해당 버튼으로 체크박스 칸을 눌렀으면 그 행 번호."""
        if event.button() != button:
            return None
        index = self.indexAt(event.position().toPoint())
        return index.row() if index.isValid() and index.column() == self.COL_CHECK else None

    def is_link(self, index: QModelIndex) -> bool:
        """Modrinth에 등록된 모드의 이름만 링크."""
        return super().is_link(index) and bool(self.mod_at(index.row()).project)

    def mousePressEvent(self, event):
        # 이름(링크) 클릭은 페이지만 열고 행 선택은 그대로 둡니다. (Ctrl / Shift 클릭은 여러 개 선택)
        self._pressed_link = QPersistentModelIndex()
        if (event.button() == Qt.LeftButton and event.modifiers() == Qt.NoModifier
                and (link := self.link_at(event)).isValid()):
            self._pressed_link = QPersistentModelIndex(link)
            event.accept()
            return
        # 체크박스 칸은 선택할 수 없는 칸이라 기본 동작에 맡기면 선택이 풀립니다.
        # 우클릭은 다른 칸과 똑같이: 이미 선택된 행이면 그대로, 아니면 그 행을 선택 → 메뉴 표시
        if (row := self._check_cell_at(event, Qt.RightButton)) is not None:
            if not self.selectionModel().isSelected(self.model().index(row, self.COL_NAME)):
                self.selectRow(row)
            event.accept()
            return
        # 체크박스 칸은 칸 어디를 눌러도 체크가 바뀌고, 행 선택(삭제 대상)은 그대로 둡니다.
        if (row := self._check_cell_at(event)) is not None:
            if self._is_checkable(row):
                item = self.item(row, self.COL_CHECK)
                item.setCheckState(Qt.Unchecked if item.checkState() == Qt.Checked else Qt.Checked)
            event.accept()
            return
        # 하나만 선택된 행을 그냥 다시 클릭하면 선택 해제 (Ctrl / Shift 클릭은 기본 동작)
        if (event.button() == Qt.LeftButton and event.modifiers() == Qt.NoModifier
                and (index := self.indexAt(event.position().toPoint())).isValid()
                and self._selected_rows() == [index.row()]):
            self.clearSelection()
            event.accept()
            return
        super().mousePressEvent(event)

    def _selected_rows(self) -> list[int]:
        return sorted({i.row() for i in self.selectedIndexes()})

    def mouseMoveEvent(self, event):
        if self._pressed_link.isValid():  # 링크를 누른 채 끌어도 행이 선택되지 않도록
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._pressed_link.isValid():
            if (link := self._take_clicked_link(event)).isValid():
                open_project_page(self.mod_at(link.row()).project)
            event.accept()
            return
        if self._check_cell_at(event) is not None:  # 기본 동작이 체크를 한 번 더 바꾸지 않도록
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        # 더블클릭에는 따로 기능이 없음: 빠른 두 번 클릭 = 클릭 두 번 (체크 / 선택이 두 번 바뀜)
        if event.button() == Qt.LeftButton:
            if event.modifiers() == Qt.NoModifier and self.link_at(event).isValid():
                event.accept()  # 이름을 더블클릭해도 페이지는 한 번만 열기
                return
            self.mousePressEvent(event)
            return
        super().mouseDoubleClickEvent(event)

    def _show_menu(self, pos) -> None:
        if not self.selectedIndexes():
            return
        mods = self.selected_mods()
        menu = QMenu(self)
        if self._index and (missing := self._index.missing_dependencies(mods)):
            menu.addAction(f"의존 모드 설치… ({len(missing)})", self.install_deps_requested.emit)
        menu.addAction(f"모드 삭제… ({len(mods)})" if len(mods) > 1 else "모드 삭제…", self.delete_requested.emit)
        menu.exec(self.viewport().mapToGlobal(pos))
