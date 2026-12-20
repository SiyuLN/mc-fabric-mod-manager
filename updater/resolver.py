"""새로 설치할 모드의 설치 계획 (의존 모드 트리) 만들기 (Qt 비의존)."""
from __future__ import annotations

from dataclasses import dataclass, field

from . import modrinth_api as api
from .dependencies import FABRIC_API, lookup_version_projects, version_dependencies
from .mods import pick_version

MAX_DEPTH = 4  # 의존 모드의 의존 모드… 를 몇 단계까지 따라갈지


@dataclass
class PlanNode:
    project: dict                 # Modrinth project (id, title, icon_url …)
    kind: str                     # "root" | "required" | "optional" | "incompatible"
    version: dict | None = None   # 설치할 버전 (None = 호환 버전 없음 / 이미 설치됨)
    installed: bool = False
    children: list["PlanNode"] = field(default_factory=list)

    @property
    def project_id(self) -> str:
        return self.project["id"]

    @property
    def title(self) -> str:
        return self.project.get("title", self.project_id)

    @property
    def installable(self) -> bool:
        return self.kind != "incompatible" and not self.installed and self.version is not None


class Resolver:
    """선택한 게임 버전 / 로더 / 버전 종류 기준으로 프로젝트의 설치 계획을 만듭니다.

    - 필수 의존 모드는 끝까지(MAX_DEPTH) 따라갑니다.
    - 선택 의존 모드는 사용자가 고른 모드(root)의 것만 보여 줍니다.
    - 함께 쓰면 안 되는 모드는 이미 설치된 경우에만 경고용으로 넣습니다.
    """

    def __init__(self, loader: str, game_version: str, include_prerelease: bool,
                 installed_project_ids: set[str]):
        self.loader = loader
        self.game_version = game_version
        self.include_prerelease = include_prerelease
        self.installed = installed_project_ids
        self._projects: dict[str, dict] = {}
        self._versions: dict[str, dict | None] = {}

    def resolve(self, project_id: str) -> PlanNode:
        project = self._get_projects([project_id]).get(project_id)
        if not project:
            raise api.ModrinthError("프로젝트 정보를 찾을 수 없습니다.")
        return self._node(project, "root", depth=0, ancestors=frozenset())

    def _node(self, project: dict, kind: str, depth: int, ancestors: frozenset[str]) -> PlanNode:
        pid = project["id"]
        node = PlanNode(project, kind, installed=pid in self.installed)
        if node.installed or kind == "incompatible":
            return node
        node.version = self._best_version(pid)
        if not node.version or depth >= MAX_DEPTH:
            return node

        v2p = lookup_version_projects([node.version])
        wanted = [d for d in version_dependencies(node.version, v2p)
                  if d.project_id not in ancestors | {pid}
                  # Fabric API는 거의 모든 모드가 쓰므로, 이미 설치되어 있으면 트리에 보여 주지 않음
                  and not (d.project_id == FABRIC_API and d.project_id in self.installed)
                  and (d.kind == "required"
                       or (d.kind == "optional" and kind == "root")
                       or (d.kind == "incompatible" and d.project_id in self.installed))]
        projects = self._get_projects([d.project_id for d in wanted])
        for d in wanted:
            if d.project_id in projects:
                node.children.append(
                    self._node(projects[d.project_id], d.kind, depth + 1, ancestors | {pid}))
        return node

    def _best_version(self, project_id: str) -> dict | None:
        if project_id not in self._versions:
            versions = api.get_project_versions(project_id, [self.loader], [self.game_version])
            self._versions[project_id] = pick_version(versions, self.include_prerelease)
        return self._versions[project_id]

    def _get_projects(self, ids: list[str]) -> dict[str, dict]:
        missing = [i for i in ids if i not in self._projects]
        if missing:
            self._projects.update(api.get_projects(missing))
        return {i: self._projects[i] for i in ids if i in self._projects}
