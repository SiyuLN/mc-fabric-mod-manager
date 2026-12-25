"""Modrinth API v2 HTTP 클라이언트 (Qt 비의존).

참고: https://docs.modrinth.com/api/
"""
from __future__ import annotations

import gzip
import hashlib
import http.client
import io
import json
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Iterator

from .config import APP_VERSION

API_BASE = "https://api.modrinth.com/v2"
# Modrinth는 식별 가능한 User-Agent를 요구합니다. (권장 형식: GitHub 이름/프로젝트 이름/버전)
USER_AGENT = f"SiyuLN/mc-fabric-mod-manager/{APP_VERSION}"
TIMEOUT = 30
HASH_BATCH = 500     # 해시 조회 1회당 최대 개수
PROJECT_BATCH = 100  # /projects?ids= 1회당 최대 개수 (URL 길이 제한)

# 연결 도중 끊겼을 때의 오류: 잠시 뒤 다시 시도하면 대부분 됨
DROPPED = (ssl.SSLEOFError, ssl.SSLZeroReturnError, ConnectionResetError, ConnectionAbortedError)

ByteProgress = Callable[[int, int], None]  # (받은 바이트, 전체 바이트)


class ModrinthError(Exception):
    pass


def _ssl_context() -> ssl.SSLContext:
    """Windows의 Python 기본 인증서 설정으로는 cdn.modrinth.com 검증이 실패할 수 있어
    OS 인증서 저장소(truststore) → certifi → 기본값 순으로 사용."""
    try:
        import truststore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except ImportError:
        pass
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


_opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=_ssl_context()))


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #
def _open(req: urllib.request.Request, timeout: float = TIMEOUT, retries: int = 3):
    """요청 열기 + 429(rate limit) 재시도 + 에러를 ModrinthError로 통일."""
    req.add_header("User-Agent", USER_AGENT)
    for attempt in range(retries + 1):
        try:
            return _opener.open(req, timeout=timeout)
        except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
            wait = _retry_wait(e, attempt)
            if wait is None or attempt == retries:
                raise ModrinthError(_error_text(e, req.full_url)) from e
            time.sleep(wait)


def _retry_wait(e: Exception, attempt: int) -> float | None:
    """다시 시도하기 전에 기다릴 시간(초). 다시 해도 소용없는 오류면 None."""
    if isinstance(e, urllib.error.HTTPError):
        if e.code == 429:
            try:
                wait = int(e.headers.get("X-Ratelimit-Reset") or 5)
            except ValueError:
                wait = 5
            return min(max(wait, 1), 60)
        return 1 + attempt if e.code in (502, 503, 504) else None  # 서버의 일시적인 오류
    # 연결이 잠깐 끊김 (인터넷이 없는 것과는 다름)
    return 1 + attempt if isinstance(getattr(e, "reason", e), DROPPED) else None


def _error_text(e: Exception, url: str) -> str:
    """사용자에게 보여 줄 안내 문구."""
    if isinstance(e, urllib.error.HTTPError):
        if e.code == 410:  # Modrinth가 이 API 버전을 완전히 종료했을 때
            return ("Modrinth API가 바뀌어 이 버전의 프로그램에서는 사용할 수 없습니다. "
                    "새 버전이 있는지 확인하세요.")
        if e.code == 429:
            return "Modrinth에 요청을 너무 많이 보냈습니다. 잠시 후 다시 시도하세요."
        if e.code >= 500:
            return f"서버에 일시적인 문제가 있습니다. 잠시 후 다시 시도하세요. (HTTP {e.code})"
        return f"HTTP {e.code} {e.reason}: {url}"
    if isinstance(e, TimeoutError):
        return "서버가 응답하지 않습니다. 잠시 후 다시 시도하세요."
    return f"서버에 연결하지 못했습니다. 인터넷 연결을 확인하세요.\n({getattr(e, 'reason', e)})"


def _api(method: str, path: str, *, params: dict | None = None, body: dict | None = None):
    url = API_BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = None
    headers = {"Accept": "application/json", "Accept-Encoding": "gzip"}  # 압축해서 받으면 용량이 1/4 정도
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _open(req) as resp:
            raw = resp.read()
            if resp.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            return json.loads(raw)
    except (OSError, EOFError, ValueError, http.client.HTTPException) as e:  # 끊김, 타임아웃, 깨진 응답
        raise ModrinthError(f"서버 응답을 읽지 못했습니다. 잠시 후 다시 시도하세요. ({e})") from e


