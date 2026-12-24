"""업데이트 확인 창: 모드 / 현재 버전 / 새 버전 표 + 취소·업데이트 버튼."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QHeaderView, QLabel, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from .mods import LocalMod

MAX_ROWS = 10  # 이보다 많으면 스크롤


class UpdateDialog(QDialog):
    def __init__(self, parent, mods: list[LocalMod], backup: bool):
        super().__init__(parent)
        self.setWindowTitle("업데이트")
        self.setMinimumWidth(620)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        lay.addWidget(QLabel(f"{len(mods)}개 모드를 업데이트합니다.", objectName="dialogTitle"))

        table = QTreeWidget(rootIsDecorated=False, focusPolicy=Qt.NoFocus,
                            selectionMode=QTreeWidget.NoSelection, uniformRowHeights=True)
        table.setHeaderLabels(["모드", "현재 버전", "새 버전"])
        for m in mods:
            item = QTreeWidgetItem([m.title, m.current_version or "—", m.latest_version or "—"])
            item.setToolTip(0, m.title)
            item.setToolTip(1, m.path.name)
            item.setToolTip(2, m.latest_version or "")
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

        lay.addSpacing(2)
        lay.addWidget(QLabel("게임이 실행 중이면 먼저 종료하세요.\n"
                             + ("‘기존 파일 백업’이 켜져 있어 이전 파일은 mods 폴더 안 backup 폴더로 옮깁니다."
                                if backup else "‘기존 파일 백업’이 꺼져 있어 이전 파일을 삭제합니다."),
                             objectName="muted"))

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("취소")
        cancel.clicked.connect(self.reject)
        ok = QPushButton("업데이트", objectName="primary", default=True)
        ok.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(ok)
        lay.addLayout(buttons)
