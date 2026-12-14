"""UI가 멈추지 않도록 네트워크 / 파일 작업을 돌리는 QThread들."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from . import modrinth_api as api
from . import mods as mod_ops
from .mods import LocalMod


class TagsWorker(QThread):
    """마인크래프트 릴리스 버전 목록."""
    done = Signal(list)
    failed = Signal(str)

    def run(self):
        try:
            self.done.emit(api.get_release_versions())
        except Exception as e:
            self.failed.emit(str(e))


class ScanWorker(QThread):
    """폴더 스캔 → Modrinth 식별 → 업데이트 확인 → 프로젝트 정보."""
    progress = Signal(int, int, str)  # index, total(0이면 진행률 모름), 메시지
    done = Signal(list, str)          # mods, 확인한 게임 버전("" = 감지 실패)
    failed = Signal(str)

    def __init__(self, folder: Path, loader: str, game_version: str | None,
                 releases: list[str], include_prerelease: bool):
        super().__init__()
        self.folder = folder
        self.loader = loader
        self.game_version = game_version
        self.releases = releases
        self.include_prerelease = include_prerelease

    def run(self):
        try:
            mods = mod_ops.scan_folder(
                self.folder, lambda i, n, name: self.progress.emit(i, n, f"파일 확인 중… {name}"))
            gv = self.game_version
            if mods:
                self.progress.emit(0, 0, "Modrinth에서 모드 식별 중…")
                mod_ops.identify(mods)
                gv = gv or mod_ops.detect_game_version(self.folder, mods, self.releases)
                if gv:
                    self.progress.emit(0, 0, "최신 버전 확인 중…")
                    mod_ops.check_updates(mods, self.loader, gv, self.include_prerelease)
                self.progress.emit(0, 0, "모드 정보 불러오는 중…")
                mod_ops.fetch_projects(mods)
            self.done.emit(mods, gv or "")
        except Exception as e:
            self.failed.emit(str(e))


class IconWorker(QThread):
    """프로젝트 아이콘을 병렬로 받기. 실패한 아이콘은 조용히 건너뜁니다."""
    icon_ready = Signal(str, object)  # project_id, bytes

    def __init__(self, urls: dict[str, str]):
        super().__init__()
        self.urls = urls

    @staticmethod
    def _fetch(url: str) -> bytes | None:
        try:
            return api.fetch_bytes(url)
        except api.ModrinthError:
            return None

    def run(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = {pool.submit(self._fetch, url): pid for pid, url in self.urls.items()}
            for fut in as_completed(futures):
                if self.isInterruptionRequested():
                    pool.shutdown(wait=False, cancel_futures=True)
                    return
                if data := fut.result():
                    self.icon_ready.emit(futures[fut], data)


class UpdateWorker(QThread):
    """선택한 모드를 차례로 다운로드 → 백업 → 교체."""
    progress = Signal(int, int, str)  # index, total, 모드 이름
    file_progress = Signal(int, int)  # 받은 바이트, 전체 바이트
    done = Signal(int, list)          # 성공 수, [(모드 이름, 오류)]

    def __init__(self, mods: list[LocalMod], backup_dir: Path | None):
        super().__init__()
        self.mods = mods
        self.backup_dir = backup_dir

    def run(self):
        ok, errors = 0, []
        for i, mod in enumerate(self.mods):
            if self.isInterruptionRequested():
                break
            self.progress.emit(i, len(self.mods), mod.title)
            try:
                mod_ops.apply_update(mod, self.backup_dir, self.file_progress.emit)
                ok += 1
            except Exception as e:
                errors.append((mod.title, str(e)))
        self.done.emit(ok, errors)