def _chunks(items: list, size: int) -> Iterator[list]:
    for i in range(0, len(items), size):
        yield items[i:i + size]


# --------------------------------------------------------------------------- #
# 엔드포인트
# --------------------------------------------------------------------------- #
def get_release_versions() -> list[str]:
    """정식 릴리스 마인크래프트 버전 목록 (최신순). GET /tag/game_version"""
    tags = [t for t in _api("GET", "/tag/game_version") if t.get("version_type") == "release"]
    tags.sort(key=lambda t: t.get("date", ""), reverse=True)
    return [t["version"] for t in tags]


def get_versions_by_hashes(hashes: list[str]) -> dict[str, dict]:
    """파일 해시 -> 해당 파일이 속한 Version. POST /version_files"""
    result: dict[str, dict] = {}
    for chunk in _chunks(hashes, HASH_BATCH):
        result.update(_api("POST", "/version_files", body={"hashes": chunk, "algorithm": "sha1"}))
    return result


def get_latest_versions_by_hashes(hashes: list[str], loaders: list[str], game_versions: list[str],
                                  version_types: list[str] | None = None) -> dict[str, dict]:
    """파일 해시 -> 조건에 맞는 최신 Version. POST /version_files/update

    version_types: ["release"], ["release", "beta", "alpha"] 등. None이면 전체.
    """
    result: dict[str, dict] = {}
    for chunk in _chunks(hashes, HASH_BATCH):
        body = {"hashes": chunk, "algorithm": "sha1",
                "loaders": loaders, "game_versions": game_versions}
        if version_types:
            body["version_types"] = version_types
        result.update(_api("POST", "/version_files/update", body=body))
    return result


def get_projects(ids: list[str]) -> dict[str, dict]:
    """프로젝트 id -> 프로젝트 정보(이름, 아이콘 등). GET /projects?ids=[...]"""
    def fetch(chunk: list[str]) -> list[dict]:
        return _api("GET", "/projects", params={"ids": json.dumps(chunk)})

    with ThreadPoolExecutor(max_workers=4) as pool:  # 모드가 많아 나눠 받을 때는 동시에
        return {p["id"]: p for projects in pool.map(fetch, _chunks(ids, PROJECT_BATCH)) for p in projects}


def get_versions(ids: list[str]) -> dict[str, dict]:
    """버전 id -> Version. GET /versions?ids=[...]"""
    result: dict[str, dict] = {}
    for chunk in _chunks(ids, PROJECT_BATCH):
        for v in _api("GET", "/versions", params={"ids": json.dumps(chunk)}):
            result[v["id"]] = v
    return result


def get_project_versions(project_id: str, loaders: list[str], game_versions: list[str]) -> list[dict]:
    """조건에 맞는 프로젝트의 버전 목록. GET /project/{id}/version
    변경 기록은 쓰지 않으므로 빼고 받습니다(API 문서 권장)."""
    return _api("GET", f"/project/{project_id}/version",
                params={"loaders": json.dumps(loaders), "game_versions": json.dumps(game_versions),
                        "include_changelog": "false"})


def search_projects(query: str, loader: str, game_version: str | None,
                    limit: int = 20, offset: int = 0) -> tuple[list[dict], int]:
    """모드 검색. 빈 검색어면 인기 모드. GET /search  -> (결과, 전체 개수)"""
    facets = [["project_type:mod"], [f"categories:{loader}"]]
    if game_version:
        facets.append([f"versions:{game_version}"])
    data = _api("GET", "/search", params={
        "query": query, "facets": json.dumps(facets),
        "limit": limit, "offset": offset, "index": "relevance"})
    return data.get("hits", []), data.get("total_hits", 0)


