"""UI가 멈추지 않도록 네트워크 / 파일 작업을 돌리는 QThread들."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import partial
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QThread, Signal

from . import modrinth_api as api
from . import mods as mod_ops
from .dependencies import resolve_dependencies
from .modpack import ImportItem, install_item
from .modrinth_api import ByteProgress
from .mods import LocalMod
from .resolver import Resolver, load_infos


class TaskWorker(QThread):
    """진행률이 없는 작업 하나."""
    done = Signal(object)  # 작업의 반환값
    failed = Signal(str)

    def __init__(self, job: Callable[[], object]):
        super().__init__()
        self.job = job

    def run(self):
        try:
            self.done.emit(self.job())
        except Exception as e:
            self.failed.emit(str(e))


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
    """폴더 스캔 → Modrinth 식별 → 업데이트 확인 → 의존 관계 → 프로젝트 정보."""
    progress = Signal(int, int, str)  # index, total(0이면 진행률 모름), 메시지
    done = Signal(list, str, object)  # mods, 확인한 게임 버전("" = 감지 실패), projects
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
            projects: dict = {}
            if mods:
                self.progress.emit(0, 0, "Modrinth에서 모드와 최신 버전 확인 중…")
                if gv:
                    mod_ops.identify_and_check(mods, self.loader, gv, self.include_prerelease)
                else:
                    mod_ops.identify(mods)
                    if gv := mod_ops.detect_game_version(self.folder, mods, self.releases):
                        mod_ops.check_updates(mods, self.loader, gv, self.include_prerelease)
                self.progress.emit(0, 0, "의존 관계 확인 중…")
                resolve_dependencies(mods)
                self.progress.emit(0, 0, "모드 정보 불러오는 중…")
                with ThreadPoolExecutor(max_workers=1) as pool:
                    latest_info = pool.submit(mod_ops.fetch_latest_info, mods)
                    projects = mod_ops.fetch_projects(mods)
                    latest_info.result()
            self.done.emit(mods, gv or "", projects)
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


class BatchWorker(QThread):
    """여러 항목을 차례로 처리 (다운로드 진행률 포함). 하나가 실패해도 나머지는 계속합니다."""
    progress = Signal(int, int, str)  # index, total, 모드 이름
    file_progress = Signal(int, int)  # 받은 바이트, 전체 바이트
    done = Signal(int, list)          # 성공 수, [(모드 이름, 오류)]

    def __init__(self, items: list[tuple[str, Callable[[ByteProgress], object]]]):
        super().__init__()
        self.items = items  # [(이름, 작업(진행률 콜백))]

    def run(self):
        ok, errors = 0, []
        for i, (title, job) in enumerate(self.items):
            if self.isInterruptionRequested():
                break
            self.progress.emit(i, len(self.items), title)
            try:
                job(self._on_bytes)
                ok += 1
            except Exception as e:
                errors.append((title, str(e)))
        self.done.emit(ok, errors)

    def _on_bytes(self, received: int, total: int):
        if self.isInterruptionRequested():  # 창을 닫으면 받던 파일도 바로 중단 (.part는 지워짐)
            raise api.ModrinthError("중단했습니다.")
        self.file_progress.emit(received, total)


def update_worker(mods: list[LocalMod], backup_dir: Path | None) -> BatchWorker:
    """선택한 모드를 차례로 다운로드 → 백업 → 교체."""
    return BatchWorker([(m.title, partial(mod_ops.apply_update, m, backup_dir)) for m in mods])


def install_worker(items: list[tuple[str, dict]], folder: Path) -> BatchWorker:
    """새 모드들을 차례로 설치. items = [(이름, Version)]"""
    return BatchWorker([(title, partial(mod_ops.install_version, version, folder))
                        for title, version in items])


def import_worker(items: list[ImportItem], pack_path: Path, folder: Path,
                  backup_dir: Path | None) -> BatchWorker:
    """목록 파일의 모드를 차례로 설치 / 교체."""
    return BatchWorker([(i.title, partial(install_item, i, pack_path, folder, backup_dir)) for i in items])


class SearchWorker(QThread):
    """Modrinth 모드 검색."""
    done = Signal(list, int, int)  # 결과, 전체 개수, offset
    failed = Signal(str)

    def __init__(self, query: str, loader: str, game_version: str, offset: int = 0, limit: int = 20):
        super().__init__()
        self.query, self.loader, self.game_version = query, loader, game_version
        self.offset, self.limit = offset, limit

    def run(self):
        try:
            hits, total = api.search_projects(self.query, self.loader, self.game_version,
                                              self.limit, self.offset)
            self.done.emit(hits, total, self.offset)
        except Exception as e:
            self.failed.emit(str(e))


class ResolveWorker(QThread):
    """검색에서 고른 모드의 설치 계획(설치할 버전 + 의존 모드 트리)."""
    done = Signal(str, object)  # project_id, PlanNode
    failed = Signal(str, str)   # project_id, 오류

    def __init__(self, resolver: Resolver, project_id: str, wanted_id: str | None = None,
                 installed_mod_ids: set[str] = frozenset()):
        super().__init__()
        self.resolver, self.project_id, self.wanted_id = resolver, project_id, wanted_id
        self.installed_mod_ids = installed_mod_ids

    def run(self):
        try:
            root = self.resolver.resolve(self.project_id, self.wanted_id)
            load_infos(root, self.installed_mod_ids)
            self.done.emit(self.project_id, root)
        except Exception as e:
            self.failed.emit(self.project_id, str(e))
