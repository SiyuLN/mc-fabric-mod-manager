"""새로 설치할 모드의 설치 계획 (의존 모드 트리) 만들기 (Qt 비의존)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from . import modrinth_api as api
from .dependencies import FABRIC_API, lookup_version_projects, version_dependencies
from .jar_info import ModInfo, fetch_infos
from .modrinth_api import pick_version
from .mods import Dependency

MAX_DEPTH = 4  # 의존 모드의 의존 모드… 를 몇 단계까지 따라갈지
MAX_REQUESTS = 6  # 버전 목록을 동시에 요청할 최대 개수


@dataclass
class PlanNode:
    project: dict                 # Modrinth project (id, title, icon_url …)
    kind: str                     # "root" | "required" | "optional" | "incompatible"
    version: dict | None = None   # 설치할 버전 (None = 호환 버전 없음 / 이미 설치됨)
    installed: bool = False
    prerelease_only: bool = False  # 정식 버전은 없고 Alpha / Beta만 있음
    children: list["PlanNode"] = field(default_factory=list)
    wanted_id: str | None = None  # 이 모드를 쓰는 모드가 지정한 버전
    pinned: bool = False          # 지정한 버전을 골라서 최신 버전과 다름
    info: ModInfo | None = None   # 설치할 파일의 fabric.mod.json (충돌 확인용, None = 알 수 없음)

    @property
    def project_id(self) -> str:
        return self.project["id"]

    @property
    def title(self) -> str:
        return self.project.get("title", self.project_id)

    @property
    def installable(self) -> bool:
        return self.kind != "incompatible" and not self.installed and self.version is not None


def load_infos(root: PlanNode, installed_mod_ids: set[str]) -> None:
    """설치할 수 있는 모든 노드의 info를 채웁니다.
    Modrinth에 없는 파일로 이미 설치된 모드는 이때 .jar의 id로 알 수 있으므로 '설치됨'으로 바꿉니다."""
    nodes, todo = [], [root]
    while todo:
        node = todo.pop()
        todo += node.children
        if node.installable:
            nodes.append(node)
    infos = fetch_infos([n.version for n in nodes])
    for n in nodes:
        n.info = infos[n.version["id"]]
        if n.info and n.info.id in installed_mod_ids:
            n.installed, n.children = True, []


class Resolver:
    """선택한 게임 버전 / 로더 / 버전 종류 기준으로 프로젝트의 설치 계획을 만듭니다.

    - 필수 의존 모드는 끝까지(MAX_DEPTH) 따라갑니다.
    - 선택 의존 모드는 사용자가 고른 모드(root)의 것만 보여 줍니다.
    - 의존 모드의 버전이 지정되어 있으면 최신 버전 대신 그 버전을 고릅니다. (최신 버전과는 안 맞을 수 있음)
    - 함께 쓰면 안 되는 모드는 이미 설치된 경우에만 경고용으로 넣습니다.
    """

    def __init__(self, loader: str, game_version: str, include_prerelease: bool,
                 installed_project_ids: set[str]):
        self.loader = loader
        self.game_version = game_version
        self.include_prerelease = include_prerelease
        self.installed = installed_project_ids
        self._projects: dict[str, dict] = {}
        self._versions: dict[str, list[dict]] = {}  # project_id -> 게임 버전 / 로더에 맞는 버전들

    def resolve(self, project_id: str, wanted_id: str | None = None) -> PlanNode:
        project = self._get_projects([project_id]).get(project_id)
        if not project:
            raise api.ModrinthError("Modrinth에서 모드 정보를 찾을 수 없습니다.")
        root = PlanNode(project, "root", installed=project_id in self.installed, wanted_id=wanted_id)
        # 한 단계씩 내려가며, 같은 단계에 필요한 정보는 한꺼번에 받습니다. (노드, 상위 모드들)
        level: list[tuple[PlanNode, frozenset[str]]] = [(root, frozenset())]
        for depth in range(MAX_DEPTH + 1):
            level = [(n, up) for n, up in level if not n.installed and n.kind != "incompatible"]
            if not level:
                break
            self._load_versions({n.project_id for n, _ in level})
            for node, _ in level:
                self._choose_version(node)
            level = [(n, up) for n, up in level if n.version]
            if depth < MAX_DEPTH:
                level = self._add_children(level)
        return root

    def _add_children(self, level: list[tuple[PlanNode, frozenset[str]]]
                      ) -> list[tuple[PlanNode, frozenset[str]]]:
        """각 노드에 의존 모드를 붙이고, 새로 붙인 노드들(다음 단계)을 돌려줍니다."""
        v2p = lookup_version_projects([n.version for n, _ in level])
        wanted = [(n, up | {n.project_id}, d) for n, up in level
                  for d in version_dependencies(n.version, v2p) if self._wanted(n, up, d)]
        projects = self._get_projects(list({d.project_id for _, _, d in wanted}))
        children = []
        for node, ancestors, d in wanted:
            if project := projects.get(d.project_id):
                child = PlanNode(project, d.kind, installed=d.project_id in self.installed, wanted_id=d.version_id)
                node.children.append(child)
                children.append((child, ancestors))
        return children

    def _wanted(self, node: PlanNode, ancestors: frozenset[str], dep: Dependency) -> bool:
        if dep.project_id in ancestors:
            return False
        installed = dep.project_id in self.installed
        # Fabric API는 거의 모든 모드가 쓰므로, 이미 설치되어 있으면 트리에 보여 주지 않음
        if dep.project_id == FABRIC_API and installed:
            return False
        return (dep.kind == "required"
                or (dep.kind == "optional" and node.kind == "root")
                or (dep.kind == "incompatible" and installed))

    def _choose_version(self, node: PlanNode) -> None:
        versions = self._versions[node.project_id]
        latest = pick_version(versions, self.include_prerelease)
        node.version = pick_version(versions, self.include_prerelease, node.wanted_id)
        node.pinned = node.version is not latest
        node.prerelease_only = bool(versions) and not node.version

    def _load_versions(self, ids: set[str]) -> None:
        """버전 목록을 동시에 조회."""
        missing = [i for i in ids if i not in self._versions]
        if not missing:
            return
        with ThreadPoolExecutor(max_workers=MAX_REQUESTS) as pool:
            results = pool.map(lambda i: api.get_project_versions(i, [self.loader], [self.game_version]), missing)
            self._versions.update(zip(missing, results))

    def _get_projects(self, ids: list[str]) -> dict[str, dict]:
        missing = [i for i in ids if i not in self._projects]
        if missing:
            self._projects.update(api.get_projects(missing))
        return {i: self._projects[i] for i in ids if i in self._projects}
