"""모드 .jar 안의 fabric.mod.json 읽기. 내려받지 않은 파일은 필요한 부분만 받아서 읽습니다 (Qt 비의존)."""
from __future__ import annotations

import json
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

from .modrinth_api import ModrinthError, RemoteFile, primary_file


@dataclass(frozen=True)
class ModInfo:
    """.jar 안 fabric.mod.json에서 읽은 정보. 게임(Fabric)은 이 값으로 모드와 버전을 구분합니다."""
    id: str
    version: str = ""
    provides: tuple[str, ...] = ()  # 이 모드가 대신할 수 있는 다른 id
    depends: dict[str, list[str]] = field(default_factory=dict)  # id -> 필요한 버전 조건 (하나만 만족하면 됨)
    breaks: dict[str, list[str]] = field(default_factory=dict)   # id -> 함께 쓸 수 없는 버전 조건
    environment: str = "*"  # 불러올 곳: "client" | "server" | "*"(어디서나)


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
                       _conditions(data.get("depends")), _conditions(data.get("breaks")),
                       str(data.get("environment", "*")))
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


_remote_info: dict[str, ModInfo | None] = {}  # 파일 sha1 -> 정보 (다시 확인할 때 또 받지 않도록)


def _read_remote_info(version: dict) -> ModInfo | None:
    if not (file := primary_file(version)):
        return None
    sha1 = file["hashes"]["sha1"]
    if sha1 not in _remote_info:
        try:
            _remote_info[sha1] = read_mod_info(RemoteFile(file["url"], file["size"]))
        except ModrinthError:  # 인터넷 문제일 수 있으므로 기억하지 않고 다음에 다시 시도
            return None
    return _remote_info[sha1]


def fetch_infos(versions: list[dict]) -> dict[str, ModInfo | None]:
    """아직 받지 않은 버전들의 파일에서 버전 조건만 읽습니다. 버전 id -> 정보 (못 읽으면 None = 알 수 없음)"""
    unique = {v["id"]: v for v in versions}
    with ThreadPoolExecutor(max_workers=12) as pool:
        return dict(zip(unique, pool.map(_read_remote_info, unique.values())))
