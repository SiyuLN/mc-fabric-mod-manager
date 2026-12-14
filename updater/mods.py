"""로컬 모드 모델과 스캔 / 업데이트 확인 / 업데이트 적용 (Qt 비의존)."""
from __future__ import annotations

import hashlib
import json
import shutil
from collections import Counter
from dataclasses import dataclass
from enum import Enum, auto
from pathlib import Path
from typing import Callable

from . import modrinth_api as api
from .modrinth_api import ByteProgress, ModrinthError

ScanProgress = Callable[[int, int, str], None]  # (index, total, 파일 이름)


class Status(Enum):
    OUTDATED = auto()      # 업데이트 가능
    INCOMPATIBLE = auto()  # Modrinth에 있지만 선택한 게임 버전용 파일 없음
    UP_TO_DATE = auto()    # 최신
    UNKNOWN = auto()       # Modrinth 미등록


def primary_file(version: dict | None) -> dict | None:
    if not version or not version.get("files"):
        return None
    files = version["files"]
    return next((f for f in files if f.get("primary")), files[0])


@dataclass
class LocalMod:
    path: Path
    sha1: str
    current: dict | None = None   # 설치된 파일의 Version
    latest: dict | None = None    # 선택한 게임 버전 기준 최신 Version
    project: dict | None = None

    @property
    def project_id(self) -> str | None:
        return self.current.get("project_id") if self.current else None

    @property
    def title(self) -> str:
        return self.project["title"] if self.project else self.path.stem

    @property
    def current_version(self) -> str | None:
        return self.current["version_number"] if self.current else None

    @property
    def latest_version(self) -> str | None:
        return self.latest["version_number"] if self.latest else None

    @property
    def status(self) -> Status:
        if not self.current:
            return Status.UNKNOWN
        if not self.latest:
            return Status.INCOMPATIBLE
        latest_file = primary_file(self.latest)
        if self.latest["id"] == self.current["id"] or (
                latest_file and latest_file["hashes"].get("sha1") == self.sha1):
            return Status.UP_TO_DATE
        return Status.OUTDATED


# --------------------------------------------------------------------------- #
# 스캔 / 조회
# --------------------------------------------------------------------------- #
def sha1_of(path: Path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def scan_folder(folder: Path, progress: ScanProgress | None = None) -> list[LocalMod]:
    """폴더 바로 아래의 .jar만 (backup 하위 폴더는 제외)."""
    jars = sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == ".jar")
    mods = []
    for i, path in enumerate(jars):
        if progress:
            progress(i, len(jars), path.name)
        mods.append(LocalMod(path=path, sha1=sha1_of(path)))
    return mods


def identify(mods: list[LocalMod]) -> None:
    found = api.get_versions_by_hashes(list({m.sha1 for m in mods}))
    for m in mods:
        m.current = found.get(m.sha1)


def check_updates(mods: list[LocalMod], loader: str, game_version: str,
                  include_prerelease: bool = False) -> None:
    known = list({m.sha1 for m in mods if m.current})
    if not known:
        return
    types = ["release", "beta", "alpha"] if include_prerelease else ["release"]
    latest = api.get_latest_versions_by_hashes(known, [loader], [game_version], types)
    for m in mods:
        m.latest = latest.get(m.sha1) if m.current else None
        if m.latest and _is_downgrade(m.current, m.latest, loader, game_version):
            m.latest = m.current


def _is_downgrade(current: dict, candidate: dict, loader: str, game_version: str) -> bool:
    """Release만 볼 때 설치된 Beta보다 오래된 Release를 '업데이트'로 권하지 않기 위한 판정.
    현재 버전이 이미 선택한 로더/게임 버전을 지원할 때만 해당합니다."""
    return (loader in current.get("loaders", [])
            and game_version in current.get("game_versions", [])
            and candidate.get("date_published", "") < current.get("date_published", ""))


def fetch_projects(mods: list[LocalMod]) -> None:
    ids = list({m.project_id for m in mods if m.project_id})
    if not ids:
        return
    projects = api.get_projects(ids)
    for m in mods:
        m.project = projects.get(m.project_id) if m.project_id else None


# --------------------------------------------------------------------------- #
# 게임 버전 자동 감지 (버전 목록을 못 불러왔을 때만 사용)
# --------------------------------------------------------------------------- #
def detect_game_version(folder: Path, mods: list[LocalMod], releases: list[str]) -> str | None:
    return _game_version_from_instance(folder) or _game_version_from_mods(mods, releases)


def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    except (OSError, ValueError):
        return None


def _game_version_from_instance(folder: Path) -> str | None:
    """Prism/MultiMC(mmc-pack.json) 또는 CurseForge(minecraftinstance.json) 인스턴스 설정."""
    for base in (folder.parent, folder.parent.parent):
        if pack := _read_json(base / "mmc-pack.json"):
            for comp in pack.get("components", []):
                if comp.get("uid") == "net.minecraft":
                    return comp.get("version")
    if cf := _read_json(folder.parent / "minecraftinstance.json"):
        return cf.get("gameVersion")
    return None


def _game_version_from_mods(mods: list[LocalMod], releases: list[str]) -> str | None:
    """가장 많은 모드가 지원하는 버전. 동률이면 최신 버전."""
    counts: Counter[str] = Counter()
    for m in mods:
        if m.current:
            counts.update(v for v in m.current.get("game_versions", [])
                          if not releases or v in releases)
    if not counts:
        return None
    rank = {v: i for i, v in enumerate(releases)}
    return max(counts, key=lambda v: (counts[v], -rank.get(v, 0)))


# --------------------------------------------------------------------------- #
# 업데이트 적용
# --------------------------------------------------------------------------- #
def apply_update(mod: LocalMod, backup_dir: Path | None,
                 progress_cb: ByteProgress | None = None) -> Path:
    file = primary_file(mod.latest)
    if not file:
        raise ModrinthError("다운로드할 파일이 없습니다.")
    folder = mod.path.parent
    target = folder / file["filename"]
    if target.exists() and target.resolve() != mod.path.resolve():
        raise ModrinthError(f"같은 이름의 파일이 이미 있습니다: {target.name}")

    # 1) .part 로 받아서 해시 검증 (마인크래프트는 .jar만 로드하므로 안전)
    tmp = folder / (file["filename"] + ".part")
    api.download_file(file["url"], tmp, file["hashes"].get("sha1"), progress_cb)

    # 2) 기존 파일 백업 또는 삭제
    try:
        if backup_dir:
            _move_to_backup(mod.path, backup_dir)
        else:
            mod.path.unlink()
    except OSError as e:
        tmp.unlink(missing_ok=True)
        raise ModrinthError(f"기존 파일을 옮길 수 없습니다 (게임 실행 중?): {e}") from e

    # 3) 새 파일로 교체
    tmp.replace(target)
    return target


def _move_to_backup(path: Path, backup_dir: Path) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    dest = backup_dir / path.name
    n = 1
    while dest.exists():
        dest = backup_dir / f"{path.stem} ({n}){path.suffix}"
        n += 1
    shutil.move(str(path), str(dest))
    return dest
