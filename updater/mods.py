"""로컬 모드 모델과 스캔 / 업데이트 확인 / 설치 / 업데이트 / 삭제 (Qt 비의존)."""
from __future__ import annotations

import hashlib
import json
import re
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from enum import Enum, auto
from pathlib import Path
from typing import BinaryIO, Callable, Iterator

from . import modrinth_api as api
from .modrinth_api import ByteProgress, ModrinthError

ScanProgress = Callable[[int, int, str], None]  # (index, total, 파일 이름)


class Status(Enum):
    OUTDATED = auto()      # 업데이트 가능
    CHANGE = auto()        # 설치된 모드보다 낮은 게임 버전을 선택함 (업데이트가 아니라 버전 변경)
    INCOMPATIBLE = auto()  # Modrinth에 있지만 선택한 게임 버전용 파일 없음
    UP_TO_DATE = auto()    # 최신
    UNKNOWN = auto()       # Modrinth 미등록
    DUPLICATE = auto()     # 같은 모드가 폴더에 여러 개 있음 (정리하기 전에는 업데이트하지 않음)


@dataclass(frozen=True)
class Dependency:
    project_id: str
    kind: str  # "required" | "optional" | "incompatible"
    version_id: str | None = None  # 제작자가 지정한 버전 (대부분은 지정하지 않음)


def primary_file(version: dict | None) -> dict | None:
    if not version or not version.get("files"):
        return None
    files = version["files"]
    return next((f for f in files if f.get("primary")), files[0])


def version_types(include_prerelease: bool) -> list[str]:
    return ["release", "beta", "alpha"] if include_prerelease else ["release"]


def pick_version(versions: list[dict], include_prerelease: bool, wanted_id: str | None = None) -> dict | None:
    """허용된 종류(Release / Alpha·Beta) 중 지정한 버전(wanted_id). 없으면 가장 최근 버전."""
    allowed = set(version_types(include_prerelease))
    candidates = [v for v in versions if v.get("version_type") in allowed]
    if wanted := next((v for v in candidates if v["id"] == wanted_id), None):
        return wanted
    return max(candidates, key=lambda v: v.get("date_published", ""), default=None)


@dataclass(frozen=True)
class ModInfo:
    """.jar 안 fabric.mod.json에서 읽은 정보. 게임(Fabric)은 이 값으로 모드와 버전을 구분합니다."""
    id: str
    version: str = ""
    provides: tuple[str, ...] = ()  # 이 모드가 대신할 수 있는 다른 id
    depends: dict[str, list[str]] = field(default_factory=dict)  # id -> 필요한 버전 조건 (하나만 만족하면 됨)
    breaks: dict[str, list[str]] = field(default_factory=dict)   # id -> 함께 쓸 수 없는 버전 조건


@dataclass
class LocalMod:
    path: Path
    sha1: str
    current: dict | None = None   # 설치된 파일의 Version
    latest: dict | None = None    # 선택한 게임 버전 기준 최신 Version
    project: dict | None = None
    dependencies: list[Dependency] = field(default_factory=list)  # 설치된 버전의 의존 모드
    lower_game: bool = False      # 선택한 게임 버전이 설치된 파일이 지원하는 버전보다 낮은지
    prerelease_only: bool = False  # 선택한 게임 버전용으로 Alpha / Beta만 있음 (정식 버전만 볼 때)
    info: ModInfo | None = None   # .jar 안 fabric.mod.json의 정보
    copies: list[LocalMod] = field(default_factory=list, repr=False, compare=False)  # 같은 모드의 다른 파일들
    latest_info: ModInfo | None = None  # latest 파일의 fabric.mod.json (업데이트하면 충돌하는지 미리 확인용)
    needs_fabric_api: bool = False      # Fabric API가 꼭 필요한지

    @property
    def mod_id(self) -> str | None:
        return self.info.id if self.info else None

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
        if self.copies:
            return Status.DUPLICATE
        if not self.current:
            return Status.UNKNOWN
        if not self.latest:
            return Status.INCOMPATIBLE
        latest_file = primary_file(self.latest)
        if self.latest["id"] == self.current["id"] or (
                latest_file and latest_file["hashes"].get("sha1") == self.sha1):
            return Status.UP_TO_DATE
        return Status.CHANGE if self.lower_game else Status.OUTDATED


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
        try:
            mods.append(LocalMod(path=path, sha1=sha1_of(path), info=read_mod_info(path)))
        except OSError as e:
            raise ModrinthError(f"파일을 읽지 못했습니다: {path.name}\n"
                                "다른 프로그램이 사용 중인지 확인하고 다시 시도하세요.") from e
    _mark_copies(mods)
    return mods


