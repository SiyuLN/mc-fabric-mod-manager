"""앱 전역 상수와 경로 규칙 (Qt 비의존)."""
from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path

APP_TITLE = "MC Fabric Mod Manager"
APP_VERSION = "2.1"  # 새 버전을 배포할 때 태그(v2.1)와 맞춰 바꿀 것
APP_SUBTITLE = "Modrinth에서 Fabric 모드를 검색·설치하고, 업데이트와 의존 모드까지 한곳에서 관리합니다."

LOADER = "fabric"        # 로더 고정
DEFAULT_THEME = "light"  # 처음 실행할 때의 테마

# PyInstaller exe로 실행되면 번들 파일은 sys._MEIPASS 아래에 풀립니다.
_BASE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
ASSETS_DIR = _BASE_DIR / "assets"


def default_mods_folder() -> Path:
    """%APPDATA%\\.minecraft\\mods — 실행하는 사용자 계정 기준으로 정해집니다."""
    appdata = os.environ.get("APPDATA")
    return (Path(appdata) if appdata else Path.home()) / ".minecraft" / "mods"


def new_backup_dir(mods_folder: Path) -> Path:
    """모드 폴더 안의 'backup 날짜-시간' 폴더. Fabric은 하위 폴더의 jar를 로드하지 않습니다."""
    return mods_folder / f"backup {datetime.now():%Y%m%d-%H%M%S}"
