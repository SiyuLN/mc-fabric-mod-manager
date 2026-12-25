"""목록의 모드 이름 칸 도우미: 이름이 잘렸을 때만 툴팁으로 표시, 이름을 링크처럼 클릭."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QModelIndex, QPersistentModelIndex, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import (
    QApplication, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QToolTip, QTreeWidget, QTreeWidgetItem,
)


class NameTipMixin:
    """이름이 칸보다 길어 잘렸을 때만 툴팁으로 전체 이름을 보여 줍니다.
    이름 칸 항목에 setToolTip()으로 넣은 글(작성자 등)은 잘리지 않아도 항상 보여 줍니다."""
    NAME_COLUMN = 0

    def _name_rect(self, index: QModelIndex) -> tuple[QRect, int]:
        """(이름을 그릴 수 있는 영역, 이름 전체를 그리는 데 필요한 너비)"""
        opt = QStyleOptionViewItem()
        self.initViewItemOption(opt)
        opt.rect = self.visualRect(index)
        self.itemDelegateForIndex(index).initStyleOption(opt, index)
        rect = self.style().subElementRect(QStyle.SE_ItemViewItemText, opt, self)
        margin = self.style().pixelMetric(QStyle.PM_FocusFrameHMargin, opt, self) + 1
        return rect, opt.fontMetrics.horizontalAdvance(opt.text) + 2 * margin

    def name_tooltip(self, index: QModelIndex) -> str:
        rect, needed = self._name_rect(index)
        name = index.data(Qt.DisplayRole) if needed > rect.width() else ""
        return "\n".join(t for t in (name, index.data(Qt.ToolTipRole)) if t)

    def viewportEvent(self, event):
        if event.type() == QEvent.ToolTip:
            index = self.indexAt(event.pos())
            if index.isValid() and index.column() == self.NAME_COLUMN:
                # 글이 비어 있으면 떠 있던 툴팁을 닫음
                QToolTip.showText(event.globalPos(), self.name_tooltip(index), self.viewport(), self.visualRect(index))
                return True
        return super().viewportEvent(event)


class LinkMixin(NameTipMixin):
    """이름 글자 위에서만 손 모양 커서 + 밑줄. 체크박스·아이콘·빈 곳은 링크가 아닙니다.
    밑줄은 델리게이트가 is_hovered()를 보고 그리고, 클릭 처리는 각 위젯이 link_at()으로 합니다."""

    def _init_links(self) -> None:
        self._hover = QPersistentModelIndex()
        self._pressed_link = QPersistentModelIndex()
        self.setMouseTracking(True)
        # 마우스가 멈춰 있어도 목록이 바뀌면(검사 완료, 아이콘 도착, 스크롤 …) 커서를 다시 맞춤
        self._hover_timer = QTimer(self, singleShot=True, interval=0)
        self._hover_timer.timeout.connect(self._sync_hover)
        for signal in (self.model().dataChanged, self.model().rowsInserted, self.model().rowsRemoved,
                       self.verticalScrollBar().valueChanged):
            signal.connect(self._schedule_sync)

    def is_link(self, index: QModelIndex) -> bool:
        return index.column() == self.NAME_COLUMN

    def is_hovered(self, index: QModelIndex) -> bool:
        return self._hover.isValid() and self._hover == index

    def link_rect(self, index: QModelIndex) -> QRect:
        """이름 글자가 실제로 그려지는 영역."""
        rect, needed = self._name_rect(index)
        rect.setWidth(min(rect.width(), needed))
        return rect

    def link_at(self, event) -> QModelIndex:
        """마우스 위치의 링크 (없으면 빈 인덱스)."""
        return self._link_at_pos(event.position().toPoint())

    def _link_at_pos(self, pos: QPoint) -> QModelIndex:
        index = self.indexAt(pos)
        if index.isValid() and self.is_link(index) and self.link_rect(index).contains(pos):
            return index
        return QModelIndex()

    def _take_clicked_link(self, event) -> QModelIndex:
        """버튼을 뗄 때: 누른 링크 위에서 그대로 뗐으면 그 링크."""
        pressed, self._pressed_link = self._pressed_link, QPersistentModelIndex()
        link = self.link_at(event)
        return link if event.button() == Qt.LeftButton and link.isValid() and pressed == link else QModelIndex()

    def _set_hover(self, index: QModelIndex) -> None:
        if self._hover == index:
            return
        self._hover = QPersistentModelIndex(index)
        if index.isValid():
            self.viewport().setCursor(Qt.PointingHandCursor)
        else:
            self.viewport().unsetCursor()
        # 비활성화된 동안(검사 중) 마우스가 들어오면 Qt가 부모 위젯을 '마우스 아래 위젯'으로 기억해,
        # 다시 활성화된 뒤 위에서 바꾼 커서가 화면에 반영되지 않습니다. 그래서 창의 커서도 직접 맞춥니다.
        if (index.isValid() or self._mouse_over()) and (window := self.window().windowHandle()):
            window.setCursor(self.viewport().cursor())
        self.viewport().update()

    def _mouse_over(self) -> bool:
        return self.isEnabled() and QApplication.widgetAt(QCursor.pos()) is self.viewport()

    def _schedule_sync(self, *_) -> None:
        self._hover_timer.start()

    def _sync_hover(self) -> None:
        over = self._mouse_over()
        self._set_hover(self._link_at_pos(self.viewport().mapFromGlobal(QCursor.pos())) if over else QModelIndex())

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.EnabledChange:
            self._schedule_sync()

    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)
        self._set_hover(self.link_at(event))

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self._set_hover(QModelIndex())


class _LinkDelegate(QStyledItemDelegate):
    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        tree = self.parent()
        if tree.is_hovered(index):
            option.font.setUnderline(True)
        if tree.child_icon_size and index.parent().isValid() and not option.icon.isNull():
            option.decorationSize = QSize(tree.child_icon_size, tree.child_icon_size)


class LinkTree(LinkMixin, QTreeWidget):
    """첫 번째 열의 이름이 링크인 트리."""
    link_clicked = Signal(QTreeWidgetItem)
    child_icon_size = 0  # 하위 항목 아이콘 크기 (0 = 최상위와 같음). 화면 배율과 상관없이 이 크기로 그림

    def __init__(self, parent=None):
        super().__init__(parent)
        self._init_links()
        self.setItemDelegateForColumn(self.NAME_COLUMN, _LinkDelegate(self))

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        self._pressed_link = QPersistentModelIndex(
            self.link_at(event) if event.button() == Qt.LeftButton else QModelIndex())

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if (link := self._take_clicked_link(event)).isValid():
            self.link_clicked.emit(self.itemFromIndex(link))

    def mouseDoubleClickEvent(self, event):
        if self.link_at(event).isValid():
            return  # 이름을 더블클릭해도 페이지는 한 번만 열고, 펼침 상태도 그대로
        super().mouseDoubleClickEvent(event)