def read_mod_info(jar: Path | BinaryIO) -> ModInfo | None:
    """fabric.mod.json의 정보. 읽을 수 없으면 None."""
    try:
        with zipfile.ZipFile(jar) as z:
            # 설명에 줄바꿈이 그대로 들어간 파일도 있어 strict=False
            data = json.loads(z.read("fabric.mod.json").decode("utf-8-sig"), strict=False)
        if not isinstance(data["id"], str):
            return None
        provides = data.get("provides")
        return ModInfo(data["id"], str(data.get("version", "")),
                       tuple(p for p in provides if isinstance(p, str)) if isinstance(provides, list) else (),
                       _conditions(data.get("depends")), _conditions(data.get("breaks")))
    except (OSError, zipfile.BadZipFile, KeyError, ValueError, TypeError, RuntimeError, NotImplementedError):
        return None


def _conditions(raw: object) -> dict[str, list[str]]:
    """{"id": "조건"} 또는 {"id": ["조건", …]} → {"id": ["조건", …]} (형식이 다른 항목은 무시)"""
    out = {}
    for mod_id, value in raw.items() if isinstance(raw, dict) else ():
        values = [value] if isinstance(value, str) else value
        if isinstance(values, list) and values and all(isinstance(v, str) for v in values):
            out[mod_id] = values
    return out


def _mark_copies(mods: list[LocalMod]) -> None:
    groups: dict[str, list[LocalMod]] = {}
    for m in mods:
        if m.mod_id:
            groups.setdefault(m.mod_id, []).append(m)
    for m in mods:
        m.copies = [other for other in groups.get(m.mod_id or "", []) if other is not m]


def identify(mods: list[LocalMod]) -> None:
    found = api.get_versions_by_hashes(list({m.sha1 for m in mods}))
    for m in mods:
        m.current = found.get(m.sha1)


def check_updates(mods: list[LocalMod], loader: str, game_version: str,
                  include_prerelease: bool = False) -> None:
    if known := [m for m in mods if m.current]:
        _apply_latest(mods, _find_latest(known, loader, game_version, include_prerelease), loader, game_version)
        _find_prerelease_only(mods, loader, game_version, include_prerelease)


