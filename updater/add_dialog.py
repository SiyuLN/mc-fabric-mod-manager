"""모드 추가 창: Modrinth 검색 → 체크하면 의존 모드 트리 표시 → 함께 설치.

preset을 주면 검색 대신 미설치 의존 모드 목록으로 시작합니다(의존 모드 설치).
"""
from __future__ import annotations

import textwrap
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton, QTreeWidgetItem,
)

from .config import LOADER
from .dependencies import DependencyIndex, MissingDependency
from .environment import Environment, project_environment, version_environment
from .links import LinkTree
from .modrinth_api import primary_file
from .mods import LocalMod
from .resolver import PlanNode, Resolver
from .ui_common import (
    ICON_SIZE, BatchProgressBar, IssueBox, ThreadRunner, bullet_list, dialog_layout, issues_text, open_project_page,
    prerelease_only_tip, result_text, rounded_icon, show_result,
)
from .version_conflicts import VersionIssue
from .workers import IconWorker, ResolveWorker, SearchWorker, install_worker

ROLE_PID = Qt.UserRole        # 검색 결과(최상위) 항목의 project_id
ROLE_NODE = Qt.UserRole + 1   # 의존 모드 항목의 PlanNode / 최상위 항목의 해석 결과
ROLE_SAVED = Qt.UserRole + 2  # 비활성 동안 빈 체크박스로 보여 줄 때 기억해 둔 원래 체크 상태
KIND_TEXT = {"required": "필수 의존 모드", "optional": "선택 의존 모드",
             "incompatible": "함께 쓸 수 없는 모드"}
PAGE_SIZE = 20
TIP_WIDTH = 80  # 설명 툴팁 한 줄의 글자 수
CHILD_ICON_SIZE = 20  # 하위 의존 모드 아이콘 (직접 고른 모드와 구분되게 조금 작게)
IDLE_TEXT = "—"  # 체크하지 않아 아직 설치할 버전을 확인하지 않은 항목 (메인 테이블의 "값 없음"과 같은 기호)


def format_count(n: int) -> str:
    if n >= 100_000_000:
        return f"{n / 100_000_000:.1f}억"
    if n >= 10_000:
        return f"{n // 10_000:,}만"
    return f"{n:,}"


