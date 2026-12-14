"""다음 실행 때도 유지되는 사용자 설정 (QSettings 래퍼)."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSettings

from .config import DEFAULT_THEME, default_mods_folder


class AppSettings:
    def __init__(self):
        self._s = QSettings("MinecraftModUpdater", "MinecraftModUpdater")

    @property
    def folder(self) -> Path:
        return Path(self._s.value("folder", str(default_mods_folder())))

    @folder.setter
    def folder(self, value: Path) -> None:
        self._s.setValue("folder", str(value))

    @property
    def backup(self) -> bool:
        return self._s.value("backup", True, type=bool)

    @backup.setter
    def backup(self, value: bool) -> None:
        self._s.setValue("backup", value)

    @property
    def theme(self) -> str:
        return self._s.value("theme", DEFAULT_THEME)

    @theme.setter
    def theme(self, value: str) -> None:
        self._s.setValue("theme", value)
