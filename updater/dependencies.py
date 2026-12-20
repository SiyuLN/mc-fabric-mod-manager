"""모드 사이의 의존 관계 (Qt 비의존).

설치 출처를 따로 기록하지 않고, 설치된 각 모드 버전의 Modrinth 의존 정보로 매번 계산합니다.
그래서 직접 넣은 모드에도 똑같이 적용됩니다.
"""
from __future__ import annotations

from pathlib import Path

from . import modrinth_api as api
from .mods import Dependency, LocalMod

DEPENDENCY_KINDS = ("required", "optional", "incompatible")  # "embedded"(내장)는 무시
USES = ("required", "optional")
# 거의 모든 Fabric 모드가 쓰는 기본 라이브러리라, 설치된 모드 목록의 의존 관계 표시에서는 뺍니다.
# (모드 추가 창에서는 없으면 설치되도록 그대로 둡니다.)
FABRIC_API = "P7dR8mSH"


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
        out.append(Dependency(pid, kind))
    return out


def resolve_dependencies(mods: list[LocalMod]) -> None:
    """설치된 각 모드의 의존 목록을 채웁니다."""
    v2p = lookup_version_projects([m.current for m in mods if m.current])
    for m in mods:
        deps = version_dependencies(m.current, v2p) if m.current else []
        m.dependencies = [d for d in deps if d.project_id != FABRIC_API]


class DependencyIndex:
    """설치된 모드들의 의존 관계 조회."""

    def __init__(self, mods: list[LocalMod], projects: dict[str, dict]):
        self._titles = {pid: p.get("title", pid) for pid, p in projects.items()}
        self.installed: dict[str, LocalMod] = {}
        for m in mods:
            if m.project_id:
                self.installed.setdefault(m.project_id, m)
        self._users: dict[str, list[tuple[LocalMod, str]]] = {}
        for m in mods:
            for d in m.dependencies:
                if d.kind in USES:
                    self._users.setdefault(d.project_id, []).append((m, d.kind))

    def title(self, project_id: str) -> str:
        if mod := self.installed.get(project_id):
            return mod.title
        return self._titles.get(project_id, project_id)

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

    def conflicts(self, mod: LocalMod) -> list[str]:
        """함께 쓰면 안 되는데 설치되어 있는 모드."""
        return [d.project_id for d in mod.dependencies
                if d.kind == "incompatible" and self.is_installed(d.project_id)]

    def users(self, mod: LocalMod) -> list[tuple[LocalMod, str]]:
        """이 모드를 의존 모드로 쓰는 설치된 모드들과 그 종류."""
        return list(self._users.get(mod.project_id, [])) if mod.project_id else []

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
        return [(user, m) for m in removing for user, kind in self.users(m)
                if kind == "required" and user.path not in gone]