class AddModDialog(ThreadRunner, QDialog):
    COL_NAME, COL_INFO, COL_ENV, COL_STATE = range(4)

    def __init__(self, parent, mods_folder: Path, game_version: str, include_prerelease: bool,
                 installed_project_ids: set[str], colors: dict,
                 preset: list[MissingDependency] | None = None, index: DependencyIndex | None = None):
        super().__init__(parent)
        self.preset = preset
        self.index = index or DependencyIndex([], {})  # 설치된 모드들 (충돌 확인용)
        self.setWindowTitle("의존 모드 설치" if preset is not None else "모드 추가")
        self.resize(920, 640)
        self.folder = mods_folder
        self.game_version = game_version
        self.include_prerelease = include_prerelease
        self.installed = installed_project_ids
        self.colors = colors
        self.installed_count = 0           # 창을 닫은 뒤 메인 창이 다시 검사할지 판단
        self._init_threads()
        self._resolved: dict[str, PlanNode] = {}   # project_id -> 설치 계획 (검색이 바뀌어도 유지)
        self._resolving: set[str] = set()
        self._wanted = {d.project_id: d.version_id for d in preset or []}  # 사용하는 모드가 지정한 버전
        self._icons: dict[str, QIcon] = {}         # project_id -> 최상위 항목용 아이콘
        self._child_icons: dict[str, QIcon] = {}   # project_id -> 하위 의존 모드용 작은 아이콘
        self._offset = 0
        self._search_worker: SearchWorker | None = None  # 가장 최근 검색
        self._busy = False
        self._updating = False  # 코드에서 체크를 바꿀 때 itemChanged 무시
        self._build_ui()
        if preset is not None:
            self._show_preset(preset)
            self._fit_preset_height(len(preset))
        else:
            self._search()

    # ================================================================ 화면
    def _build_ui(self):
        preset = self.preset is not None
        lay = dialog_layout(self, spacing=12)
        lay.addWidget(QLabel("설치되지 않은 의존 모드" if preset else "Modrinth에서 모드 검색", objectName="dialogTitle"))
        basis = f"Fabric · {self.game_version} 기준" + (" · Alpha / Beta 포함" if self.include_prerelease else "")
        lay.addWidget(QLabel(basis, objectName="muted"))
        lay.addLayout(self._build_search_row())
        if preset:  # 의존 모드 설치: 검색 없음
            self.query_edit.hide()
            self.search_btn.hide()
        self.tree = self._build_tree("사용하는 모드" if preset else "설명")
        lay.addWidget(self.tree, 1)
        lay.addLayout(self._build_hint_row(
            "빨간색은 필수 의존 모드(미리 체크됨), 주황색은 선택 의존 모드입니다." if preset else
            "필수 의존 모드는 자동으로 체크됩니다. 체크한 모드는 새로 검색해도 맨 위에 남습니다."))
        self.issue_box = IssueBox()
        lay.addWidget(self.issue_box)
        lay.addLayout(self._build_footer())

    def _build_search_row(self) -> QHBoxLayout:
        self.query_edit = QLineEdit(placeholderText="모드 이름으로 검색 (비워 두면 인기 모드)",
                                    clearButtonEnabled=True)
        self.query_edit.returnPressed.connect(self._search)
        self.search_btn = QPushButton("검색", objectName="primary")
        self.search_btn.clicked.connect(self._search)
        row = QHBoxLayout()
        row.addWidget(self.query_edit, 1)
        row.addWidget(self.search_btn)
        return row

    def _build_tree(self, info_header: str) -> LinkTree:
        t = LinkTree()
        t.setHeaderLabels(["모드", info_header, "환경", "상태 / 설치할 버전"])
        t.setIconSize(QSize(ICON_SIZE, ICON_SIZE))
        t.child_icon_size = CHILD_ICON_SIZE
        t.setUniformRowHeights(False)
        t.setAnimated(True)
        t.setFocusPolicy(Qt.NoFocus)
        h = t.header()
        h.setStretchLastSection(False)
        h.setSectionResizeMode(self.COL_NAME, QHeaderView.Interactive)
        h.setSectionResizeMode(self.COL_INFO, QHeaderView.Stretch)
        h.setSectionResizeMode(self.COL_ENV, QHeaderView.Interactive)
        h.setSectionResizeMode(self.COL_STATE, QHeaderView.Interactive)
        t.setColumnWidth(self.COL_NAME, 300)
        t.setColumnWidth(self.COL_ENV, 95)
        t.setColumnWidth(self.COL_STATE, 180)
        t.itemChanged.connect(self._on_item_changed)
        t.link_clicked.connect(self._open_page)
        return t

    def _build_hint_row(self, hint: str) -> QHBoxLayout:
        self.hint_label = QLabel(hint, objectName="muted")
        self.more_btn = QPushButton("더 보기", objectName="small")
        self.more_btn.clicked.connect(lambda: self._search(more=True))
        self.more_btn.hide()
        row = QHBoxLayout()
        row.addWidget(self.hint_label, 1)
        row.addWidget(self.more_btn)
        return row

    def _build_footer(self) -> QHBoxLayout:
        self.status_label = QLabel("", objectName="muted")
        self.progress = BatchProgressBar(200)
        self.install_btn = QPushButton("설치", objectName="primary", enabled=False)
        self.install_btn.clicked.connect(self._install)
        self.close_btn = QPushButton("닫기")
        self.close_btn.clicked.connect(self.reject)
        row = QHBoxLayout()
        row.addWidget(self.status_label, 1)
        row.addWidget(self.progress)
        row.addWidget(self.install_btn)
        row.addWidget(self.close_btn)
        return row

    @contextmanager
    def _quiet(self):
        """코드에서 체크를 바꾸는 동안 itemChanged 처리를 건너뜀."""
        self._updating = True
        try:
            yield
        finally:
            self._updating = False

    def _top_items(self) -> Iterator[QTreeWidgetItem]:
        for i in range(self.tree.topLevelItemCount()):
            yield self.tree.topLevelItem(i)

    def _set_state(self, item: QTreeWidgetItem, text: str, color_key: str | None = None, tooltip: str = ""):
        item.setText(self.COL_STATE, text)
        item.setToolTip(self.COL_STATE, tooltip)
        if color_key:
            item.setForeground(self.COL_STATE, QColor(self.colors[color_key]))

    def _set_env(self, item: QTreeWidgetItem, env: Environment):
        item.setText(self.COL_ENV, env.label)
        item.setToolTip(self.COL_ENV, env.tip)
        item.setForeground(self.COL_ENV, QColor(self.colors["muted"]))

    def _open_page(self, item: QTreeWidgetItem):
        """이름 클릭 → Modrinth 페이지. (주소에 slug 대신 project_id를 써도 열림)"""
        node: PlanNode | None = item.data(self.COL_NAME, ROLE_NODE)
        pid = item.data(self.COL_NAME, ROLE_PID) or (node.project_id if node else None)
        if pid:
            open_project_page({"slug": pid})

    # ================================================================ 검색
    def _search(self, more: bool = False):
        if self._busy:
            return
        offset = self._offset + PAGE_SIZE if more else 0
        if not more:
            self._clear_results()
        self.search_btn.setEnabled(False)
        self.more_btn.setEnabled(False)
        self.status_label.setText("검색 중…")
        self._search_worker = SearchWorker(self.query_edit.text().strip(), LOADER, self.game_version,
                                           offset, PAGE_SIZE)
        self._start(self._search_worker,
                    done=self._on_search_done, failed=self._on_search_failed)

    def _clear_results(self):
        """이전 검색 결과를 지우되, 체크한 모드는 맨 위에 접어서 남김 (여러 번 검색해 한꺼번에 설치할 수 있게)."""
        with self._quiet():
            for i in reversed(range(self.tree.topLevelItemCount())):
                item = self.tree.topLevelItem(i)
                if item.checkState(self.COL_NAME) == Qt.Checked:
                    item.setExpanded(False)
                else:
                    self.tree.takeTopLevelItem(i)
        self.tree.scrollToTop()

    def _is_stale_search(self) -> bool:
        """검색 중에 새로 검색하면(Enter) 먼저 보낸 검색의 결과는 버림."""
        return self.sender() is not self._search_worker

    def _on_search_failed(self, msg: str):
        if self._is_stale_search():
            return
        self.search_btn.setEnabled(True)
        self.more_btn.setEnabled(True)
        if not self._search_worker.offset:  # 새 검색이 실패하면 이어서 볼 결과가 없음
            self.more_btn.hide()
        self.status_label.setText(f"검색 실패: {msg.splitlines()[0] if msg else ''}")

    def _on_search_done(self, hits: list, total: int, offset: int):
        if self._is_stale_search():
            return
        self.search_btn.setEnabled(True)
        self.more_btn.setEnabled(True)
        self._offset = offset  # 성공했을 때만 넘어가야 실패 후 '더 보기'가 페이지를 건너뛰지 않음
        with self._quiet():
            for hit in hits:
                if not self._top_item(hit["project_id"]):  # 체크해서 남아 있는 모드는 다시 넣지 않음
                    self.tree.addTopLevelItem(self._hit_item(hit))
        shown = offset + len(hits)
        self.more_btn.setVisible(shown < total)
        self.status_label.setText(f"검색 결과 {total:,}개 중 {shown}개" if total else "검색 결과가 없습니다.")
        self._update_install_button()

        self._load_icons({h["project_id"]: h.get("icon_url") for h in hits})

    def _hit_item(self, hit: dict) -> QTreeWidgetItem:
        pid = hit["project_id"]
        item = QTreeWidgetItem()
        item.setData(self.COL_NAME, ROLE_PID, pid)
        item.setText(self.COL_NAME, hit["title"])
        # 이름이 잘렸으면 LinkTree가 이 앞에 전체 이름을 붙여 보여 줌
        item.setToolTip(self.COL_NAME, f"작성자: {hit.get('author', '—')}\n"
                                       f"다운로드 수: {format_count(hit.get('downloads', 0))}")
        description = " ".join(hit.get("description", "").split())  # 줄바꿈이 있어도 한 줄로
        item.setText(self.COL_INFO, description)
        item.setToolTip(self.COL_INFO, textwrap.fill(description, TIP_WIDTH))  # 툴팁은 저절로 줄이 바뀌지 않음
        self._set_env(item, project_environment(hit))
        if pid in self._icons:
            item.setIcon(self.COL_NAME, self._icons[pid])
        if pid in self.installed:
            # 회색 빈 체크박스 (= 설치 대상 아님): 체크박스 자리를 유지해 다른 줄과 정렬을 맞춤
            item.setFlags(Qt.ItemIsUserCheckable)
            item.setCheckState(self.COL_NAME, Qt.Unchecked)
            self._set_state(item, "설치됨", "muted")
        else:
            item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
            item.setCheckState(self.COL_NAME, Qt.Unchecked)
            self._set_idle(item)
        return item

    # ================================================================ 의존 모드 설치 (preset)
    def _fit_preset_height(self, n: int, spare: int = 3, min_h: int = 380, max_h: int = 640):
        """항목 수에 맞춰 창 높이를 줄입니다. 펼쳐질 하위 의존 모드를 위해 몇 줄 여유를 둡니다."""
        self.layout().activate()
        t = self.tree
        row_h = max(t.sizeHintForRow(0), ICON_SIZE + 12)
        need = t.header().sizeHint().height() + 2 * t.frameWidth() + row_h * (n + spare)
        self.resize(self.width(), max(min_h, min(max_h, self.height() - t.height() + need)))

    def _show_preset(self, deps: list[MissingDependency]):
        with self._quiet():
            for dep in deps:
                self.tree.addTopLevelItem(self._preset_item(dep))
        self.status_label.setText(
            f"설치되지 않은 의존 모드 {len(deps)}개" if deps else "설치되지 않은 의존 모드가 없습니다.")
        for item in self._top_items():  # 체크된(필수) 것은 바로 설치할 버전 확인 시작
            if item.checkState(self.COL_NAME) == Qt.Checked:
                self._on_top_checked(item)
        self._update_install_button()
        self._load_icons({d.project_id: d.project.get("icon_url") for d in deps if d.project})

    def _preset_item(self, dep: MissingDependency) -> QTreeWidgetItem:
        item = QTreeWidgetItem()
        item.setData(self.COL_NAME, ROLE_PID, dep.project_id)
        item.setText(self.COL_NAME, dep.title)
        # 필수 / 선택은 글자색으로 구분 (필수 빨강, 선택 주황), 사용처가 여러 개면 '외 n개'
        users = dep.users[0] + (f" 외 {len(dep.users) - 1}개" if len(dep.users) > 1 else "")
        item.setText(self.COL_INFO, users)
        item.setToolTip(self.COL_INFO, self._users_tooltip(dep))
        item.setForeground(self.COL_INFO, QColor(self.colors["warn" if dep.kind == "required" else "notice"]))
        self._set_env(item, project_environment(dep.project))
        item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
        item.setCheckState(self.COL_NAME, Qt.Checked if dep.kind == "required" else Qt.Unchecked)
        self._set_idle(item)
        return item

    @staticmethod
    def _users_tooltip(dep: MissingDependency) -> str:
        """필수로 쓰는 모드와 선택으로 쓰는 모드를 나누어 표시."""
        parts = []
        for label, names in (("필수로", dep.required_by), ("선택으로", dep.optional_by)):
            if names:
                parts.append(f"이 모드를 {label} 사용하는 모드\n" + bullet_list(names))
        return "\n\n".join(parts)

    def _set_idle(self, item: QTreeWidgetItem):
        """체크 해제된(아직 설치할 버전을 확인하지 않은) 최상위 항목의 상태 칸."""
        self._set_state(item, IDLE_TEXT, "muted")

    def _set_version(self, item: QTreeWidgetItem, node: PlanNode):
        """설치할 버전과 그 버전의 환경 표시 + 마우스를 올리면 받을 파일 이름."""
        self._set_env(item, version_environment(node.version, node.info))
        file = primary_file(node.version)
        tip = file["filename"] if file else ""
        if node.pinned:
            tip += "\n\n최신 버전은 아니지만, 이 모드를 사용하는 모드의 제작자가 지정한 버전입니다."
        self._set_state(item, node.version["version_number"], "text", tip)

    def _set_unavailable(self, item: QTreeWidgetItem, node: PlanNode):
        if node.prerelease_only:
            self._set_state(item, "정식 버전 없음", "warn", prerelease_only_tip(self.game_version))
        else:
            self._set_state(item, f"{self.game_version}용 버전 없음", "warn")

    # ================================================================ 아이콘
    def _load_icons(self, urls: dict[str, str | None]):
        """아직 받지 않은 아이콘만 받기."""
        urls = {pid: url for pid, url in urls.items() if url and pid not in self._icons}
        if urls:
            self._start(IconWorker(urls), icon_ready=self._on_icon)

    def _child_items(self, parent: QTreeWidgetItem) -> Iterator[QTreeWidgetItem]:
        """모든 단계의 하위 의존 모드 항목."""
        for i in range(parent.childCount()):
            yield parent.child(i)
            yield from self._child_items(parent.child(i))

    def _on_icon(self, project_id: str, data: bytes):
        if not (icon := rounded_icon(data)):
            return
        self._icons[project_id] = icon
        self._child_icons[project_id] = small = rounded_icon(data, CHILD_ICON_SIZE, 5)
        with self._quiet():  # 아이콘을 넣는 것도 itemChanged를 일으키므로 체크 처리와 구분
            for item in self._top_items():
                if item.data(self.COL_NAME, ROLE_PID) == project_id:
                    item.setIcon(self.COL_NAME, icon)
                for child in self._child_items(item):
                    if child.data(self.COL_NAME, ROLE_NODE).project_id == project_id:
                        child.setIcon(self.COL_NAME, small)

    # ================================================================ 체크 → 의존 모드
    def _on_item_changed(self, item: QTreeWidgetItem, column: int):
        flags = item.flags()
        if (self._updating or column != self.COL_NAME
                or not (flags & Qt.ItemIsUserCheckable and flags & Qt.ItemIsEnabled)):  # 체크할 수 있는 항목만
            return
        if item.parent() is None:
            self._on_top_checked(item)
        else:
            with self._quiet():
                self._sync_children(item, self._is_active(item))
        self._update_install_button()

    def _on_top_checked(self, item: QTreeWidgetItem):
        pid = item.data(self.COL_NAME, ROLE_PID)
        if item.checkState(self.COL_NAME) != Qt.Checked:
            item.takeChildren()
            self._set_idle(item)
            return
        if pid in self._resolved:
            self._show_plan(item, self._resolved[pid])
            return
        self._set_state(item, "버전 확인 중…", "muted")
        if pid not in self._resolving:
            self._resolving.add(pid)
            resolver = Resolver(LOADER, self.game_version, self.include_prerelease, self.installed)
            self._start(ResolveWorker(resolver, pid, self._wanted.get(pid), self.index.mod_ids),
                        done=self._on_resolved, failed=self._on_resolve_failed)

    def _top_item(self, project_id: str) -> QTreeWidgetItem | None:
        return next((it for it in self._top_items() if it.data(self.COL_NAME, ROLE_PID) == project_id), None)

    def _on_resolve_failed(self, project_id: str, msg: str):
        self._resolving.discard(project_id)
        if item := self._top_item(project_id):
            with self._quiet():
                item.setCheckState(self.COL_NAME, Qt.Unchecked)
            self._set_state(item, "확인 실패", "warn")
            item.setToolTip(self.COL_STATE, msg)
        self._update_install_button()

    def _on_resolved(self, project_id: str, node: PlanNode):
        self._resolving.discard(project_id)
        self._resolved[project_id] = node
        item = self._top_item(project_id)
        if item and item.checkState(self.COL_NAME) == Qt.Checked:
            self._show_plan(item, node)
        elif item:  # 확인하는 동안 체크를 풀었으면 '버전 확인 중…'을 지움
            self._set_idle(item)
        self._update_install_button()

    def _show_plan(self, item: QTreeWidgetItem, node: PlanNode):
        with self._quiet():
            self._fill_plan(item, node)

    def _fill_plan(self, item: QTreeWidgetItem, node: PlanNode):
        item.setData(self.COL_NAME, ROLE_NODE, node)
        item.takeChildren()
        if node.version is None:
            item.setCheckState(self.COL_NAME, Qt.Unchecked)
            item.setFlags(Qt.ItemIsEnabled)
            self._set_unavailable(item, node)
        elif node.installed:  # 다른 파일(Modrinth에 없는 빌드 등)로 설치되어 있어 이제 알게 됨
            item.setCheckState(self.COL_NAME, Qt.Unchecked)
            item.setFlags(Qt.ItemIsUserCheckable)
            self._set_state(item, "설치됨", "muted", "같은 모드가 다른 파일로 이미 설치되어 있습니다.")
        else:
            self._set_version(item, node)
            self._add_children(item, node)
            item.setExpanded(True)
            self._sync_children(item, True)
            nodes = [child.data(self.COL_NAME, ROLE_NODE) for child in self._child_items(item)]
            self._load_icons({n.project_id: n.project.get("icon_url") for n in nodes})

    def _add_children(self, parent: QTreeWidgetItem, node: PlanNode):
        for child in node.children:
            it = QTreeWidgetItem(parent)
            it.setData(self.COL_NAME, ROLE_NODE, child)
            it.setText(self.COL_NAME, child.title)
            if child.project_id in self._child_icons:
                it.setIcon(self.COL_NAME, self._child_icons[child.project_id])
            it.setText(self.COL_INFO, KIND_TEXT[child.kind])
            self._set_env(it, project_environment(child.project))
            it.setForeground(self.COL_INFO, QColor(self.colors["warn" if child.kind == "incompatible" else "muted"]))
            if child.kind == "incompatible":
                it.setFlags(Qt.ItemIsEnabled)
                self._set_state(it, "⚠ 설치됨 — 충돌", "warn")
            elif child.installed:
                it.setFlags(Qt.ItemIsEnabled)
                self._set_state(it, "설치됨", "muted")
            elif child.version is None:
                it.setFlags(Qt.ItemIsEnabled)
                self._set_unavailable(it, child)
            else:
                it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
                it.setCheckState(self.COL_NAME, Qt.Checked if child.kind == "required" else Qt.Unchecked)
                self._set_version(it, child)
            self._add_children(it, child)
            it.setExpanded(True)

    @staticmethod
    def _installable(item: QTreeWidgetItem) -> bool:
        node: PlanNode | None = item.data(0, ROLE_NODE)
        return bool(node and node.installable)

    def _is_active(self, item: QTreeWidgetItem) -> bool:
        """이 항목이 설치 대상인지: 자신과 모든 상위 항목이 체크되어 있어야 함."""
        while item is not None:
            if not (item.flags() & Qt.ItemIsUserCheckable) or item.checkState(self.COL_NAME) != Qt.Checked:
                return False
            item = item.parent()
        return True

    def _sync_children(self, item: QTreeWidgetItem, active: bool):
        """상위 항목이 빠지면 하위 의존 모드는 고를 수 없게 흐리게.
        비활성일 때는 설치되지 않으므로 빈 체크박스로 보여 주고, 다시 활성이 되면 원래 체크 상태로 되돌림."""
        for i in range(item.childCount()):
            child = item.child(i)
            if self._installable(child):
                child.setFlags(Qt.ItemIsUserCheckable | (Qt.ItemIsEnabled if active else Qt.NoItemFlags))
                saved = child.data(self.COL_NAME, ROLE_SAVED)
                if not active and saved is None:
                    child.setData(self.COL_NAME, ROLE_SAVED, child.checkState(self.COL_NAME))
                    child.setCheckState(self.COL_NAME, Qt.Unchecked)
                elif active and saved is not None:
                    child.setCheckState(self.COL_NAME, Qt.CheckState(saved))
                    child.setData(self.COL_NAME, ROLE_SAVED, None)
                child_active = active and child.checkState(self.COL_NAME) == Qt.Checked
            else:
                child.setDisabled(not active)
                child_active = False
            self._sync_children(child, child_active)

    # ================================================================ 설치
    def _plan(self) -> dict[str, tuple[str, dict]]:
        """체크된 모드들 → {project_id: (이름, 설치할 Version)}"""
        return {pid: (node.title, node.version) for pid, node in self._plan_nodes().items()}

    def _issues(self) -> list[VersionIssue]:
        """체크된 모드들을 설치하면 새로 생기는 버전 문제."""
        added = [LocalMod.planned(self.folder / file["filename"], n.version, n.project, n.info)
                 for n in self._plan_nodes().values() if (file := primary_file(n.version))]
        return self.index.versions.new_issues_if_added(added)

    def _plan_nodes(self) -> dict[str, PlanNode]:
        """체크된 모드들 (중복 제거)."""
        plan: dict[str, PlanNode] = {}

        def walk(item: QTreeWidgetItem):
            if not (item.flags() & Qt.ItemIsEnabled) or item.checkState(self.COL_NAME) != Qt.Checked:
                return
            node: PlanNode | None = item.data(self.COL_NAME, ROLE_NODE)
            if node and node.installable:
                if node.project_id not in plan or node.pinned:  # 같은 모드가 여러 번 나오면 지정된 버전으로
                    plan[node.project_id] = node
            for i in range(item.childCount()):
                walk(item.child(i))

        for item in self._top_items():
            walk(item)
        return plan

    def _update_install_button(self):
        n = len(self._plan())
        self.install_btn.setText(f"설치 ({n})" if n else "설치")
        self.install_btn.setEnabled(n > 0 and not self._busy and not self._resolving)
        self.issue_box.show_issues(self._issues())
        self.install_btn.setToolTip("의존 모드를 확인하는 중입니다." if self._resolving else "")

    def _install(self):
        plan = list(self._plan().values())
        if not plan:
            return
        names = bullet_list([f"{title}  {version['version_number']}" for title, version in plan])
        text = f"{len(plan)}개 모드를 설치할까요?\n\n{names}"
        if issues := self._issues():
            answer = QMessageBox.warning(self, "모드 설치", f"{text}\n\n{issues_text(issues, '설치하면')}",
                                         QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        else:
            answer = QMessageBox.question(self, "모드 설치", text)
        if answer != QMessageBox.Yes:
            return
        self._busy = True
        for w in (self.tree, self.query_edit, self.search_btn, self.more_btn, self.install_btn, self.close_btn):
            w.setEnabled(False)
        self.progress.start_batch(len(plan))
        self.progress.show()
        self._start(install_worker(plan, self.folder), progress=self._on_install_progress,
                    file_progress=self.progress.set_bytes, done=self._on_install_done)

    def _on_install_progress(self, i: int, n: int, title: str):
        self.progress.set_item(i)
        self.status_label.setText(f"설치 중 ({i + 1}/{n}) · {title}")

    def _on_install_done(self, ok: int, errors: list):
        self._busy = False
        self.installed_count = ok
        show_result(self, "설치 결과", result_text(ok, "설치"), errors)
        self.accept()

    # ================================================================ 닫기
    def reject(self):
        if self._busy:  # 설치 중에는 닫지 않음
            return
        super().reject()

    def done(self, result: int):
        # 아직 도는 작업(검색, 의존 모드 확인)은 창이 사라진 뒤 끝나도 안전하도록 신호를 끊고 따로 보관
        self._stop_threads()
        super().done(result)
