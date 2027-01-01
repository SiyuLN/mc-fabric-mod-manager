"""업데이트 확인 창: 모드 / 현재 버전 / 새 버전 표 + 취소·업데이트 버튼."""
from __future__ import annotations

from typing import Collection

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QDialog, QHeaderView, QLabel, QTreeWidget, QTreeWidgetItem

from .links import NameTipMixin
from .modrinth_api import primary_file
from .mods import LocalMod, Status
from .ui_common import ICON_SIZE, WarnBox, dialog_buttons, dialog_layout, issues_text
from .version_conflicts import VersionIssue

MAX_ROWS = 10  # 이보다 많으면 스크롤


class _UpdateTable(NameTipMixin, QTreeWidget):
    """이름이 잘렸을 때만 이름 툴팁이 나오는 표."""


def is_change_only(mods: list[LocalMod]) -> bool:
    """모두 낮은 게임 버전용으로 바꾸는 것인지. (문구를 '업데이트' 대신 '버전 변경'으로)"""
    return all(m.status is Status.CHANGE for m in mods)


class UpdateDialog(QDialog):
    def __init__(self, parent, mods: list[LocalMod], icons: dict[str, QIcon], backup: bool,
                 issues: Collection[VersionIssue] = ()):
        super().__init__(parent)
        change_only = is_change_only(mods)
        self.setWindowTitle("버전 변경" if change_only else "업데이트")
        self.setMinimumWidth(620)

        lay = dialog_layout(self)
        lower = sum(m.status is Status.CHANGE for m in mods)
        action = "모드의 버전을 변경합니다." if change_only else "모드를 업데이트합니다."
        lay.addWidget(QLabel(f"{len(mods)}개 {action}", objectName="dialogTitle"))

        table = _UpdateTable(rootIsDecorated=False, focusPolicy=Qt.NoFocus,
                             selectionMode=QTreeWidget.NoSelection, uniformRowHeights=True)
        table.setIconSize(QSize(ICON_SIZE, ICON_SIZE))
        table.setHeaderLabels(["모드", "현재 버전", "새 버전"])
        for m in mods:
            item = QTreeWidgetItem([m.title, m.current_version or "—", m.latest_version or "—"])
            item.setSizeHint(0, QSize(0, ICON_SIZE + 12))  # 아이콘이 없는 모드도 같은 높이
            if icon := icons.get(m.project_id):
                item.setIcon(0, icon)
            item.setToolTip(1, m.path.name)
            if file := primary_file(m.latest):
                item.setToolTip(2, file["filename"])
            table.addTopLevelItem(item)
        header = table.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        for col in (1, 2):
            header.setSectionResizeMode(col, QHeaderView.Interactive)
            table.setColumnWidth(col, 150)
        # 항목 수에 맞는 높이 (많으면 MAX_ROWS줄 + 스크롤)
        rows = min(len(mods), MAX_ROWS)
        table.setFixedHeight(header.sizeHint().height() + table.sizeHintForRow(0) * rows
                             + 2 * table.frameWidth() + 2)
        lay.addWidget(table)

        warnings = []
        if lower:
            warnings.append(f"⚠ {lower}개 모드는 지금보다 낮은 게임 버전용으로 바뀝니다.\n"
                            "‘게임 버전’을 맞게 선택했는지 확인하세요.")
        if issues:
            warnings.append(issues_text(issues, "바꾸면"))
        for text in warnings:
            lay.addWidget(WarnBox(text))

        lay.addSpacing(2)
        lay.addWidget(QLabel("게임이 실행 중이면 먼저 종료하세요.\n"
                             + ("‘기존 파일 백업’이 켜져 있어 이전 파일은 모드 폴더 안 backup 폴더로 옮깁니다."
                                if backup else "‘기존 파일 백업’이 꺼져 있어 이전 파일을 삭제합니다."),
                             objectName="muted"))

        row, _ = dialog_buttons(self, "변경" if change_only else "업데이트")
        lay.addLayout(row)
