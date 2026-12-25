"""버전이 서로 맞지 않는 모드 찾기 (Qt 비의존).

Modrinth 정보가 아니라 게임(Fabric)이 실제로 확인하는 .jar 안의 조건(depends / breaks)으로 판단합니다.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Collection

from .jar_info import ModInfo
from .mods import LocalMod, Status
from .versions import describe, matches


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


class VersionChecker:
    """모드들의 버전이 서로 맞는지 확인."""

    def __init__(self, mods: list[LocalMod]):
        self._mods = mods
        self._by_mod_id: dict[str, list[LocalMod]] = {}
        for m in mods:
            for mod_id in {m.info.id, *m.info.provides} if m.info else ():
                self._by_mod_id.setdefault(mod_id, []).append(m)

    def issues(self, mod: LocalMod, updating: Collection[Path] = ()) -> list[VersionIssue]:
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
        return [i for m in self._mods for i in self.issues(m, updating) if i.key not in self._issues_now]

    @cached_property
    def _issues_now(self) -> set[tuple]:
        return {i.key for m in self._mods for i in self.issues(m)}

    def new_issues_if_added(self, added: list[LocalMod], removed: Collection[Path] = ()) -> list[VersionIssue]:
        """added(info와 latest_info를 채운 모드들)를 설치하고 removed를 치우면 새로 생기는 문제."""
        after = VersionChecker([*(m for m in self._mods if m.path not in removed), *added])
        paths = {m.path for m in added}
        return [i for m in after._mods for i in after.issues(m, paths) if i.key not in self._issues_now]

    def blocked_updates(self) -> dict[Path, VersionIssue]:
        """업데이트할 수 있는 모드 중, 업데이트하면 다른 모드와 맞지 않게 되는 것과 그 이유.
        모두 업데이트한다고 보고 문제가 되는 모드를 하나씩 뺍니다. (함께 업데이트하면 괜찮은 모드는 빠지지 않음)"""
        updating = {m.path for m in self._mods if m.status is Status.OUTDATED}
        blocked: dict[Path, VersionIssue] = {}
        changed = True
        while changed:  # 하나를 빼면 다른 모드가 새로 문제가 될 수 있으므로 더 뺄 것이 없을 때까지
            changed = False
            for m in self._mods:
                while issue := next((i for i in self.issues(m, updating) if i.key not in self._issues_now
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
