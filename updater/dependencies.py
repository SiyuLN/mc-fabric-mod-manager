"""모드 사이의 의존 관계 (Qt 비의존).

설치 출처를 따로 기록하지 않고, 설치된 각 모드 버전의 Modrinth 의존 정보로 매번 계산합니다.
그래서 직접 넣은 모드에도 똑같이 적용됩니다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from . import modrinth_api as api
from .mods import Dependency, LocalMod
from .version_conflicts import VersionChecker

DEPENDENCY_KINDS = ("required", "optional", "incompatible")  # "embedded"(내장)는 무시
USES = ("required", "optional")
# 거의 모든 Fabric 모드가 쓰는 기본 라이브러리라, 설치되어 있으면 의존 관계 표시에서 뺍니다.
# 없으면 게임이 실행되지 않으므로 다른 의존 모드처럼 표시합니다.
FABRIC_API = "P7dR8mSH"
FABRIC_API_IDS = {"fabric-api", "fabric"}  # fabric.mod.json에 적는 id ("fabric"은 예전 이름)


def is_fabric_api(mod: LocalMod) -> bool:
    return mod.project_id == FABRIC_API or bool(
        mod.info and FABRIC_API_IDS & {mod.info.id, *mod.info.provides})


def unresolved_version_ids(version: dict) -> set[str]:
    """project_id 없이 version_id만 적힌 의존 항목들."""
    return {d["version_id"] for d in version.get("dependencies", [])
            if not d.get("project_id") and d.get("version_id")}


def lookup_version_projects(versions: list[dict]) -> dict[str, str]:
    """의존 항목에 version_id만 적힌 경우를 위해 한 번에 조회: version_id -> project_id"""
    missing: set[str] = set()
    for v in versions:
        missing |= unresolved_version_ids(v)
    if not missing:
        return {}
    return {vid: v["project_id"] for vid, v in api.get_versions(sorted(missing)).items()}


def version_dependencies(version: dict, version_to_project: dict[str, str] | None = None
                         ) -> list[Dependency]:
    """Version의 의존 목록 (자기 자신, 중복, 내장 제외)."""
    v2p = version_to_project or {}
    out: list[Dependency] = []
    seen: set[str] = set()
    for d in version.get("dependencies", []):
        kind = d.get("dependency_type")
        pid = d.get("project_id") or v2p.get(d.get("version_id") or "")
        if kind not in DEPENDENCY_KINDS or not pid or pid == version.get("project_id") or pid in seen:
            continue
        seen.add(pid)
        out.append(Dependency(pid, kind, d.get("version_id")))
    return out


def resolve_dependencies(mods: list[LocalMod]) -> None:
    """설치된 각 모드의 의존 목록을 채웁니다. Fabric API는 설치되지 않았을 때만 넣습니다."""
    has_fabric_api = any(map(is_fabric_api, mods))
    v2p = lookup_version_projects([m.current for m in mods if m.current])
    for m in mods:
        deps = version_dependencies(m.current, v2p) if m.current else []
        fabric_api = next((d for d in deps if d.project_id == FABRIC_API), None)
        if m.info and FABRIC_API_IDS & m.info.depends.keys() and not is_fabric_api(m):
            # Modrinth에 없거나 의존 정보가 빠진 모드도 .jar에 적혀 있으면 필수
            fabric_api = Dependency(FABRIC_API, "required", fabric_api.version_id if fabric_api else None)
        m.needs_fabric_api = bool(fabric_api and fabric_api.kind == "required")
        m.dependencies = [d for d in deps if d.project_id != FABRIC_API]
        if fabric_api and not has_fabric_api:
            m.dependencies.append(fabric_api)


@dataclass
class MissingDependency:
    """설치되지 않은 의존 모드 하나 (여러 모드가 함께 필요로 하면 합쳐서)."""
    project_id: str
    title: str
    required_by: list[str] = field(default_factory=list)  # 이 모드를 필수로 쓰는 설치된 모드 이름
    optional_by: list[str] = field(default_factory=list)  # 이 모드를 선택으로 쓰는 설치된 모드 이름
    project: dict | None = None                           # Modrinth 프로젝트 정보 (아이콘 등, 없을 수 있음)
    version_id: str | None = None                         # 이 모드를 쓰는 모드가 지정한 버전 (필수로 쓰는 쪽 우선)

    @property
    def kind(self) -> str:
        """하나라도 필수로 쓰면 "required" (누군가에게는 꼭 필요하므로)."""
        return "required" if self.required_by else "optional"

    @property
    def users(self) -> list[str]:
        """필수로 쓰는 모드 먼저."""
        return [*self.required_by, *self.optional_by]


def _plain(name: str) -> str:
    """이름 비교용: 소문자와 숫자만 ("Cloth-Config" = "cloth_config")."""
    return "".join(c for c in name.lower() if c.isalnum())


class DependencyIndex:
    """설치된 모드들의 의존 관계 조회."""

    def __init__(self, mods: list[LocalMod], projects: dict[str, dict]):
        self._mods = mods
        self._projects = projects
        self.versions = VersionChecker(mods)  # 버전이 맞지 않는 모드 확인
        self._titles = {pid: p.get("title", pid) for pid, p in projects.items()}
        self.installed: dict[str, LocalMod] = {}
        for m in mods:
            if m.project_id:
                self.installed.setdefault(m.project_id, m)
        self._unregistered = self._find_unregistered()  # 파일 -> 알아낸 project_id
        for m in mods:
            if pid := self._unregistered.get(m.path):
                self.installed.setdefault(pid, m)
        self._users: dict[str, list[tuple[LocalMod, str]]] = {}
        for m in mods:
            for d in m.dependencies:
                if d.kind in USES:
                    self._users.setdefault(d.project_id, []).append((m, d.kind))

    def _find_unregistered(self) -> dict[Path, str]:
        """Modrinth에 없는 파일(GitHub에서 받은 빌드 등)은 .jar에 적힌 id가 프로젝트 주소 이름과 같으면 그 모드로 봄."""
        slugs = {_plain(p["slug"]): pid for pid, p in self._projects.items() if p.get("slug")}
        found = {}
        for m in self._mods:
            if not m.project_id and m.info and (pid := next(
                    filter(None, (slugs.get(_plain(i)) for i in (m.info.id, *m.info.provides))), None)):
                found[m.path] = pid
        return found

    def title(self, project_id: str) -> str:
        if mod := self.installed.get(project_id):
            return mod.title
        return self._titles.get(project_id, project_id)

    def project_id(self, mod: LocalMod) -> str | None:
        """설치된 모드의 project_id. Modrinth에 없는 파일이면 알아낸 id (모르면 None)."""
        return mod.project_id or self._unregistered.get(mod.path)

    @property
    def mod_ids(self) -> set[str]:
        """설치된 모드들의 fabric.mod.json id."""
        return {m.mod_id for m in self._mods if m.mod_id}

    def is_installed(self, project_id: str) -> bool:
        return project_id in self.installed

    def needs(self, mod: LocalMod) -> list[Dependency]:
        """이 모드가 필요로 하는 모드 (필수 + 선택)."""
        return [d for d in mod.dependencies if d.kind in USES]

    def missing(self, mod: LocalMod, kind: str) -> list[str]:
        """설치되지 않은 의존 모드 (kind: "required" | "optional")."""
        return [d.project_id for d in mod.dependencies
                if d.kind == kind and not self.is_installed(d.project_id)]

    def missing_required(self, mod: LocalMod) -> list[str]:
        return self.missing(mod, "required")

    def missing_optional(self, mod: LocalMod) -> list[str]:
        return self.missing(mod, "optional")

    def missing_dependencies(self, mods: list[LocalMod]) -> list[MissingDependency]:
        """mods가 필요로 하는데 설치되지 않은 의존 모드들. 필수 먼저, 그다음 이름순."""
        found: dict[str, MissingDependency] = {}
        for kind, m in ((k, m) for k in USES for m in mods):  # 필수 먼저
            for d in self.needs(m):
                if d.kind != kind or self.is_installed(d.project_id):
                    continue
                dep = found.setdefault(d.project_id, MissingDependency(
                    d.project_id, self.title(d.project_id), project=self._projects.get(d.project_id)))
                names = dep.required_by if d.kind == "required" else dep.optional_by
                if m.title not in names:
                    names.append(m.title)
                dep.version_id = dep.version_id or d.version_id
        return sorted(found.values(), key=lambda x: (x.kind != "required", x.title.lower()))

    def conflicts(self, mod: LocalMod) -> list[str]:
        """함께 쓰면 안 되는데 설치되어 있는 모드."""
        return [d.project_id for d in mod.dependencies
                if d.kind == "incompatible" and self.is_installed(d.project_id)]

    def has_conflict(self, mod: LocalMod) -> bool:
        return bool(self.conflicts(mod) or self.versions.issues(mod))

    def users(self, mod: LocalMod) -> list[tuple[LocalMod, str]]:
        """이 모드를 의존 모드로 쓰는 설치된 모드들과 그 종류."""
        return list(self._users.get(self.project_id(mod) or "", []))

    @property
    def lacks_fabric_api(self) -> bool:
        """Fabric API가 꼭 필요한 모드가 있는데 설치되지 않았는지."""
        return any(m.needs_fabric_api for m in self._mods) and not any(map(is_fabric_api, self._mods))

    @property
    def installed_ids(self) -> set[str]:
        """설치된 프로젝트들. Modrinth에 없는 파일로 설치한 Fabric API도 넣어 또 설치하지 않게 함."""
        return set(self.installed) | ({FABRIC_API} if any(map(is_fabric_api, self._mods)) else set())

    # ---------- 삭제 ----------
    def removal_candidates(self, removing: list[LocalMod]) -> list[LocalMod]:
        """removing을 지우면 아무도 쓰지 않게 되는 의존 모드들 (연쇄 포함).
        단독으로 쓰는 모드일 수도 있으므로 자동 삭제하지 말고 사용자에게 물어볼 것."""
        gone: set[Path] = {m.path for m in removing}
        result: list[LocalMod] = []
        changed = True
        while changed:
            changed = False
            for m in [*removing, *result]:
                for d in self.needs(m):
                    dep = self.installed.get(d.project_id)
                    if not dep or dep.path in gone:
                        continue
                    if all(user.path in gone for user, _ in self._users.get(d.project_id, [])):
                        gone.add(dep.path)
                        result.append(dep)
                        changed = True
        return result

    def broken_by_removal(self, removing: list[LocalMod]) -> list[tuple[LocalMod, LocalMod]]:
        """(남는 모드, 그 모드가 필수로 쓰는데 지워지는 모드) 목록."""
        gone = {m.path for m in removing}
        rest = [m for m in self._mods if m.path not in gone]
        remaining = {self.project_id(m) for m in rest}  # 같은 모드가 하나 더 있으면 괜찮음
        broken = [(user, m) for m in removing if self.project_id(m) not in remaining for user, kind in self.users(m)
                  if kind == "required" and user.path not in gone]
        # Fabric API는 의존 목록에서 빼 두었으므로 따로 확인
        if (fabric_api := next(filter(is_fabric_api, removing), None)) and not any(map(is_fabric_api, rest)):
            broken += [(m, fabric_api) for m in rest if m.needs_fabric_api]
        return broken
