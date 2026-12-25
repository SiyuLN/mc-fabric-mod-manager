"""모드 목록 파일(.mrpack, Modrinth 모드팩 형식) 내보내기 / 가져오기 (Qt 비의존).

형식: https://support.modrinth.com/en/articles/8802351-modrinth-modpack-format-mrpack
.mrpack은 zip이며, modrinth.index.json에 모드 파일의 주소와 해시가 들어 있습니다.
가져오기는 mods 폴더의 .jar만 다루고 설정 파일 등은 건너뜁니다.
"""
from __future__ import annotations

import hashlib
import json
import zipfile
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from urllib.parse import urlsplit

from . import modrinth_api as api
from .dependencies import DependencyIndex, VersionIssue
from .modrinth_api import ByteProgress, ModrinthError
from .mods import LocalMod, ModInfo, fetch_infos, read_mod_info, replace_mods, scan_folder, sha1_of

INDEX_NAME = "modrinth.index.json"
LOADER_KEY = "fabric-loader"
OTHER_LOADERS = {"forge": "Forge", "neoforge": "NeoForge", "quilt-loader": "Quilt"}
# 형식 문서가 허용하는 다운로드 주소. 남이 만든 파일이 엉뚱한 곳에서 받게 하지 못하도록 이 외에는 거부
ALLOWED_HOSTS = {"cdn.modrinth.com", "github.com", "raw.githubusercontent.com", "gitlab.com"}
MAX_INDEX_SIZE = 16 * 1024 * 1024
MAX_JAR_SIZE = 512 * 1024 * 1024
OVERRIDE_DIRS = ("overrides", "client-overrides")  # 뒤의 것이 우선


# --------------------------------------------------------------------------- #
# 내보내기
# --------------------------------------------------------------------------- #
def installed_file(mod: LocalMod) -> dict | None:
    """설치된 .jar와 똑같은 Modrinth 파일 정보 (없으면 미등록 취급)."""
    files = mod.current.get("files", []) if mod.current else []
    return next((f for f in files if f["hashes"].get("sha1") == mod.sha1), None)


def supports(mod: LocalMod, game_version: str) -> bool:
    return bool(mod.current) and game_version in mod.current.get("game_versions", [])


def suggest_game_version(mods: list[LocalMod], checked: str, releases: list[str]) -> str:
    """가장 많은 모드가 지원하는 게임 버전. 동률이면 확인한 버전, 그다음 최신 버전."""
    candidates = [v for v in ([checked] if checked else []) + releases]
    return max(candidates, key=lambda v: sum(supports(m, v) for m in mods), default="")


def export_pack(dest: Path, name: str, game_version: str, mods: list[LocalMod],
                include_unregistered: bool) -> Path:
    loader_version = api.get_fabric_loader_version(game_version)
    files, embedded = [], []
    for m in mods:
        if f := installed_file(m):
            files.append({
                "path": f"mods/{m.path.name}",
                "hashes": {"sha1": f["hashes"]["sha1"], "sha512": f["hashes"]["sha512"]},
                "downloads": [f["url"]],
                "fileSize": f["size"],
            })
        elif include_unregistered:
            embedded.append(m.path)
    index = {
        "formatVersion": 1, "game": "minecraft", "versionId": "1.0.0", "name": name, "files": files,
        "dependencies": {"minecraft": game_version, LOADER_KEY: loader_version},
    }
    tmp = dest.with_name(dest.name + ".part")
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(INDEX_NAME, json.dumps(index, ensure_ascii=False, indent=2))
            for path in embedded:
                z.write(path, f"overrides/mods/{path.name}")
        tmp.replace(dest)
    except OSError as e:
        tmp.unlink(missing_ok=True)
        raise ModrinthError(f"파일을 저장하지 못했습니다. ({e.strerror or e})") from e
    return dest


# --------------------------------------------------------------------------- #
# 읽기
# --------------------------------------------------------------------------- #
@dataclass
class PackFile:
    """목록 파일에 든 모드 하나. member가 있으면 내려받지 않고 목록 파일 안에서 꺼냄."""
    filename: str
    sha1: str
    sha512: str = ""
    urls: list[str] = field(default_factory=list)
    member: str | None = None
    info: ModInfo | None = None  # 목록 파일 안에 든 .jar의 정보


@dataclass
class ModPack:
    path: Path
    name: str
    game_version: str
    files: list[PackFile]
    skipped: int = 0  # 모드가 아니어서 가져오지 않는 항목 수 (설정 파일, 리소스팩 등)