def identify_and_check(mods: list[LocalMod], loader: str, game_version: str,
                       include_prerelease: bool = False) -> None:
    """identify + check_updates. 게임 버전을 이미 알 때는 두 요청을 동시에 보내 기다리는 시간을 줄입니다."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        latest = pool.submit(_find_latest, mods, loader, game_version, include_prerelease)
        identify(mods)
        _apply_latest(mods, latest.result(), loader, game_version)
    _find_prerelease_only(mods, loader, game_version, include_prerelease)


def _find_latest(mods: list[LocalMod], loader: str, game_version: str, include_prerelease: bool) -> dict[str, dict]:
    return api.get_latest_versions_by_hashes(
        list({m.sha1 for m in mods}), [loader], [game_version], version_types(include_prerelease))


def _apply_latest(mods: list[LocalMod], latest: dict[str, dict], loader: str, game_version: str) -> None:
    for m in mods:
        m.latest = latest.get(m.sha1) if m.current else None
        if m.current and _runs_on(m.current, loader, game_version) and (
                m.latest is None or _is_older(m.latest, m.current)):
            m.latest = m.current  # 맞는 Beta가 설치되어 있는데 정식 버전이 없거나 더 오래됨: 그대로 두면 됨
        m.lower_game = bool(m.current) and _is_lower_game(m.current, game_version)


def _release_key(version: str) -> tuple[int, ...] | None:
    """'1.21.1' -> (1, 21, 1). 스냅샷 등 정식 버전이 아니면 None."""
    return tuple(map(int, version.split("."))) if re.fullmatch(r"\d+(\.\d+)+", version) else None


def _is_lower_game(current: dict, game_version: str) -> bool:
    """설치된 파일이 game_version을 지원하지 않고, 그보다 높은 게임 버전용인지."""
    supported = current.get("game_versions", [])
    target = _release_key(game_version)
    if target is None or game_version in supported:
        return False
    return any(key > target for v in supported if (key := _release_key(v)))


def _runs_on(version: dict, loader: str, game_version: str) -> bool:
    return loader in version.get("loaders", []) and game_version in version.get("game_versions", [])


def _is_older(version: dict, than: dict) -> bool:
    return version.get("date_published", "") < than.get("date_published", "")


def _find_prerelease_only(mods: list[LocalMod], loader: str, game_version: str, include_prerelease: bool) -> None:
    """정식 버전이 없는 모드 중 Alpha / Beta는 있는 것을 표시 (해당 모드가 있을 때만 한 번 더 조회)."""
    missing = [m for m in mods if m.current and not m.latest]
    if missing and not include_prerelease:
        found = _find_latest(missing, loader, game_version, True)
        for m in missing:
            m.prerelease_only = m.sha1 in found


_remote_info: dict[str, ModInfo | None] = {}  # 파일 sha1 -> 정보 (다시 확인할 때 또 받지 않도록)


def _read_remote_info(version: dict) -> ModInfo | None:
    if not (file := primary_file(version)):
        return None
    sha1 = file["hashes"]["sha1"]
    if sha1 not in _remote_info:
        try:
            _remote_info[sha1] = read_mod_info(api.RemoteFile(file["url"], file["size"]))
        except ModrinthError:  # 인터넷 문제일 수 있으므로 기억하지 않고 다음에 다시 시도
            return None
    return _remote_info[sha1]


def fetch_infos(versions: list[dict]) -> dict[str, ModInfo | None]:
    """아직 받지 않은 버전들의 파일에서 버전 조건만 읽습니다. 버전 id -> 정보 (못 읽으면 None = 알 수 없음)"""
    unique = {v["id"]: v for v in versions}
    with ThreadPoolExecutor(max_workers=12) as pool:
        return dict(zip(unique, pool.map(_read_remote_info, unique.values())))


def fetch_latest_info(mods: list[LocalMod]) -> None:
    """바꿀 버전이 있는 모드의 새 파일 정보를 채웁니다."""
    targets = [m for m in mods if m.status in (Status.OUTDATED, Status.CHANGE)]
    infos = fetch_infos([m.latest for m in targets])
    for m in targets:
        m.latest_info = infos[m.latest["id"]]


def fetch_projects(mods: list[LocalMod]) -> dict[str, dict]:
    """설치된 모드와 그 의존 모드들의 프로젝트 정보. project_id -> project"""
    ids = {m.project_id for m in mods if m.project_id}
    ids |= {d.project_id for m in mods for d in m.dependencies}
    projects = api.get_projects(sorted(ids)) if ids else {}
    for m in mods:
        m.project = projects.get(m.project_id) if m.project_id else None
    return projects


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
# 설치 / 업데이트 / 삭제
# --------------------------------------------------------------------------- #
def _primary_target(version: dict | None, folder: Path) -> tuple[dict, Path]:
    file = primary_file(version)
    if not file:
        raise ModrinthError("다운로드할 파일이 없습니다.")
    name = file["filename"]
    if any(c in name for c in '/\\:'):  # 모드 폴더 밖에 저장되지 않도록
        raise ModrinthError(f"파일 이름이 올바르지 않습니다: {name}")
    return file, folder / name


def _download_part(file: dict, target: Path, progress_cb: ByteProgress | None) -> Path:
    """.part 로 받아서 해시 검증 (마인크래프트는 .jar만 로드하므로 안전)."""
    if not target.parent.is_dir():
        raise ModrinthError("모드 폴더를 찾을 수 없습니다.")
    tmp = target.with_name(target.name + ".part")
    api.download_file(file["url"], tmp, file["hashes"], progress_cb)
    return tmp


def install_version(version: dict, folder: Path,
                    progress_cb: ByteProgress | None = None) -> Path:
    """새 모드 설치."""
    file, target = _primary_target(version, folder)
    if target.exists():
        raise ModrinthError(f"같은 이름의 파일이 이미 있습니다: {target.name}")
    _download_part(file, target, progress_cb).replace(target)
    return target


def apply_update(mod: LocalMod, backup_dir: Path | None,
                 progress_cb: ByteProgress | None = None) -> Path:
    """설치된 모드를 mod.latest로 교체."""
    file, target = _primary_target(mod.latest, mod.path.parent)
    if target.exists() and target.resolve() != mod.path.resolve():
        raise ModrinthError(f"같은 이름의 파일이 이미 있습니다: {target.name}")
    tmp = _download_part(file, target, progress_cb)
    try:
        replace_mods([mod], tmp, target, backup_dir)
    finally:
        tmp.unlink(missing_ok=True)
    return target


def replace_mods(old: list[LocalMod], tmp: Path, target: Path, backup_dir: Path | None) -> None:
    """기존 파일을 치우고 받아 둔 새 파일(tmp)을 넣습니다. 도중에 실패하면 기존 파일을 제자리로 되돌립니다."""
    moved: list[tuple[Path, Path]] = []  # (원래 위치, 옮긴 위치)
    try:
        with _file_errors():
            for m in old:
                if backup_dir:
                    moved.append((m.path, _move_to_backup(m.path, backup_dir)))
                else:  # 새 파일을 넣을 때까지는 지우지 않고 이름만 바꿔 둠
                    moved.append((m.path, m.path.replace(m.path.with_name(m.path.name + ".mod-manager-old"))))
            tmp.replace(target)
    except ModrinthError:
        for path, aside in reversed(moved):
            aside.replace(path)
        if backup_dir:
            _remove_if_empty(backup_dir)
        raise
    if not backup_dir:
        for _, aside in moved:
            with suppress(OSError):  # 교체는 끝났으므로 실패로 알리지 않음
                aside.unlink()


def remove_mod(mod: LocalMod, backup_dir: Path | None) -> None:
    """백업 폴더로 옮기거나(backup_dir 지정 시) 삭제."""
    with _file_errors():
        if backup_dir:
            _move_to_backup(mod.path, backup_dir)
        else:
            mod.path.unlink()


@contextmanager
def _file_errors() -> Iterator[None]:
    """모드 파일을 옮기거나 지울 때의 오류를 안내 문구로 바꿈."""
    try:
        yield
    except FileNotFoundError as e:
        raise ModrinthError("파일을 찾을 수 없습니다. 이미 삭제되었거나 이름이 바뀌었습니다.") from e
    except OSError as e:
        raise ModrinthError("파일을 옮기거나 지우지 못했습니다. 게임이 실행 중이면 종료하고 다시 시도하세요. "
                            f"({e.strerror or e})") from e


def _remove_if_empty(folder: Path) -> None:
    if folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()


def _move_to_backup(path: Path, backup_dir: Path) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    dest = backup_dir / path.name
    n = 1
    while dest.exists():
        dest = backup_dir / f"{path.stem} ({n}){path.suffix}"
        n += 1
    try:
        path.rename(dest)  # 같은 드라이브 안이라 이름만 바뀜. 사용 중인 파일이면 복사본을 남기지 않고 실패
    except OSError:
        _remove_if_empty(backup_dir)  # 아무것도 옮기지 못했으면 빈 백업 폴더를 남기지 않음
        raise
    return dest
