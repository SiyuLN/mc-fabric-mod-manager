"""모드 사이의 의존 관계 (Qt 비의존).

설치 출처를 따로 기록하지 않고, 설치된 각 모드 버전의 Modrinth 의존 정보로 매번 계산합니다.
그래서 직접 넣은 모드에도 똑같이 적용됩니다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Collection

from . import modrinth_api as api
from .mods import Dependency, LocalMod, ModInfo, Status
from .versions import describe, matches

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


@dataclass
class VersionIssue:
    """버전이 .jar에 적힌 조건과 맞지 않는 모드. 이대로면 게임이 실행되지 않습니다."""
    mod: LocalMod     # 조건을 적은 모드
    other: LocalMod   # 조건에 맞지 않는 모드
    version: str      # other의 버전
    updated: bool     # version이 업데이트할 새 버전인지 (False = 지금 설치된 버전)
    conditions: list[str]
    breaks: bool  # True = 이 조건의 버전과는 함께 쓸 수 없음, False = 이 조건의 버전이 필요함

    @property
    def key(self) -> tuple:
        return self.mod.path, self.other.path, self.breaks

    @property
    def text(self) -> str:
        """"Sodium — 0.5.11 필요 (현재 0.8.15)" """
        wanted = describe(self.conditions)
        if not self.breaks:
            text = f"{wanted} 필요"
        else:
            text = f"{wanted} 버전과 함께 쓸 수 없음" if wanted else "함께 쓸 수 없음"
        return f"{self.other.title} — {text} ({'새 버전' if self.updated else '현재'} {self.version.partition('+')[0]})"


def _plain(name: str) -> str:
    """이름 비교용: 소문자와 숫자만 ("Cloth-Config" = "cloth_config")."""
    return "".join(c for c in name.lower() if c.isalnum())


class DependencyIndex:
    """설치된 모드들의 의존 관계 조회."""

    def __init__(self, mods: list[LocalMod], projects: dict[str, dict]):
        self._mods = mods
        self._projects = projects
        self._titles = {pid: p.get("title", pid) for pid, p in projects.items()}
        self.installed: dict[str, LocalMod] = {}
        for m in mods:
            if m.project_id:
                self.installed.setdefault(m.project_id, m)
        # Modrinth에 없는 파일(GitHub에서 받은 빌드 등)은 .jar에 적힌 id가 프로젝트 주소 이름과 같으면 그 모드로 봄
        slugs = {_plain(p["slug"]): pid for pid, p in projects.items() if p.get("slug")}
        self._unregistered: dict[Path, str] = {}  # 파일 -> 알아낸 project_id
        for m in mods:
            if not m.project_id and m.info and (pid := next(
                    filter(None, (slugs.get(_plain(i)) for i in (m.info.id, *m.info.provides))), None)):
                self._unregistered[m.path] = pid
                self.installed.setdefault(pid, m)
        self._by_mod_id: dict[str, list[LocalMod]] = {}
        for m in mods:
            for mod_id in {m.info.id, *m.info.provides} if m.info else ():
                self._by_mod_id.setdefault(mod_id, []).append(m)
        self._users: dict[str, list[tuple[LocalMod, str]]] = {}
        for m in mods:
            for d in m.dependencies:
                if d.kind in USES:
                    self._users.setdefault(d.project_id, []).append((m, d.kind))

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

    def version_issues(self, mod: LocalMod, updating: Collection[Path] = ()) -> list[VersionIssue]:
        """설치되어 있지만 버전이 맞지 않는 모드들. Modrinth 정보가 아니라 .jar에 적힌 조건으로 판단합니다.
        같은 모드가 여러 개면 모두 맞지 않을 때만, 조건을 해석할 수 없으면 넣지 않습니다.
        updating: 새 버전으로 바꾼다고 가정할 모드들 (새 버전의 정보를 못 읽었으면 판단하지 않음)"""
        def info(m: LocalMod) -> ModInfo | None:
            return m.latest_info if m.path in updating else m.info

        issues = []
        own = info(mod)
        for conditions, breaks in ((own.depends, False), (own.breaks, True)) if own else ():
            for mod_id, wanted in conditions.items():
                others = [m for m in self._by_mod_id.get(mod_id, []) if m.mod_id != mod.mod_id]
                if others and all((i := info(m)) and matches(i.version, wanted) is breaks for m in others):
                    first = others[0]
                    issues.append(VersionIssue(mod, first, info(first).version, first.path in updating,
                                               wanted, breaks))
        return issues

    def new_issues(self, updating: Collection[Path]) -> list[VersionIssue]:
        """updating을 새 버전으로 바꾸면 새로 생기는 문제 (지금도 있는 문제는 제외)."""
        return [i for m in self._mods for i in self.version_issues(m, updating) if i.key not in self._issues_now]

    @cached_property
    def _issues_now(self) -> set[tuple]:
        return {i.key for m in self._mods for i in self.version_issues(m)}

    def issues_if_added(self, added: list[LocalMod], removed: Collection[Path] = ()) -> list[VersionIssue]:
        """added(info와 latest_info를 채운 모드들)를 설치하고 removed를 치우면 새로 생기는 문제."""
        after = DependencyIndex([*(m for m in self._mods if m.path not in removed), *added], {})
        paths = {m.path for m in added}
        return [i for m in after._mods for i in after.version_issues(m, paths) if i.key not in self._issues_now]

    def blocked_updates(self) -> dict[Path, VersionIssue]:
        """업데이트할 수 있는 모드 중, 업데이트하면 다른 모드와 맞지 않게 되는 것과 그 이유.
        모두 업데이트한다고 보고 문제가 되는 모드를 하나씩 뺍니다. (함께 업데이트하면 괜찮은 모드는 빠지지 않음)"""
        updating = {m.path for m in self._mods if m.status is Status.OUTDATED}
        blocked: dict[Path, VersionIssue] = {}
        changed = True
        while changed:  # 하나를 빼면 다른 모드가 새로 문제가 될 수 있으므로 더 뺄 것이 없을 때까지
            changed = False
            for m in self._mods:
                while issue := next((i for i in self.version_issues(m, updating) if i.key not in self._issues_now
                                     and {m.path, i.other.path} & updating), None):
                    path = issue.other.path if issue.other.path in updating else m.path
                    updating.discard(path)
                    blocked[path] = issue
                    changed = True
        # 다른 모드가 빠져서 이제 괜찮아졌으면 다시 넣음 (더 넣을 것이 없을 때까지)
        while path := next((p for p in blocked if not self.new_issues(updating | {p})), None):
            updating.add(path)
            del blocked[path]
        return blocked

    def has_conflict(self, mod: LocalMod) -> bool:
        return bool(self.conflicts(mod) or self.version_issues(mod))

    def users(self, mod: LocalMod) -> list[tuple[LocalMod, str]]:
        """이 모드를 의존 모드로 쓰는 설치된 모드들과 그 종류."""
        return list(self._users.get(self.project_id(mod) or "", []))

    # ---------- 삭제 ----------
    @property
    def lacks_fabric_api(self) -> bool:
        """Fabric API가 꼭 필요한 모드가 있는데 설치되지 않았는지."""
        return any(m.needs_fabric_api for m in self._mods) and not any(map(is_fabric_api, self._mods))

    @property
    def installed_ids(self) -> set[str]:
        """설치된 프로젝트들. Modrinth에 없는 파일로 설치한 Fabric API도 넣어 또 설치하지 않게 함."""
        return set(self.installed) | ({FABRIC_API} if any(map(is_fabric_api, self._mods)) else set())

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