def _jar_name(path: str) -> str | None:
    """'mods/이름.jar'이면 파일 이름. 다른 폴더나 상위 폴더(..)로 나가는 경로는 None."""
    folder, sep, name = path.partition("/")
    bad = any(c in '<>:"/\\|?*' or ord(c) < 32 for c in name)
    return name if sep and folder == "mods" and not bad and name.lower().endswith(".jar") else None


def _allowed_url(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.hostname in ALLOWED_HOSTS


def read_pack(path: Path) -> ModPack:
    try:
        with zipfile.ZipFile(path) as z:
            return _read_pack(path, z)
    except (OSError, zipfile.BadZipFile, KeyError, ValueError, TypeError, AttributeError,
            RuntimeError, NotImplementedError) as e:
        raise ModrinthError("모드 목록 파일(.mrpack)이 아니거나 파일이 손상되었습니다.") from e


def _read_pack(path: Path, z: zipfile.ZipFile) -> ModPack:
    if z.getinfo(INDEX_NAME).file_size > MAX_INDEX_SIZE:
        raise ValueError("index too large")
    index = json.loads(z.read(INDEX_NAME))
    if index["formatVersion"] != 1 or index["game"] != "minecraft":
        raise ModrinthError("지원하지 않는 형식의 모드 목록 파일입니다.")
    deps = index["dependencies"]
    if LOADER_KEY not in deps:
        other = next((label for key, label in OTHER_LOADERS.items() if key in deps), "다른 로더")
        raise ModrinthError(f"Fabric용 모드 목록이 아닙니다 ({other}용).")

    files: dict[str, PackFile] = {}  # 소문자 파일 이름 -> 파일 (Windows는 대소문자를 구분하지 않음)
    skipped = 0
    for f in index["files"]:
        if (f.get("env") or {}).get("client") == "unsupported":  # 서버 전용
            skipped += 1
            continue
        if not (name := _jar_name(f["path"])):
            skipped += 1
            continue
        urls = [u for u in f["downloads"] if _allowed_url(u)]
        if not urls:
            raise ModrinthError(f"허용되지 않은 다운로드 주소가 들어 있습니다: {name}")
        files[name.lower()] = PackFile(name, f["hashes"]["sha1"].lower(), f["hashes"]["sha512"].lower(), urls)

    for folder in OVERRIDE_DIRS:
        for info in z.infolist():
            if info.is_dir() or not info.filename.startswith(folder + "/"):
                continue
            if not (name := _jar_name(info.filename[len(folder) + 1:])):
                skipped += 1
                continue
            if info.file_size > MAX_JAR_SIZE:
                raise ModrinthError(f"파일이 너무 큽니다: {name}")
            with z.open(info) as src:
                sha1 = hashlib.file_digest(src, "sha1").hexdigest()
                src.seek(0)
                files[name.lower()] = PackFile(name, sha1, member=info.filename, info=read_mod_info(src))
    return ModPack(path, str(index["name"]), str(deps["minecraft"]), list(files.values()), skipped)


# --------------------------------------------------------------------------- #
# 가져오기 계획
# --------------------------------------------------------------------------- #
@dataclass
class ImportItem:
    file: PackFile
    version: dict | None = None   # Modrinth에 등록된 파일이면 그 Version
    project: dict | None = None
    installed: bool = False       # 똑같은 파일이 이미 있음
    replaces: list[LocalMod] = field(default_factory=list)  # 같은 모드의 다른 버전 / 같은 이름의 파일
    info: ModInfo | None = None   # 설치할 파일의 fabric.mod.json (None = 알 수 없음)

    @property
    def title(self) -> str:
        return self.project["title"] if self.project else Path(self.file.filename).stem

    @property
    def version_number(self) -> str:
        return self.version["version_number"] if self.version else ""


@dataclass
class ImportPlan:
    pack: ModPack
    items: list[ImportItem]
    others: list[LocalMod]        # 목록에 없는, 폴더에 이미 있던 모드 (그대로 둠)
    folder: Path
    local: list[LocalMod]         # 폴더에 있던 모든 모드

    @cached_property
    def _index(self) -> DependencyIndex:
        return DependencyIndex(self.local, {})

    def issues(self, chosen: list[ImportItem]) -> list[VersionIssue]:
        """chosen을 설치(교체)하면 새로 생기는 버전 문제."""
        added = [LocalMod(self.folder / i.file.filename, i.file.sha1, current=i.version, project=i.project,
                          info=i.info, latest_info=i.info) for i in chosen]
        return self._index.issues_if_added(added, {m.path for i in chosen for m in i.replaces})

    @property
    def mismatched(self) -> list[LocalMod]:
        """그대로 두는 모드 중 목록의 게임 버전을 지원하지 않는 것."""
        return [m for m in self.others if m.current and not supports(m, self.pack.game_version)]


def plan_import(path: Path, folder: Path) -> ImportPlan:
    """목록 파일과 폴더의 모드를 비교해 무엇을 설치 / 교체할지 정합니다. (폴더는 바꾸지 않음)"""
    pack = read_pack(path)
    local = scan_folder(folder) if folder.is_dir() else []
    pack_hashes = {f.sha1 for f in pack.files}
    versions = api.get_versions_by_hashes(sorted(pack_hashes | {m.sha1 for m in local}))
    ids = {v["project_id"] for v in versions.values()}
    projects = api.get_projects(sorted(ids)) if ids else {}
    for m in local:
        m.current = versions.get(m.sha1)
        m.project = projects.get(m.project_id) if m.project_id else None

    local_hashes = {m.sha1 for m in local}
    rest = [m for m in local if m.sha1 not in pack_hashes]
    items = []
    for f in pack.files:
        version = versions.get(f.sha1)
        pid = version["project_id"] if version else None
        item = ImportItem(f, version, projects.get(pid) if pid else None, f.sha1 in local_hashes)
        if not item.installed:
            item.replaces = [m for m in rest if (pid and m.project_id == pid)
                             or m.path.name.lower() == f.filename.lower()]
        items.append(item)
    _load_infos(items)
    _match_by_mod_id(items, rest)
    replaced = {m.path for i in items for m in i.replaces}
    items.sort(key=lambda i: (i.installed, i.title.lower()))
    return ImportPlan(pack, items, [m for m in rest if m.path not in replaced], folder, local)


def _load_infos(items: list[ImportItem]) -> None:
    """설치할 파일의 정보를 채웁니다 (중복과 충돌 확인용)."""
    infos = fetch_infos([i.version for i in items if i.version and not i.installed and not i.file.info])
    for i in items:
        i.info = i.file.info or (infos.get(i.version["id"]) if i.version else None)


def _match_by_mod_id(items: list[ImportItem], rest: list[LocalMod]) -> None:
    """한쪽이라도 Modrinth에 없는 파일이면 .jar에 적힌 id로 같은 모드를 찾습니다. (안 그러면 중복으로 설치됨)"""
    for item in items:
        if item.info and not item.installed:
            item.replaces += [m for m in rest if m.mod_id == item.info.id and m not in item.replaces]


# --------------------------------------------------------------------------- #
# 설치
# --------------------------------------------------------------------------- #
def install_item(item: ImportItem, pack_path: Path, folder: Path, backup_dir: Path | None,
                 progress_cb: ByteProgress | None = None) -> Path:
    """받아서 검증한 뒤, 교체할 기존 파일을 백업(또는 삭제)하고 넣습니다."""
    file = item.file
    folder.mkdir(exist_ok=True)
    target = folder / file.filename
    if target.exists() and all(m.path.name.lower() != target.name.lower() for m in item.replaces):
        raise ModrinthError(f"같은 이름의 파일이 이미 있습니다: {target.name}")
    tmp = target.with_name(target.name + ".part")
    try:
        if file.member:
            _extract(pack_path, file, tmp)
        else:
            _download(file, tmp, progress_cb)
        # 앞에서 설치한 다른 모드가 옛 파일과 같은 이름일 수 있으므로, 내용이 그대로인 옛 파일만 치움
        old = [m for m in item.replaces if m.path.exists() and (m.path == target or sha1_of(m.path) == m.sha1)]
        replace_mods(old, tmp, target, backup_dir)
    except OSError as e:
        raise ModrinthError(f"파일을 저장하지 못했습니다. ({e.strerror or e})") from e
    finally:
        tmp.unlink(missing_ok=True)
    return target


def _download(file: PackFile, tmp: Path, progress_cb: ByteProgress | None) -> None:
    for i, url in enumerate(file.urls):  # 여러 주소가 있으면 되는 것까지 차례로
        try:
            api.download_file(url, tmp, {"sha512": file.sha512}, progress_cb)
            return
        except ModrinthError:
            if i == len(file.urls) - 1:
                raise


def _extract(pack_path: Path, file: PackFile, tmp: Path) -> None:
    """계획을 세운 뒤 목록 파일이 바뀌었을 수 있으므로 해시를 다시 확인."""
    h = hashlib.sha1()
    try:
        with zipfile.ZipFile(pack_path) as z, z.open(file.member) as src, open(tmp, "wb") as out:
            while chunk := src.read(1024 * 1024):
                out.write(chunk)
                h.update(chunk)
    except (KeyError, zipfile.BadZipFile) as e:
        raise ModrinthError("모드 목록 파일을 읽을 수 없습니다.") from e
    if h.hexdigest() != file.sha1:
        raise ModrinthError("모드 목록 파일이 바뀌었습니다. 다시 가져오세요.")
