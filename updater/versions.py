"""fabric.mod.json의 버전 조건(">=0.5 <0.6", "0.8.x" 등) 해석 (Qt 비의존).

Fabric Loader의 SemanticVersionImpl / VersionPredicateParser와 같은 규칙을 따릅니다.
해석할 수 없는 버전이나 조건은 None(알 수 없음)으로 두어, 멀쩡한 모드를 충돌로 표시하지 않게 합니다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from itertools import zip_longest

OPERATORS = (">=", "<=", ">", "<", "=", "~", "^")
MAX_INT = 2 ** 31 - 1
_PRERELEASE = re.compile(r"|[-0-9A-Za-z]+(\.[-0-9A-Za-z]+)*")
_NUMBER = re.compile(r"0|[1-9][0-9]*")


@dataclass(frozen=True)
class Version:
    parts: tuple[int, ...]
    prerelease: str | None = None  # "" = 그 버전의 어떤 시험판보다도 낮음 ("1.4-")

    def part(self, i: int) -> int:
        return self.parts[i] if i < len(self.parts) else 0

    def __str__(self) -> str:
        return ".".join(map(str, self.parts)) + (f"-{self.prerelease}" if self.prerelease else "")


@lru_cache(maxsize=4096)  # 같은 조건을 여러 번 비교하므로
def parse_version(text: str) -> Version | None:
    text = text.partition("+")[0]  # 빌드 정보는 비교하지 않음
    core, dash, prerelease = text.partition("-")
    parts = core.split(".")
    if not all(re.fullmatch(r"[0-9]+", p) and int(p) <= MAX_INT for p in parts):
        return None
    if dash and not _PRERELEASE.fullmatch(prerelease):
        return None
    return Version(tuple(map(int, parts)), prerelease if dash else None)


def compare(a: Version, b: Version) -> int:
    """a가 낮으면 음수, 같으면 0, 높으면 양수."""
    for x, y in zip_longest(a.parts, b.parts, fillvalue=0):
        if x != y:
            return x - y
    if a.prerelease is None or b.prerelease is None:  # 시험판은 정식 버전보다 낮음
        return (a.prerelease is None) - (b.prerelease is None)
    return _compare_prerelease(a.prerelease, b.prerelease)


def _compare_prerelease(a: str, b: str) -> int:
    xs, ys = ([p for p in s.split(".") if p] for s in (a, b))
    for x, y in zip(xs, ys):
        x_num, y_num = bool(_NUMBER.fullmatch(x)), bool(_NUMBER.fullmatch(y))
        if x_num != y_num:  # 숫자는 글자보다 낮음
            return -1 if x_num else 1
        if x_num and int(x) != int(y):
            return int(x) - int(y)
        if x != y:
            return -1 if x < y else 1
    return len(xs) - len(ys)


Term = tuple[str, Version]  # (연산자, 버전)


def _parse_term(text: str) -> list[Term] | None:
    op = next((o for o in OPERATORS if text.startswith(o)), "")
    body = text[len(op):]
    parts = body.partition("+")[0].split(".")
    wild = next((i for i, p in enumerate(parts) if p in ("x", "X", "*")), None)
    if wild is None:
        version = parse_version(body)
        return [(op or "=", version)] if version else None
    # 0.8.x → ~0.8-,  2.x → ^2-,  1.2.3.x → >=1.2.3- <1.2.4-
    base = parse_version(".".join(parts[:wild]) + "-") if wild else None
    if op not in ("", "=") or not base or any(p not in ("x", "X", "*") for p in parts[wild:]):
        return None
    if wild <= 2:
        return [("^" if wild == 1 else "~", base)]
    return [(">=", base), ("<", Version((*base.parts[:-1], base.parts[-1] + 1), ""))]


@lru_cache(maxsize=4096)
def parse_condition(text: str) -> list[Term] | None:
    """공백으로 나뉜 조건들 (모두 만족해야 함). 빈 목록 = 아무 버전이나."""
    terms: list[Term] = []
    for word in text.split():
        if word == "*":
            continue
        if (parsed := _parse_term(word)) is None:
            return None
        terms += parsed
    return terms


def _test(version: Version, op: str, ref: Version) -> bool:
    c = compare(version, ref)
    if op in ("~", "^"):
        same = version.part(0) == ref.part(0) and (op == "^" or version.part(1) == ref.part(1))
        return c >= 0 and same
    return {">=": c >= 0, "<=": c <= 0, ">": c > 0, "<": c < 0, "=": c == 0}[op]


def matches(version: str, conditions: list[str]) -> bool | None:
    """version이 conditions 중 하나라도 만족하는지. 판단할 수 없으면 None."""
    parsed = [parse_condition(c) for c in conditions]
    if any(terms == [] for terms in parsed):
        return True
    if (v := parse_version(version)) is None:
        return None
    if any(terms is not None and all(_test(v, *t) for t in terms) for terms in parsed):
        return True
    return None if None in parsed or not parsed else False


_WORDS = {">=": "{} 이상", "<=": "{} 이하", ">": "{} 초과", "<": "{} 미만", "=": "{}"}


def _describe_term(op: str, v: Version) -> str:
    if op not in ("~", "^"):
        return _WORDS[op].format(v)
    if v.prerelease == "" and len(v.parts) == (1 if op == "^" else 2):
        return f"{v}.x"
    end = f"{v.part(0) + 1}" if op == "^" else f"{v.part(0)}.{v.part(1) + 1}"
    return f"{v} 이상 {end} 미만"


def describe(conditions: list[str]) -> str:
    """사람이 읽기 쉬운 조건: "0.5 이상 0.6 미만". 아무 버전이나 되면 ""."""
    parsed = [parse_condition(c) or [] for c in conditions]
    if not all(parsed):
        return ""
    return " 또는 ".join(" ".join(_describe_term(*t) for t in terms) for terms in parsed)
