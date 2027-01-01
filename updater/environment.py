"""모드의 환경 표시: 클라이언트와 서버 중 어디에 설치해야 하는지 (Qt 비의존).

Modrinth의 environment 값을 씁니다. 뜻: https://modrinth.com/news/article/new-environments/
프로젝트에는 모든 버전의 값이 섞여 있어, 버전을 알면 버전의 값이 더 정확합니다.
"""
from __future__ import annotations

from dataclasses import dataclass

from .jar_info import ModInfo


@dataclass(frozen=True)
class Environment:
    label: str
    tip: str


CLIENT, SERVER, BOTH, EITHER = "클라이언트", "서버", "양쪽 필수", "양쪽 선택"
UNKNOWN = Environment("—", "환경 정보가 없습니다.")
ENVIRONMENTS = {
    "client_only": Environment(CLIENT, "클라이언트(내 컴퓨터)에만 설치하면 됩니다."),
    "client_only_server_optional": Environment(
        CLIENT, "클라이언트(내 컴퓨터)에 설치합니다.\n서버에도 설치하면 더 많은 기능을 쓸 수 있습니다."),
    "server_only": Environment(
        SERVER, "서버에만 설치하면 됩니다. 접속하는 사람은 설치하지 않아도 됩니다.\n"
                "싱글플레이에서 쓰려면 내 컴퓨터에 설치하세요."),
    "server_only_client_optional": Environment(
        SERVER, "서버에 설치합니다. 접속하는 사람도 설치하면 더 많은 기능을 쓸 수 있습니다.\n"
                "싱글플레이에서 쓰려면 내 컴퓨터에 설치하세요."),
    "dedicated_server_only": Environment(SERVER, "서버에만 설치하면 됩니다. 싱글플레이에서는 작동하지 않습니다."),
    "singleplayer_only": Environment("싱글플레이", "싱글플레이에서만 작동합니다."),
    "client_and_server": Environment(BOTH, "서버와 접속하는 사람 모두 설치해야 합니다."),
    "client_or_server": Environment(EITHER, "서버와 클라이언트 중 한쪽에만 설치하면 됩니다."),
    "client_or_server_prefers_both": Environment(
        EITHER, "서버와 클라이언트 중 한쪽에만 설치해도 작동합니다.\n양쪽에 모두 설치하면 모든 기능을 쓸 수 있습니다."),
}
# fabric.mod.json의 environment. 어디서나 불러온다는 뜻인 "*"로는 어디에 설치해야 하는지 알 수 없음
JAR_ENVIRONMENTS = {"client": "client_only", "server": "dedicated_server_only"}


def version_environment(version: dict | None, info: ModInfo | None = None) -> Environment:
    """이 버전의 환경. Modrinth에 정보가 없으면 .jar에 적힌 값(info)으로 판단합니다."""
    if env := ENVIRONMENTS.get((version or {}).get("environment")):
        return env
    return ENVIRONMENTS.get(JAR_ENVIRONMENTS.get(info.environment) if info else None, UNKNOWN)


def project_environment(project: dict | None) -> Environment:
    """설치할 버전을 아직 모를 때: 프로젝트(또는 검색 결과)의 모든 버전 기준."""
    found = [ENVIRONMENTS[e] for e in (project or {}).get("environment") or [] if e in ENVIRONMENTS]
    labels = list(dict.fromkeys(e.label for e in found))
    if not found:
        return UNKNOWN
    if len(found) == 1:
        return found[0]
    if len(labels) == 1:
        return Environment(labels[0], "자세한 환경은 버전에 따라 다릅니다.")
    return Environment("버전별 다름", f"버전에 따라 환경이 다릅니다: {', '.join(labels)}")
