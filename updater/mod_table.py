"""모드 목록 표 위젯."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidget, QTableWidgetItem

from .modrinth_api import project_page_url
from .mods import LocalMod, Status, primary_file

STATUS_LABEL = {
    Status.OUTDATED: "↑  업데이트 가능",
    Status.UP_TO_DATE: "✓  최신",
    Status.INCOMPATIBLE: "호환 버전 없음",
    Status.UNKNOWN: "Modrinth 미등록",
}
STATUS_ORDER = {Status.OUTDATED: 0, Status.INCOMPATIBLE: 1, Status.UP_TO_DATE: 2, Status.UNKNOWN: 3}
ICON_SIZE = 28


def rounded_icon(data: bytes, size: int = ICON_SIZE, radius: int = 7) -> QIcon | None:
    src = QPixmap()
    if not src.loadFromData(data):
        return None
    src = src.scaled(size, size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    out = QPixmap(size, size)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(0, 0, size, size, radius, radius)
    p.setClipPath(path)
    p.drawPixmap(0, 0, src)
    p.end()
    return QIcon(out)


class ModTable(QTableWidget):
    COL_CHECK, COL_NAME, COL_CURRENT, COL_LATEST, COL_STATUS = range(5)
    HEADERS = ["", "모드", "현재 버전", "최신 버전", "상태"]

    selection_changed = Signal()  # 체크 상태가 바뀜

    def __init__(self, parent=None):
        super().__init__(0, len(self.HEADERS), parent)
        self._mods: list[LocalMod] = []
        self._icons: dict[str, QIcon] = {}             # project_id -> 아이콘 (스캔 간 유지)
        self._rows_by_project: dict[str, list[int]] = {}
        self._colors: dict | None = None
        self._outdated_only = False
        self._setup()
        self.itemChanged.connect(lambda _item: self.selection_changed.emit())
        self.cellDoubleClicked.connect(self._open_project_page)

    def _setup(self):
        self.setHorizontalHeaderLabels(self.HEADERS)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(42)
        self.setShowGrid(False)
        self.setAlternatingRowColors(True)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setIconSize(QSize(ICON_SIZE, ICON_SIZE))
        self.setWordWrap(False)
        self.setFocusPolicy(Qt.NoFocus)
        h = self.horizontalHeader()
        h.setHighlightSections(False)
        h.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        h.setSectionResizeMode(self.COL_CHECK, QHeaderView.Fixed)
        self.setColumnWidth(self.COL_CHECK, 40)
        h.setSectionResizeMode(self.COL_NAME, QHeaderView.Stretch)
        for col, width in ((self.COL_CURRENT, 190), (self.COL_LATEST, 190), (self.COL_STATUS, 140)):
            h.setSectionResizeMode(col, QHeaderView.Interactive)
            self.setColumnWidth(col, width)

    # ---------- 데이터 ----------
    def set_mods(self, mods: list[LocalMod]) -> None:
        self._mods = mods
        self._rows_by_project.clear()
        ordered = sorted(mods, key=lambda m: (STATUS_ORDER[m.status], m.title.lower()))
        self.blockSignals(True)
        self.setRowCount(0)
        self.setRowCount(len(ordered))
        for row, mod in enumerate(ordered):
            self._fill_row(row, mod)
        self._recolor()
        self.blockSignals(False)
        self._apply_filter()
        self.selection_changed.emit()

    def _fill_row(self, row: int, mod: LocalMod) -> None:
        outdated = mod.status is Status.OUTDATED

        check = QTableWidgetItem()
        check.setData(Qt.UserRole, mod)
        # 업데이트할 게 없으면 비활성화된 체크박스로 표시
        check.setFlags(Qt.ItemIsUserCheckable | (Qt.ItemIsEnabled if outdated else Qt.NoItemFlags))
        check.setCheckState(Qt.Checked if outdated else Qt.Unchecked)
        self.setItem(row, self.COL_CHECK, check)

        name = QTableWidgetItem(mod.title)
        if mod.project:
            name.setToolTip("더블클릭하면 Modrinth 페이지를 엽니다.")
        if pid := mod.project_id:
            self._rows_by_project.setdefault(pid, []).append(row)
            if pid in self._icons:
                name.setIcon(self._icons[pid])
        self.setItem(row, self.COL_NAME, name)

        current = QTableWidgetItem(mod.current_version or "—")
        current.setToolTip(mod.path.name)
        self.setItem(row, self.COL_CURRENT, current)

        latest = QTableWidgetItem(mod.latest_version or "—")
        if file := primary_file(mod.latest):
            latest.setToolTip(file["filename"])
        if outdated:
            font = latest.font()
            font.setBold(True)
            latest.setFont(font)
        self.setItem(row, self.COL_LATEST, latest)

        self.setItem(row, self.COL_STATUS, QTableWidgetItem(STATUS_LABEL[mod.status]))

    def mod_at(self, row: int) -> LocalMod:
        return self.item(row, self.COL_CHECK).data(Qt.UserRole)

    # ---------- 체크 ----------
    def _is_checkable(self, row: int) -> bool:
        flags = self.item(row, self.COL_CHECK).flags()
        return bool(flags & Qt.ItemIsEnabled) and bool(flags & Qt.ItemIsUserCheckable)

    def checked_mods(self) -> list[LocalMod]:
        return [self.mod_at(r) for r in range(self.rowCount())
                if self._is_checkable(r) and self.item(r, self.COL_CHECK).checkState() == Qt.Checked]

    def set_all_checked(self, checked: bool) -> None:
        """보이는 행 중 체크 가능한 것만."""
        self.blockSignals(True)
        for r in range(self.rowCount()):
            if self._is_checkable(r) and not self.isRowHidden(r):
                self.item(r, self.COL_CHECK).setCheckState(Qt.Checked if checked else Qt.Unchecked)
        self.blockSignals(False)
        self.selection_changed.emit()

    # ---------- 표시 ----------
    def set_outdated_only(self, enabled: bool) -> None:
        self._outdated_only = enabled
        self._apply_filter()

    def _apply_filter(self) -> None:
        for r in range(self.rowCount()):
            self.setRowHidden(r, self._outdated_only and self.mod_at(r).status is not Status.OUTDATED)

    def set_theme_colors(self, colors: dict) -> None:
        self._colors = colors
        self.blockSignals(True)
        self._recolor()
        self.blockSignals(False)

    def _recolor(self) -> None:
        """항목에 직접 지정하는 색(상태, 업데이트될 최신 버전)을 현재 테마에 맞춤."""
        if not self._colors:
            return
        for r in range(self.rowCount()):
            status = self.mod_at(r).status
            if status is Status.OUTDATED:
                self.item(r, self.COL_LATEST).setForeground(QColor(self._colors["strong"]))
            self.item(r, self.COL_STATUS).setForeground(QColor(self._colors["status"][status]))

    def has_icon(self, project_id: str) -> bool:
        return project_id in self._icons

    def set_icon(self, project_id: str, data: bytes) -> None:
        if not (icon := rounded_icon(data)):
            return
        self._icons[project_id] = icon
        for row in self._rows_by_project.get(project_id, []):
            self.item(row, self.COL_NAME).setIcon(icon)

    def _open_project_page(self, row: int, col: int) -> None:
        if col == self.COL_CHECK:  # 체크박스 빠른 연속 클릭이 더블클릭으로 인식되는 것 방지
            return
        if project := self.mod_at(row).project:
            QDesktopServices.openUrl(QUrl(project_page_url(project)))
