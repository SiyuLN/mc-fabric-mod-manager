"""모드 삭제 확인 창: 깨지는 모드 경고 + 아무도 안 쓰게 되는 의존 모드 함께 삭제 선택."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout,
)

from .dependencies import DependencyIndex
from .mods import LocalMod
from .ui_common import bullet_list

LIST_LIMIT = 12
BROKEN_LIMIT = 8


class DeleteDialog(QDialog):
    def __init__(self, parent, mods: list[LocalMod], index: DependencyIndex, backup: bool):
        super().__init__(parent)
        self.setWindowTitle("모드 삭제")
        self.setMinimumWidth(520)
        self.mods = mods
        self.candidates = index.removal_candidates(mods)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        lay.addWidget(QLabel(f"{len(mods)}개 모드를 삭제합니다.", objectName="dialogTitle"))
        # 같은 모드가 여러 개면 어떤 파일을 지우는지 알 수 있게 파일 이름도 표시
        names = [f"{m.title}  ({m.path.name})" if m.copies else m.title for m in mods]
        lay.addWidget(QLabel(bullet_list(names, LIST_LIMIT)))

        # 남는 모드 중 이 모드를 필수로 쓰는 것
        if broken := index.broken_by_removal(mods):
            box = QFrame(objectName="warnBox")
            box_lay = QVBoxLayout(box)
            box_lay.setContentsMargins(12, 10, 12, 10)
            lines = ["⚠ 삭제할 모드를 필수로 사용하는 모드가 있습니다.",
                     "삭제하면 게임이 실행되지 않을 수 있습니다."]
            lines.append(bullet_list([f"{user.title}  →  {gone.title}" for user, gone in broken], BROKEN_LIMIT))
            box_lay.addWidget(QLabel("\n".join(lines), objectName="warn"))
            lay.addWidget(box)

        # 아무도 안 쓰게 되는 의존 모드
        self.candidate_list: QListWidget | None = None
        if self.candidates:
            lay.addSpacing(4)
            lay.addWidget(QLabel("함께 삭제할 수 있는 의존 모드", objectName="field"))
            lay.addWidget(QLabel("위 모드를 삭제하면 사용하는 모드가 없어지는 의존 모드입니다.\n"
                                 "직접 설치해서 쓰는 모드일 수도 있으니, 필요 없는 것만 체크하세요.",
                                 objectName="muted"))
            self.candidate_list = QListWidget(focusPolicy=Qt.NoFocus,
                                              selectionMode=QListWidget.NoSelection)
            for m in self.candidates:
                item = QListWidgetItem(m.title)
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Unchecked)
                item.setToolTip(m.path.name)
                self.candidate_list.addItem(item)
            # 실제 줄 높이로 계산해 항목 수에 딱 맞게 (많으면 6줄 높이 + 스크롤)
            # 위아래 여백은 같은 크기로 (viewport 여백), 높이는 줄 수 + 여백 + 테두리에 딱 맞게
            margin, rows = 3, min(len(self.candidates), 6)
            self.candidate_list.setViewportMargins(0, margin, 0, margin)
            self.candidate_list.setFixedHeight(self.candidate_list.sizeHintForRow(0) * rows
                                               + 2 * (self.candidate_list.frameWidth() + margin))
            lay.addWidget(self.candidate_list)

        lay.addSpacing(4)
        lay.addWidget(QLabel("‘기존 파일 백업’이 켜져 있어 파일을 지우지 않고 모드 폴더 안 backup 폴더로 옮깁니다."
                             if backup else "‘기존 파일 백업’이 꺼져 있어 파일을 완전히 삭제합니다.",
                             objectName="muted"))

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("취소")
        cancel.clicked.connect(self.reject)
        delete = QPushButton("삭제", objectName="danger")
        delete.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(delete)
        lay.addLayout(buttons)

    def removal(self) -> list[LocalMod]:
        """선택한 모드 + 체크한 의존 모드."""
        extra = []
        if self.candidate_list:
            extra = [m for i, m in enumerate(self.candidates)
                     if self.candidate_list.item(i).checkState() == Qt.Checked]
        return [*self.mods, *extra]