def get_fabric_loader_version(game_version: str) -> str:
    """게임 버전에 맞는 최신 Fabric 로더 버전 (Fabric 공식 API)."""
    url = f"https://meta.fabricmc.net/v2/versions/loader/{urllib.parse.quote(game_version)}"
    try:
        entries = json.loads(fetch_bytes(url))
        loaders = [e["loader"] for e in entries]  # 최신순
        return next((x for x in loaders if x.get("stable")), loaders[0])["version"]
    except (ModrinthError, ValueError, KeyError, IndexError) as e:
        raise ModrinthError(f"{game_version}용 Fabric 로더 버전을 확인하지 못했습니다.") from e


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


def project_page_url(project: dict) -> str:
    return f"https://modrinth.com/{project.get('project_type', 'mod')}/{project['slug']}"


# --------------------------------------------------------------------------- #
# 다운로드
# --------------------------------------------------------------------------- #
def fetch_bytes(url: str, timeout: float = 15) -> bytes:
    """작은 파일(아이콘 등)을 통째로 받기."""
    try:
        with _open(urllib.request.Request(url), timeout=timeout, retries=0) as resp:
            return resp.read()
    except (OSError, http.client.HTTPException) as e:
        raise ModrinthError(str(e)) from e


class RemoteFile(io.RawIOBase):
    """서버에 있는 파일을 필요한 부분만 받아 읽습니다. (.jar 안의 작은 파일 하나를 볼 때 전체를 받지 않으려고)"""
    TAIL = 64 * 1024   # zip의 파일 목록은 맨 끝에 있으므로 처음에 끝부분을 받음
    BLOCK = 16 * 1024

    def __init__(self, url: str, size: int):
        super().__init__()
        self._url, self._size, self._pos = url, size, 0
        self._parts: list[tuple[int, bytes]] = []  # (시작 위치, 내용)
        self._fetch(max(0, size - self.TAIL), size)

    def _fetch(self, start: int, end: int) -> bytes:
        req = urllib.request.Request(self._url, headers={"Range": f"bytes={start}-{end - 1}"})
        try:
            with _open(req, timeout=8, retries=0) as resp:
                if resp.status != 206:  # 일부만 받기를 지원하지 않으면 전체를 받지 않고 그만둠
                    raise ModrinthError("파일의 일부만 받을 수 없습니다.")
                data = resp.read()
        except (OSError, http.client.HTTPException) as e:
            raise ModrinthError(str(e)) from e
        if len(data) != end - start:
            raise ModrinthError("파일의 일부를 받지 못했습니다.")
        self._parts.append((start, data))
        return data

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        self._pos = max(0, offset + {io.SEEK_SET: 0, io.SEEK_CUR: self._pos, io.SEEK_END: self._size}[whence])
        return self._pos

    def readinto(self, buffer) -> int:
        want = min(len(buffer), self._size - self._pos)
        if want <= 0:
            return 0
        for start, data in self._parts:
            if start <= self._pos < start + len(data):
                break
        else:
            start, data = self._pos, self._fetch(self._pos, min(self._size, self._pos + max(want, self.BLOCK)))
        chunk = data[self._pos - start:][:want]
        buffer[:len(chunk)] = chunk
        self._pos += len(chunk)
        return len(chunk)


def download_file(url: str, dest: Path, hashes: dict[str, str],
                  progress_cb: ByteProgress | None = None) -> None:
    """dest로 내려받고 해시(sha512, 없으면 sha1)를 검증. 실패하면 dest를 지웁니다."""
    algorithm = "sha512" if hashes.get("sha512") else "sha1"
    h = hashlib.new(algorithm)
    try:
        with _open(urllib.request.Request(url)) as resp, open(dest, "wb") as f:
            total = int(resp.headers.get("Content-Length") or 0)
            received = 0
            while chunk := resp.read(64 * 1024):
                f.write(chunk)
                h.update(chunk)
                received += len(chunk)
                if progress_cb:
                    progress_cb(received, total)
    except (OSError, http.client.HTTPException) as e:
        dest.unlink(missing_ok=True)
        raise ModrinthError(f"파일을 다운로드하지 못했습니다. ({getattr(e, 'strerror', None) or e})") from e
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    if h.hexdigest() != hashes.get(algorithm, "").lower():
        dest.unlink(missing_ok=True)
        raise ModrinthError("다운로드한 파일이 손상되었거나 원본과 다릅니다. 다시 시도하세요.")
