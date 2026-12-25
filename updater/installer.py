"""모드 파일 설치 / 업데이트 / 삭제와 백업 (Qt 비의존)."""
from __future__ import annotations

from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Iterator

from .modrinth_api import ByteProgress, ModrinthError, download_file, primary_file
from .mods import LocalMod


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
    download_file(file["url"], tmp, file["hashes"], progress_cb)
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
