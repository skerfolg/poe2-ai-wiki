"""합성 아이템 적법성 검증 — RC4 (절대 못 만드는 아이템 거부).

결정적 대조만 한다(AD-3): 아이템 텍스트의 모드 줄 하나하나를 KB Modifier와
매칭해 ① 존재 ② 수치가 티어 범위 안 ③ ilvl 충족 ④ 베이스에 스폰 가능
⑤ 접사 수(희귀 ≤3/≤3, 마법 ≤1/≤1; 주얼 기본 2/2) ⑥ 같은 group 중복 금지를 검사한다.

매칭 키 = 숫자·범위를 `#`로 치환한 정규화 텍스트 (KB texts와 동일 규칙).
스폰 판정: 베이스 spawn_tags 중 weight>0가 있으면 통과. weight가 전부 0이어도
acquisition에 essence·desecrated 등 비-크래프팅 경로가 있으면 CONDITIONAL
(경로 명시) — C-2 판정(2026-07-30)에서 확립한 "weight 0 ≠ 죽은 모드" 원칙.
단 CONDITIONAL은 "경로 존재"만으로 주지 않는다(#34) — 그 경로가 이 베이스에
적용 가능한지(_route_base_fit)를 반증 가능한 신호(spawn_weights 명시 클래스 키·
applicable_pages·scope)로 함께 판정한다. poe2db:normal은 일반 모드 풀(화폐
크래프팅) 표지이므로 비크래프팅 경로로 치지 않는다.

접사 한도는 판 규칙(knowledge/crafting-rules/board-rules.json)에서 읽는다 —
장비 rare 3/3·magic 1/1, 주얼 rare 기본 2/2. 1.0에서 다섯 번째 주얼 접사는
실제 `+1 Prefix/Suffix Modifier allowed` 공급 모드가 매칭될 때만 열린다.
하드코딩 금지(정본이 진실).
"""

from __future__ import annotations

import contextlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from pok.engine.jewels import RADIUS_LABELS, needs_radius_declaration
from pok.engine.runes import RuneOption, check_rune_rules, needs_rune_declaration, slot_keys
from pok.kb.store import load as store_load

_NUM = re.compile(r"\(\d+(?:\.\d+)?-\d+(?:\.\d+)?\)|\d+(?:\.\d+)?")
_RANGE = re.compile(r"\((\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)\)")
# 선택지 열거 "(A/B/C)" — 고유 주얼 롤 변형 표기 (unique_fixes 규약). 범위 "(a-b)"와 구분됨
_ENUM = re.compile(r"\(([^()]*/[^()]*)\)")
# 크래프팅과 동치인 획득 표지 — 비크래프팅 "경로"가 아니다 (#34).
# poe2db:normal = 일반 모드 풀(화폐 크래프팅으로 붙는 풀)의 poe2db 표지.
_CRAFT_EQUIVALENT = ("crafting-currency", "poe2db:normal")


def special_affix_origin(data: dict[str, Any]) -> str | None:
    """The separately limited origin, not PoB's ``Crafted: true`` editor flag (#173).

    A guaranteed modifier that also naturally spawns is not necessarily crafted.
    Exclusive currency grants and Desecrated records have an unambiguous origin.
    """
    if data.get("affix_type") not in {"prefix", "suffix"}:
        return None
    if "desecrated" in (data.get("origins") or []):
        return "desecrated"
    if data.get("granted_by") and not any(
        float(weight) > 0 for weight in (data.get("spawn_weights") or {}).values()
    ):
        return "crafted"
    return None


def special_affix_limits(rules: dict[str, Any]) -> dict[str, int]:
    """Read independent origin budgets from the canonical patch rules."""
    return {
        kind: int(limit)
        for kind, limit in rules.get("special_affix_caps", {}).get("limits", {}).items()
        if kind in {"crafted", "desecrated"}
    }


_BASE_AFFIX_LIMIT = re.compile(r"([+-]\d+)\s+(Prefix|Suffix)\s+Modifiers?\s+allowed", re.I)


def apply_base_affix_limits(
    caps: Mapping[str, int], total: int, base: Mapping[str, Any] | None
) -> tuple[dict[str, int], int]:
    """Apply the canonical base's unconditional implicit limits to board caps.

    Item text cannot grant itself extra capacity or evade a missing negative line.
    Prefix/suffix transfers preserve the total; a lost slot reduces it. Keep the
    board's separate total budget (e.g. seasonal jewels), rather than replacing
    it with the sum of the two per-kind caps.
    """
    adjusted = dict(caps)
    implicit = str((base or {}).get("data", {}).get("implicit") or "")
    delta = 0
    for line in implicit.splitlines():
        match = _BASE_AFFIX_LIMIT.fullmatch(line.strip())
        if match:
            amount, kind = int(match[1]), match[2].lower()
            adjusted[kind] = max(0, adjusted[kind] + amount)
            delta += amount
    return adjusted, max(0, min(total + delta, sum(adjusted.values())))


_ADDITIONAL_SPECIAL = re.compile(r"Can have (\d+) additional (Crafted|Desecrated) Modifiers?", re.I)

# 접미어 효과 접두 (주얼) — 인게임 표시 접미 수치는 이 효과가 이미 곱해진 최종값이다.
# PoB는 이 줄을 계산에 반영하지 않으므로(실측 2026-07-31: 효과 줄 유무 DPS 동일
# 51,792.2 vs 수동 1.6배 반영 59,000.7) 접미 수치를 최종 표시값으로 합성하는 것이
# 정직한 모델링이고, 적법성은 접미 티어 범위 상한을 x(1+효과/100)로 확장해 판정한다.
_SUFFIX_EFFECT = re.compile(r"^(\d+(?:\.\d+)?)% increased Effect of Suffixes$", re.IGNORECASE)
# 접두어 효과(주얼 접미, `LocalPrefixEffect`)도 같은 꼴이다 — 접미 쪽만 있던 확장의 대칭
# (#156 곁가지). 대칭이 빠져 있어 접두 수치가 배율만큼 표시된 주얼은 같은 이유로 거짓
# 거부됐을 것이다. 두 효과 줄이 서로를 배율하는지는 미확정이라 따로 다루지 않는다.
_PREFIX_EFFECT = re.compile(r"^(\d+(?:\.\d+)?)% increased Effect of Prefixes$", re.IGNORECASE)


def _is_jewel_mod(d: dict[str, Any]) -> bool:
    """주얼 풀의 모드인가 — `origins`("jewel")**와** `scope`("jewel") 어느 쪽이든 (#156).

    KB의 주얼 접사는 두 형태다(실측 전수 2026-09-09): 일반 주얼 접사는 `origins`에
    "jewel"이 있고, 신성모독 주얼 접사 32건(접미 3건 — `of the Abyss`)은
    `origins=["desecrated"]`·`scope="jewel"`이다. origins만 보면 뒤쪽이 통째로 빠진다.
    """
    return "jewel" in (d.get("origins") or []) or d.get("scope") == "jewel"


def _affix_effect(
    d: dict[str, Any], suffix_effect: float, prefix_effect: float
) -> tuple[float, str]:
    """이 모드의 접사 종류에 걸리는 효과 배율(%)과 라벨 — 접미엔 접미어, 접두엔 접두어 효과."""
    kind = d.get("affix_type")
    if kind == "suffix":
        return suffix_effect, "접미어 효과"
    if kind == "prefix":
        return prefix_effect, "접두어 효과"
    return 0.0, ""


_RUNE_PREFIX = re.compile(r"^\s*\{rune\}\s*", re.I)
# PoB 아이템 텍스트의 **스펙 줄**(모드가 아니다). `Item.lua`가 specName으로 읽는다.
_SPEC_LINE_PREFIXES = (
    "quality:",
    "sockets:",
    "implicits:",
    "rune:",
    "radius:",
    "requires:",
    "requires level ",
    "--",
    # `BuildRaw()`가 쓰는 나머지 스펙 줄 (#34). 이게 없어서 **검사기가 자기 도구의
    # 출력을 거부했다** — 실측 2026-08-09: 명세로 생성한 목걸이에서 스펙 줄 10개가
    # 전부 UNKNOWN으로 찍혔다. #30(스펙 줄 오독)과 같은 계열이고, 그때 목록이
    # 부족했던 것이다. 근거는 `Item.lua::BuildRaw` L1396~1601의 기록 순서.
    "crafted:",
    "prefix:",
    "suffix:",
    "catalyst:",
    "catalystquality:",
    "levelreq:",
    "league:",
    "source:",
    "unique id:",
    "variant:",
    "selected variant:",
    "has alt variant",
    "selected alt variant",
    "allow duplicate variants",
    "limited to:",
    "charm slots:",
    "spirit:",
    "armour:",
    "evasion:",
    "energy shield:",
    "ward:",
    "unreleased:",
    "item level:",
)
# 사용자가 **의도적으로** 넣은 줄. PoB가 `{custom}`으로 표시하고 `Craft()`도 이것만
# 보존한다(L1698). "KB에 없다"가 아니라 "규격 밖인 걸 알고 넣었다"이므로 UNKNOWN과
# 구분한다 — 실측 2026-08-09: 사용자 목걸이의 `+7% to Fire Spell Critical Hit Chance`.
_CUSTOM_PREFIX = re.compile(r"^\s*\{custom\}", re.I)
# PoB `writeModLine`(L1461~1503)이 모드 줄 앞에 붙이는 **장식 접두** 전부.
# `{range:0.5}`·`{tags:attribute}`·`{enchant}` 같은 것으로, 문구가 아니라 표기다.
# 벗기지 않으면 KB 매칭이 통째로 실패한다 — 실측 2026-08-09: 명세 형식으로 바꾸자
# 베이스 임플리싯 `{range:0.5}+(10-15) to Intelligence`가 UNKNOWN이 되면서 조립
# 시도가 전부 실격 판정을 받아 **접사를 하나도 못 골랐다**.
_MOD_DECORATION = re.compile(
    r"^\s*(?:\{(?:range|corruptedRange|variant|tags):[^}]*\}|"
    r"\{(?:enchant|fractured|desecrated|mutated|crafted|unscalable|prefix|suffix)\})+",
    re.I,
)


def _selected_unique_lines(lines: list[str]) -> list[str]:
    """PoB Item.lua의 변형 선택과 표시 접두를 반영해 실제 모드만 검사한다."""
    variants = sum(line.startswith("Variant:") for line in lines)
    headers = dict(line.split(":", 1) for line in lines if ":" in line and not line.startswith("{"))
    selected: set[int] = set()
    if variants:

        def select(header: str) -> int:
            value = int(headers.get(header, variants))
            if value < 1:
                raise ValueError("variant index must be positive")
            return min(variants, value)

        selected.add(select("Selected Variant"))
        for suffix in ("", " Two", " Three", " Four", " Five"):
            if "Has Alt Variant" + suffix in headers:
                selected.add(select("Selected Alt Variant" + suffix))
    result = []
    for line in lines:
        tag = re.search(r"\{variant:([\d,]+)\}", line)
        if tag and selected and not selected.intersection(map(int, tag.group(1).split(","))):
            continue
        result.append(_MOD_DECORATION.sub("", line).strip())
    return result


# 촉매 — `Item.lua:14`의 목록 순서가 곧 `catalystTags`(L20~)의 인덱스다.
# 배율은 `(100 + quality)/100`이고 **모드 태그가 촉매 태그와 겹칠 때만** 걸린다(L32~57).
_CATALYST_TAGS: dict[str, frozenset[str]] = {
    "flesh": frozenset({"life"}),
    "neural": frozenset({"mana"}),
    "carapace": frozenset({"defences", "armour", "evasion", "energyshield"}),
    "uul-netol's": frozenset({"physical"}),
    "xoph's": frozenset({"fire"}),
    "tul's": frozenset({"cold"}),
    "esh's": frozenset({"lightning"}),
    "chayula's": frozenset({"chaos"}),
    "reaver": frozenset({"attack"}),
    "sibilant": frozenset({"caster"}),
    "skittering": frozenset({"speed"}),
    "adaptive": frozenset({"attribute"}),
    "necrotic": frozenset({"minion"}),
}
# 값 없이 서는 **표식**
_SPEC_MARKERS = frozenset({"corrupted", "mirrored", "split", "unidentified"})
# 아이템이 소켓 룬 효과를 올리는 줄 (유니크 `Runeseeker's Call` 등)
_RUNE_EFFECT = re.compile(r"(\d+(?:\.\d+)?)%\s+increased effect of Socketed Runes", re.I)


def _is_unique_only_base(base: dict[str, Any]) -> bool:
    """이 베이스가 **고유 아이템 전용**인가 (#115).

    판별은 PoB `Data/Bases/*.lua`의 `tags`에 있는 `runeforged`다 — 정본이 `spawn_tags`로
    **이미 싣고 있었다**(730건). 수집 갭이 아니라 **읽는 쪽이 없던 것**이다.

    ⚠ 이름 접두로 판별하지 않는다. `Runeforged`와 `Runemastered` **둘 다** 같은
    `runeforged` 태그를 달아서(실측: PoB 778건 전량) 태그 하나가 접두 둘을 덮는다 —
    이름 규칙은 시즌마다 바뀔 수 있지만 태그는 데이터다.

    ⛔ `hidden`은 근거가 **아니다**(#115 접수 시 확인). 그건 「UI 목록에서 숨김」이지
    「고유 전용」이 아니고, `Runeforged Felled Greatclub`은 `hidden`이 아예 없다.
    """
    return bool((base.get("data", {}).get("spawn_tags") or {}).get("runeforged"))


def _multi_key(texts: Sequence[str]) -> str:
    """연속 줄 묶음의 색인 키 — 정규화 텍스트를 순서대로 이은 것 (#118).

    순서를 지키는 이유: 하이브리드는 인게임 표기 순서가 고정이고, 순서를 무시하면
    서로 다른 모드가 같은 키로 뭉친다.
    """
    return "\n".join(_norm(t) for t in texts)


def _mod_texts(data: dict[str, Any]) -> list[str]:
    """모드의 효과 문구 — `texts` 우선, 없으면 슬롯별 `per_slot` 전량.

    룬은 같은 이름이라도 장착 슬롯(무기/방어구/주문구)에 따라 효과가 다르므로
    `per_slot`에 나뉘어 있다. 어느 슬롯 표기로 적혀 오든 매칭되게 전부 색인한다.
    """
    texts = list(data.get("texts") or [])
    if texts:
        return texts
    per_slot = data.get("per_slot")
    if isinstance(per_slot, dict):
        return [str(t) for lines in per_slot.values() if isinstance(lines, list) for t in lines]
    return []


def _norm(text: str) -> str:
    """수치·범위 → '#' 정규화 (매칭 키).

    공백도 정규화한다: 연속 공백 붕괴 + '%' 앞 공백 제거 — 훼손 풀 원문은
    "(10-18) % chance…"처럼 % 앞에 공백이 있어 인게임 표기("14% chance…")와
    키가 어긋난다 (양쪽 모두 이 함수를 거치므로 대칭 안전).
    """
    collapsed = " ".join(_NUM.sub("#", text).split())
    return collapsed.replace(" %", "%").lower()


def _native_variant_ranges(name: str, lines: list[str], root: Path) -> list[str]:
    """Match explicitly encoded native multi-selector inputs, never all possible variants.

    Some KB entries intentionally contain random-mod placeholders. The pinned
    native catalogue can verify that exact selected input, but not game availability.
    No missing selectors, changed bases/variant lists or invented controls are inferred.
    """
    from pok.pob.uniques import describe_configuration, render_configuration, unique_raw

    try:
        schema = describe_configuration(name, root)
        raw = unique_raw(name, root)
    except (OSError, RuntimeError):
        return []
    if schema is None or raw is None or len(schema["selectors"]) < 2:
        return []
    if len(lines) < 3 or lines[2] != schema["base_type"]:
        return []
    labels = [line.partition(":")[2].strip() for line in lines if line.startswith("Variant:")]
    if labels != [row["label"] for row in schema["variants"]]:
        return []
    headers = dict(line.split(":", 1) for line in lines if ":" in line and not line.startswith("{"))
    native_headers = dict(
        line.split(":", 1) for line in raw.splitlines() if ":" in line and not line.startswith("{")
    )
    controls = {row["key"] for row in schema["selectors"]}
    supplied = {key for key in headers if key.startswith("Selected ")}
    if supplied != controls:
        return []
    flags = {key: value for key, value in headers.items() if key.startswith("Has Alt Variant")}
    if flags != {
        key: value for key, value in native_headers.items() if key.startswith("Has Alt Variant")
    }:
        return []
    try:
        selections = {key: int(headers[key].strip()) for key in controls}
        selected = render_configuration(name, selections, root)
        if selected is None:
            return []
        selected_labels = [schema["variants"][index - 1]["label"] for index in selections.values()]
        if any(re.search(r"\bPre\s+\d", label, re.I) for label in selected_labels):
            return []  # Legacy/game availability needs its own proof, not this bridge.
        if (
            len(set(selections.values())) != len(selections)
            and schema["allow_duplicate_variants"] is not True
        ):
            return []  # Do not infer duplicate permission from an absent native policy.
        active = _selected_unique_lines(selected.splitlines()[2:])
    except (ValueError, TypeError):
        return []
    return [
        text
        for line in active
        if not line.lower().startswith(_SPEC_LINE_PREFIXES) and line.lower() not in _SPEC_MARKERS
        for text in _expand_enum(line)
    ]


def _expand_enum(text: str) -> list[str]:
    """ "(A/B/C)" 선택지 열거를 개별 텍스트들로 펼친다 (없으면 원문 그대로 1개).

    고유 주얼의 롤 변형 표기(KB unique_fixes 규약) — 실물 아이템엔 선택지 하나만
    롤되므로, 대조는 펼친 각 형태와 해야 한다. 열거가 여러 개면 데카르트 곱.
    """
    m = _ENUM.search(text)
    if m is None:
        return [text]
    out: list[str] = []
    for option in m.group(1).split("/"):
        head = text[: m.start()] + option + text[m.end() :]
        out.extend(_expand_enum(head))
    return out


def _magnitudes(text: str) -> list[float]:
    """문구의 수치들 — `(10-15)` 같은 **범위는 상단**을 쓴다.

    `_NUM`은 범위 표기까지 한 토큰으로 잡으므로 그대로 `float()`에 넣으면 터진다
    (실측 2026-08-10: 벨트 임플리싯 `(8-12)% increased Cast Speed`에서 조립이 죽었다).
    """
    out: list[float] = []
    for token in _NUM.findall(text):
        span = _RANGE.fullmatch(token)
        out.append(float(span.group(2)) if span else float(token))
    return out


_DECLARED_AFFIX = re.compile(r"^\s*(Prefix|Suffix)\s*:\s*(.+?)\s*$", re.I | re.M)


def _declared_affixes(item_text: str) -> list[tuple[str, str]]:
    """`Prefix:`/`Suffix:` 선언 줄 → (종류, PoB 모드 키) (백로그 #60).

    빈 칸은 `Prefix: None`으로 적히므로 걸러낸다. 장식 접두(`{range:0.5}`)는
    표기이지 키가 아니다.
    """
    out: list[tuple[str, str]] = []
    for kind, body in _DECLARED_AFFIX.findall(item_text):
        key = _MOD_DECORATION.sub("", body).strip()
        if key and key.lower() != "none":
            out.append((kind.capitalize(), key))
    return out


def _base_implicits(base: dict[str, Any] | None) -> dict[str, str]:
    """베이스가 달고 나오는 임플리싯 줄들 — 정규화 키 → 원문 (백로그 #57).

    KB `data.implicit`은 **여러 줄일 수 있다**(`Invoking Belt`은 시전 속도 + 부적
    칸 둘). 줄 단위로 쪼개야 두 번째 줄이 미아가 되지 않는다.
    """
    raw = str(((base or {}).get("data") or {}).get("implicit") or "")
    out: dict[str, str] = {}
    for line in raw.splitlines():
        stripped = _MOD_DECORATION.sub("", line).strip()
        if stripped:
            out[_norm(stripped)] = stripped
    return out


def _match_implicit(line: str, implicits: dict[str, str]) -> LineVerdict | None:
    """이 줄이 베이스 임플리싯인가 — 맞으면 값이 베이스 범위 안인지까지 본다.

    ⚠ 적힌 값이 **아직 롤되지 않은 범위**일 수 있다 — PoB 명세 형식은
    `{range:0.5}(8-12)% increased Cast Speed`처럼 범위를 그대로 두고 비율만
    장식으로 얹는다. 그래서 접사용 롤 대조를 그대로 쓰면 자기 출력이 실격난다.
    적힌 수치 전부가 베이스 범위의 봉투 안이면 통과다.
    """
    stripped = _MOD_DECORATION.sub("", line).strip()
    source = implicits.get(_norm(stripped))
    if source is None:
        return None
    bounds = [(float(lo), float(hi)) for lo, hi in _RANGE.findall(source)] or [
        (v, v) for v in _magnitudes(source)
    ]
    if not bounds:
        # 수치가 없는 임플리싯(`Grants Skill: Spear Throw`) — 대조할 값이 없다. 문구가 맞으면
        # 그것으로 끝이다. 빈 시퀀스에 `min()`을 걸어 `ValueError`가 났고, 판정 자리에서 난
        # 예외라 `compute_pob` 전체가 멈췄다(실측 2026-09-04, Akoyan Spear). 판정 불가는
        # 예외가 아니라 판정으로 실려야 한다 (#142).
        return LineVerdict(
            line, "LEGAL", reason="베이스 임플리싯(수치 없음) — 접사 칸을 쓰지 않는다"
        )
    low, high = min(b[0] for b in bounds), max(b[1] for b in bounds)
    written = _magnitudes(stripped) + [float(lo) for lo, _ in _RANGE.findall(stripped)]
    outside = [v for v in written if v < low - 1e-6 or v > high + 1e-6]
    if not outside:
        return LineVerdict(line, "LEGAL", reason="베이스 임플리싯 — 접사 칸을 쓰지 않는다")
    return LineVerdict(
        line,
        "ILLEGAL",
        reason=f"베이스 임플리싯 범위 밖: {outside} ∉ [{low:g}, {high:g}] (베이스: {source!r})",
    )


# `Implicits: N` — 헤더 뒤 N줄이 임플리싯이고 그 뒤는 명시 접사다(PoB `Item.lua` 규약).
_IMPLICIT_HEADER = re.compile(r"^\s*implicits:\s*(\d+)\s*$", re.I | re.M)


def _declared_implicit_count(item_text: str) -> int | None:
    """`Implicits: N` 선언값 — 없으면 None(손으로 쓴 텍스트)."""
    m = _IMPLICIT_HEADER.search(item_text)
    return int(m.group(1)) if m else None


def _consumable_pool_fits(d: dict[str, Any], base: dict[str, Any] | None) -> bool:
    """Consumable-only pools have a domain before their spawn-weight tags.

    Their ``default: 1`` means every base in that pool, not every equipment
    base. Charms share category=flask in the KB; item_class distinguishes them.
    """
    origins = set(d.get("origins") or [])
    if not origins or not origins <= {"flask", "charm"}:
        return True
    item_class = str((base or {}).get("data", {}).get("item_class", "")).lower()
    return item_class in origins


def _spawn_weight(d: dict[str, Any], base: dict[str, Any] | None) -> int | None:
    """이 모드가 이 베이스에 붙는 스폰 가중치 — **모드 목록 순서로 처음 맞는 태그**가 정한다 (#149).

    게임(그리고 PoB `getModSpawnWeight`)의 규칙이다: `[(boots, 0), (dex_armour, 1), (default, 0)]`
    이면 회피 신발은 `dex_armour`를 갖고 있어도 **boots 0이 먼저 맞아** 안 붙는다. `any(양수)`로
    보면 `dex_armour 1`에 걸려 「붙는다」가 되고, 그 오판이 하이브리드 묶음을 신발에 걸어 두 줄을
    거짓 ILLEGAL로 냈다(실측 2026-09-09, `Drakeskin Boots`). KB `spawn_weights`는 정본 순서를
    보존한다(dict 삽입 순 — 구체 태그가 앞, `default`가 끝).
    None = `spawn_weights` 자체가 없다(비크래프팅 경로 판정으로 넘긴다).
    """
    if base is not None and not _consumable_pool_fits(d, base):
        return 0
    weights = d.get("spawn_weights") or {}
    if not weights:
        return None
    tags = set((base or {}).get("data", {}).get("spawn_tags") or [])
    for tag, weight in weights.items():
        if tag in tags:
            return int(weight)
    return 0


def _fits_base(d: dict[str, Any], base: dict[str, Any]) -> bool:
    """이 모드가 이 베이스에 붙을 수 있나 — `_check_line`과 같은 판정(스폰 가중치 → 경로)."""
    weight = _spawn_weight(d, base)
    if weight is not None and weight > 0:
        return True
    routes = [a for a in d.get("acquisition", []) if a not in _CRAFT_EQUIVALENT]
    return bool(routes) and _route_base_fit(d, base)[0]


def _rune_value_note(line: str, rune: dict[str, Any]) -> str:
    """ "룬으로는 가능"에 **그 룬의 실제 값**을 붙인다 (백로그 #56, 2026-08-10).

    매칭 키는 숫자를 `#`로 죽인 정규화 텍스트라 `+40 to Intelligence`가
    `+12` 룬에 붙는다 — 그래도 CONDITIONAL이 나오니 호출자는 **그 수치로 가능**
    하다고 읽는다. 실측: `+40 to Intelligence` → `greater-resolve-rune`(실제 +12,
    3.3배) · `+25 to all Attributes` → `legacy-of-erians-cobble`(실제 +5, 5배).
    보고자는 레코드를 따로 열어 보고서야 알았다 — §0 ①의 값 판본이다.

    ⛔ 여기서 위반이라고 단정하지 않는다: 같은 룬을 여러 칸에 박는 것이 정상
    운용이라 소켓 수를 알아야 상한이 정해진다(그 판정은 `_rune_value_verdict`가
    `{rune}` 표기 경로에서 한다). 여기선 **사실을 보이고 필요한 칸 수를 준다.**
    """
    try:
        return _rune_value_note_inner(line, rune)
    except (ValueError, TypeError, ArithmeticError):
        # ⛔ **주석 하나가 검사 전체를 죽이면 안 된다** — 이 함수는 사유에 덧붙이는
        # 참고 문구일 뿐인데, 파싱이 터지자 `compute_pob`이 통째로 죽어 한 세션의
        # 측정이 막혔다(실측 2026-08-10: `(5-7)` 범위 표기). 원인은 고쳤지만
        # **구조가 틀렸다**: 부가 정보의 실패는 부가 정보만 잃어야 한다(§0 ⑤).
        return ""


def _rune_value_note_inner(line: str, rune: dict[str, Any]) -> str:
    written = _magnitudes(line)
    per_slot = (rune.get("data") or {}).get("per_slot") or {}
    values: dict[str, float] = {}
    for slot, texts in per_slot.items():
        for text in texts:
            if _norm(text) == _norm(line):
                nums = _magnitudes(str(text))
                if nums:
                    values[str(slot)] = max(nums)
    if not written or not values:
        return ""
    want, best = max(written), max(values.values())
    shown = " · ".join(f"{v:g} ({s})" for s, v in sorted(values.items()))
    if abs(want - best) < 1e-6:
        return f". 이 룬 1개 값 = {shown} — 선언값과 같다"
    needed = math.ceil(want / best) if best > 0 else 0
    return (
        f". ⚠ **이 룬 1개 값은 {shown}이고 선언값 {want:g}과 다르다** — "
        f"그 수치를 내려면 소켓 {needed}칸이 필요하다(룬 효과 증폭 없을 때). "
        f"칸 수는 `Sockets:` 선언으로 적어야 값 판정이 돈다"
    )


@dataclass(frozen=True)
class LineVerdict:
    line: str
    status: str  # LEGAL | CONDITIONAL | ILLEGAL | UNKNOWN
    modifier_id: str | None = None
    reason: str = ""


@dataclass(frozen=True)
class LegalityReport:
    verdicts: tuple[LineVerdict, ...]
    errors: tuple[str, ...] = field(default=())  # 구조 위반 (접사 수·group 중복 등)
    affix_inventory: dict[str, Any] | None = None

    @property
    def is_legal(self) -> bool:
        return not self.errors and all(v.status in ("LEGAL", "CONDITIONAL") for v in self.verdicts)


class ItemLegalityChecker:
    """KB를 인덱싱해 두고 아이템 텍스트를 검사한다 (로드 1회, 검사 N회)."""

    _FALLBACK_CAPS: ClassVar[dict[str, dict[str, int]]] = {
        "rare": {"prefixes": 3, "suffixes": 3},
        "magic": {"prefixes": 1, "suffixes": 1},
    }

    def __init__(self, knowledge: Path) -> None:
        kdir = knowledge if knowledge.name == "knowledge" else knowledge / "knowledge"
        rules = kdir / "crafting-rules" / "board-rules.json"
        self._rules: dict[str, Any] = (
            json.loads(rules.read_text(encoding="utf-8")) if rules.exists() else {}
        )
        self._affix_caps: dict[str, Any] = self._rules.get("affix_caps", {})
        kb = store_load(knowledge.parent if knowledge.name == "knowledge" else knowledge)
        self._root = knowledge.parent if knowledge.name == "knowledge" else knowledge
        self._bases: dict[str, dict[str, Any]] = {}
        self._uniques: dict[str, dict[str, Any]] = {}  # 유니크 이름 → 레코드
        self._mods: dict[str, list[dict[str, Any]]] = {}  # 정규화 텍스트 → 후보 레코드들
        # Native Craft keeps corruption outcomes as {custom}; do not mix these
        # with normal affix matching/counts or mistake overlapping text for Desecrated.
        self._custom_corruptions: dict[str, list[dict[str, Any]]] = {}
        # PoB 모드 키 → 레코드. **선언형 아이템 텍스트**(`Prefix: <key>`)를 되짚는다 —
        # 그 형식이 검사에서 통째로 빠져 있었다(백로그 #60).
        self._by_pob_key: dict[str, dict[str, Any]] = {}
        self._runes_by_name: dict[str, dict[str, Any]] = {}
        #: 연속 줄 묶음 → 모드 (하이브리드 접사, #118). 키는 정규화 텍스트를 개행으로 이은 것.
        self._multi: dict[str, list[dict[str, Any]]] = {}
        # 고유 주얼 전략 모듈용 색인 (2026-07-31, 사용자 확립 "주얼별 전략 모듈")
        self._heart: dict[str, list[dict[str, Any]]] = {}  # Heart of the Well 훼손 풀
        self._notables: dict[str, dict[str, Any]] = {}  # 본 트리+어센 노터블 (Megalomaniac)
        self._anoint_passives: dict[str, dict[str, Any]] = {}  # 부여 가능 경로, 전용 주얼 홈 포함
        self._skills: set[str] = set()  # KB Skill 표시명 (Prism of Belief)
        for r in kb.records.values():
            if r.type == "Passive" and r.raw.get("data", {}).get("acquisition") in {
                "anointable",
                "anoint-only",
            }:
                self._anoint_passives[r.name_en.lower()] = r.raw
            if r.type == "Modifier" and r.raw.get("data", {}).get("affix_type") == "corrupted":
                for text in _mod_texts(r.raw["data"]):
                    self._custom_corruptions.setdefault(_norm(text), []).append(r.raw)
            if r.type == "Item" and r.raw.get("data", {}).get("rarity") == "unique":
                self._uniques[r.name_en.lower()] = r.raw  # 유니크 우선 (category도 가질 수 있다)
            elif r.type == "Item" and r.raw.get("data", {}).get("category"):
                self._bases[r.name_en.lower()] = r.raw
            elif r.type == "Modifier" and {
                "item",
                "jewel",
                "desecrated",
                "rune",
                "flask",
                "charm",
            } & set(
                r.raw.get("data", {}).get("origins", [])
            ):  # jewel origin도 크래프팅 풀 — 주얼 베이스 검증에 필요 (2026-07-31).
                # desecrated도 합성 검증 풀에 포함(사용자 지시 2026-07-31) —
                # spawn_weights가 없어 _route_base_fit의 pages/scope 신호로 판정된다.
                # rune은 `texts`가 없고 슬롯별 `per_slot`을 쓴다 — 그래서 origin만
                # 넣으면 색인이 비고, 실제로 룬 16줄이 전부 UNKNOWN이었다(2026-08-05).
                texts = _mod_texts(r.raw["data"])
                if "rune" in r.raw["data"].get("origins", []):
                    self._runes_by_name[r.name_en.lower()] = r.raw
                for text in texts:
                    self._mods.setdefault(_norm(text), []).append(r.raw)
                # ⛔ **두 줄짜리 한 모드**(하이브리드)를 묶음으로도 색인한다 (#118).
                #    위의 줄 단위 색인만 있으면 하이브리드의 첫 줄이 **동명 단독 접사와
                #    같은 키**에 들어가, 검사기가 단독 쪽을 집어 ①없는 group 충돌을
                #    만들고 ②접사 수를 하나 더 센다. 정본은 맞다 — 두 모드의 group이
                #    서로 달라 인게임에서 공존한다. 틀린 것은 매칭기였다.
                if len(texts) > 1:
                    self._multi.setdefault(_multi_key(texts), []).append(r.raw)
                key = str(r.raw["data"].get("pob_key") or "")
                if key:
                    self._by_pob_key.setdefault(key.lower(), r.raw)
            elif r.type == "Modifier" and "heart-of-the-well" in r.raw.get("data", {}).get(
                "origins", []
            ):
                for text in r.raw["data"].get("texts", []):
                    self._heart.setdefault(_norm(text), []).append(r.raw)
            elif r.type == "Passive" and r.raw.get("data", {}).get("kind") == "notable":
                self._notables[r.name_en.lower()] = r.raw
            elif r.type == "Skill":
                self._skills.add(r.name_en.lower())

    def _claim_declared(
        self, mod_lines: list[str], declared: Sequence[dict[str, Any]]
    ) -> dict[int, frozenset[str]]:
        """선언된 모드가 **자기 문구 줄을 먼저 집는다** (#148 얼굴 ①·②).

        ⛔ **선언(`Prefix:`/`Suffix:`)이 있으면 그것이 권위다 — 문구는 표시용이다.**
        PoB 아이템 텍스트는 선언과 렌더 문구를 **함께** 담는데, 검사기가 문구를
        **다시 파싱**하면서 두 가지가 깨졌다:

        ① 렌더 문구 한 줄이 후보 **55건**에 걸린다(`+# to evasion rating`). 어느 것이
           잡히느냐가 **이웃 줄에 따라 달라진다** — `_claim_multi_lines`가 인접 두 줄을
           하이브리드로 탐욕 매칭하기 때문이다. 실측 2026-09-09:
           `+162 to Evasion Rating`+`96% increased Evasion Rating` →
           `localincreasedevasionandbase1`(티어 밖 ILLEGAL), 이웃을 바꾸면
           `localincreasedevasionandlife1`. **판정이 줄 순서에 의존했다.**
        ② 문구가 선언과 **다른 id**로 잡히면 접사가 이중 계수된다 — 선언 접두 3개가
           `prefix 4개 — 한도 3 초과`가 됐다(`…rating7_` → `-alt1`인데 문구는 다른
           티어·심지어 **룬**(`modifier.rune-of-foundations`)으로 잡혔다).

        선언이 곧 모드 id이므로 후보를 **그 하나로 좁힌다** — 티어·수치 검사는
        그대로 돈다(좁히는 것이지 건너뛰는 것이 아니다). 같은 id로 접히므로
        접사 수·group 배타도 자동으로 하나가 된다.
        """
        if not declared:
            return {}
        # 선언된 모드의 문구 → id. 하이브리드는 줄 수만큼 연속으로 집는다.
        by_line: dict[str, set[str]] = {}
        by_multi: dict[str, set[str]] = {}
        for rec in declared:
            texts = _mod_texts(rec["data"])
            rid = str(rec["id"])
            for text in texts:
                for variant in _expand_enum(text):
                    for part in variant.splitlines():
                        if part.strip():
                            by_line.setdefault(_norm(part), set()).add(rid)
            if len(texts) > 1:
                by_multi.setdefault(_multi_key(texts), set()).add(rid)
        claims: dict[int, frozenset[str]] = {}
        i = 0
        while i < len(mod_lines):
            # 여러 줄 선언이 먼저 — 긴 것이 이긴다(`_claim_multi_lines`와 같은 규칙)
            for size in range(min(4, len(mod_lines) - i), 1, -1):
                ids = by_multi.get(_multi_key(mod_lines[i : i + size]))
                if ids:
                    for off in range(size):
                        claims[i + off] = frozenset(ids)
                    i += size
                    break
            else:
                ids = by_line.get(_norm(_MOD_DECORATION.sub("", mod_lines[i]).strip()))
                if ids:
                    claims[i] = frozenset(ids)
                i += 1
        return claims

    def _claim_multi_lines(
        self, mod_lines: list[str], base: dict[str, Any] | None = None
    ) -> dict[int, frozenset[str]]:
        """연속 줄 묶음이 잡은 줄 → 그 모드 id (#118). **긴 묶음이 먼저 이긴다.**

        되돌려주는 것은 「이 줄은 이 묶음의 모드들로만 봐라」는 지정이다. 두 줄이
        **같은 모드 id**로 매칭되면 `matched`가 dict라 접사 수·group이 **자동으로 하나로
        접힌다** — 세는 쪽을 따로 고칠 필요가 없다.

        ⚠ 티어를 **하나로 못 박지 않는다.** 하이브리드도 티어가 여러 개다(실측:
        `LocalIncreasedPhysicalDamagePercentAndAccuracyRating`은 8종). 첫 티어만 넘기면
        수치가 범위 밖으로 찍혀 **거짓 거부를 고치려다 다른 거짓 거부를 만든다**.

        ⚠ 겹치는 묶음은 만들지 않는다. 이미 잡힌 줄은 건너뛰므로 한 줄이 두 모드에
        속하는 일이 없다.
        """
        if not self._multi:
            return {}
        longest = max(len(k.split("\n")) for k in self._multi)
        claims: dict[int, frozenset[str]] = {}
        i = 0
        while i < len(mod_lines):
            for size in range(min(longest, len(mod_lines) - i), 1, -1):
                recs = self._multi.get(_multi_key(mod_lines[i : i + size]))
                if not recs:
                    continue
                if base is not None:
                    # ⛔ 이 베이스에 붙을 수 없는 하이브리드는 묶지 않는다 (#149). 묶으면 후보가
                    #    스폰 불가한 모드 하나로 좁혀져 **두 줄이 모두** 「티어 범위 밖」이 된다 —
                    #    실측 2026-09-09: `Drakeskin Boots`의 `+162 to Evasion Rating`과
                    #    `96% increased Evasion Rating`이 `LocalIncreasedEvasionAndBase`(boots 0)로
                    #    묶여 거짓 ILLEGAL.
                    #    선언 없는 인게임·거래소 복사 텍스트가 정확히 이 경로를 밟는다. 판정이
                    #    줄 순서에 의존했고(#118의 남은 절반) 세션이 줄을 바꿔 끼는 우회를 배웠다.
                    recs = [r for r in recs if _fits_base(r["data"], base)]
                    if not recs:
                        continue
                ids = frozenset(str(r["id"]) for r in recs)
                for off in range(size):
                    claims[i + off] = ids
                i += size
                break
            else:
                i += 1
        return claims

    def _merged_declared_verdict(
        self,
        line: str,
        declared: Sequence[dict[str, Any]],
        base: dict[str, Any] | None,
        ilvl: int,
    ) -> LineVerdict | None:
        """Validate native flat/hybrid coalescing without discarding affix checks.

        Craft renders flat Life + hybrid Life, and Armour% + hybrid Armour%, as
        one total. A total cannot be checked against the hybrid tier alone. Only
        these observed additive shapes are supported here; tagged custom/rune
        lines and other arithmetic continue through the ordinary checker.
        """
        if line != _MOD_DECORATION.sub("", line).strip():
            return None
        shape = _norm(line)
        if shape not in {"+# to maximum life", "#% increased armour"}:
            return None
        contributors: dict[str, tuple[dict[str, Any], str]] = {}
        for rec in declared:
            matching = [text for text in _mod_texts(rec["data"]) if _norm(text) == shape]
            if not matching:
                continue
            rid = str(rec["id"])
            # Repeating a declaration cannot manufacture another contribution.
            if rid in contributors or len(matching) != 1:
                return None
            contributors[rid] = (rec, matching[0])
        if len(contributors) < 2:
            return None

        low = high = 0.0
        conditional: list[str] = []
        for rid, (_, source) in contributors.items():
            # Each source must itself satisfy its tier, item level and base/route.
            verdict = self._check_line(source, base, ilvl, only_ids=frozenset({rid}))
            if verdict.status not in {"LEGAL", "CONDITIONAL"}:
                return LineVerdict(
                    line, "ILLEGAL", reason=f"합산 접사 기여 모드 {rid}: {verdict.reason}"
                )
            if verdict.status == "CONDITIONAL":
                conditional.append(verdict.reason)
            token = _NUM.findall(source)[0]
            span = _RANGE.fullmatch(token)
            low += float(span[1]) if span else float(token)
            high += float(span[2]) if span else float(token)
        total_source = _NUM.sub(f"({low:g}-{high:g})", line)
        ok, why = _values_in_range(line, [total_source])
        reason = f"선언 접사의 합산 범위 [{low:g}, {high:g}]: {', '.join(contributors)}"
        if not ok:
            return LineVerdict(line, "ILLEGAL", reason=f"{reason} — {why}")
        if conditional:
            return LineVerdict(line, "CONDITIONAL", reason=reason + " / " + "; ".join(conditional))
        # All original declarations remain in matched: counts, groups and the
        # independent crafted/Desecrated limits still run over every contributor.
        return LineVerdict(line, "LEGAL", reason=reason)

    def check(self, item_text: str) -> LegalityReport:
        rarity, base_name, ilvl, mod_lines, sockets, rune_effect = _parse_item(
            item_text, base_names=tuple(self._bases)
        )
        if rarity == "unique":
            report = self._check_unique(item_text)
            return LegalityReport(
                verdicts=report.verdicts,
                errors=(*report.errors, *needs_rune_declaration(item_text, mod_lines=mod_lines)),
            )
        base = self._bases.get(base_name.lower())
        errors: list[str] = []
        if base is None:
            errors.append(f"베이스 미확인: {base_name!r}")
        elif _is_unique_only_base(base):
            # ⛔ **고유 전용 베이스는 희귀로 만들 수 없다** (#115). 정본에 `rarity: normal`로
            #    실려 있어 희귀 베이스와 **똑같이 보이고**, 검사기가 통과시켰다.
            #    실측 2026-08-23: `Runemastered Felled Greatclub`(물리 217~293 · 기본 크리 10%)을
            #    `거대한 대망치`(119~161 · 5%) 대비 **DPS +61%**로 재고 설계 근거로 쓸 뻔했다.
            #    사용자가 안 봤으면 트리·룬·접사 계획 전체가 그 위에 얹혔다 — §0 ⑩ 조용한 거짓 성립.
            errors.append(
                f"고유 전용 베이스: {base_name!r} — `runeforged` 태그가 붙은 베이스는 "
                f"**고유 아이템 전용**이라 희귀로 만들 수 없다. 같은 계열의 일반 베이스를 쓸 것"
            )
        base, rune_unlocked_tags = self._base_with_rune_unlocks(item_text, mod_lines, sockets, base)
        verdicts: list[LineVerdict] = []
        matched: dict[str, dict[str, Any]] = {}  # modifier id → record (하이브리드 중복 제거)
        special_overrides: dict[str, str] = {}
        # 접미어 효과 접두가 있으면(그 줄 자체는 접두로 정상 검사) 접미 상한을 확장한다
        suffix_effect = next(
            (float(m.group(1)) for ln in mod_lines if (m := _SUFFIX_EFFECT.match(ln))), 0.0
        )
        prefix_effect = next(
            (float(m.group(1)) for ln in mod_lines if (m := _PREFIX_EFFECT.match(ln))), 0.0
        )
        catalyst, catalyst_quality = parse_catalyst(item_text)
        # **베이스 임플리싯은 접사가 아니다** (백로그 #57, 2026-08-10). 고르는 것이
        # 아니라 베이스가 달고 나오는 줄이라 접사 풀에서 찾으면 안 나온다 — 실측:
        # `Invoking Belt`의 `Has 1 Charm Slot`이 UNKNOWN으로 찍혔다(KB 접사 표기는
        # `+1 charm slot`). 그런데 그 줄은 `optimize_rare`가 **자기가 자동 기재**한
        # 것이라, 조립 중 적법성 검사가 **모든 시도에서** 실패해 접사를 하나도 못
        # 고르고 `legal: False`만 남았다. 정본은 베이스 레코드의 `implicit`이다.
        implicits = _base_implicits(base)
        # **선언형은 검사에서 통째로 빠져 있었다** (백로그 #60, 2026-08-11).
        # `Prefix: {range:0.5}IncreasedLife10` 꼴은 스펙 줄이라 모드 판정을 건너뛰는데,
        # 그러면 매칭되는 모드가 하나도 없어 접사 수·group 배타·스폰 검사가 **전부
        # 공회전**한다 — 실측: 같은 목걸이가 평문형에선 `접사 총 7개 — 총한도 6 초과`로
        # 걸리고 선언형에선 판정 0건에 `legal: True`였다. #34 이후 `optimize_rare`가
        # 내는 것이 바로 이 형식이라, 아이템 게이트가 자기 도구 출력에 대해 무력했다.
        declared_records: list[dict[str, Any]] = []
        for kind, key in _declared_affixes(item_text):
            record = self._by_pob_key.get(key.lower())
            if record is None:
                verdicts.append(
                    LineVerdict(
                        f"{kind}: {key}",
                        "UNKNOWN",
                        reason=f"PoB 모드 키 {key!r}를 KB에서 못 찾았다 — 표기를 확인할 것",
                    )
                )
                continue
            if base is not None and not _consumable_pool_fits(record["data"], base):
                verdicts.append(
                    LineVerdict(
                        f"{kind}: {key}",
                        "ILLEGAL",
                        str(record["id"]),
                        reason="플라스크·호신부 전용 접사 풀 밖 베이스",
                    )
                )
            else:
                verdicts.append(
                    LineVerdict(f"{kind}: {key}", "LEGAL", str(record["id"]), reason="선언형 접사")
                )
            matched[str(record["id"])] = record
            declared_records.append(record)
        for line in item_text.splitlines():
            if not line.lower().startswith(("prefix:", "suffix:")):
                continue
            declared = _declared_affixes(line)
            record = self._by_pob_key.get(declared[0][1].lower()) if declared else None
            if record:
                for origin in ("crafted", "desecrated"):
                    if "{" + origin + "}" in line.lower():
                        special_overrides[str(record["id"])] = origin
        # ⛔ **연속 줄 묶음을 먼저, 긴 것부터 소비한다** (#118). 하이브리드(두 줄짜리 한
        #    모드)의 첫 줄은 동명 단독 접사와 텍스트가 같아, 줄 단위로만 매칭하면
        #    단독 쪽이 잡혀 ①없는 group 충돌 ②접사 수 +1이 생긴다. 실측 2026-08-23:
        #    인게임 기준 「양손 철퇴의 정답」이 그렇게 거부돼 `assemble_pob`을 통째로
        #    막았고, 세션이 게이트를 우회하는 경로를 학습했다(철칙 5 따름정리).
        claims = self._claim_multi_lines(mod_lines, base)
        # ⛔ **선언이 이긴다** (#148). 선언된 모드가 자기 문구 줄을 집으면 그 줄은
        #    후보가 하나로 좁혀져, 탐욕 하이브리드 매칭도 이중 계수도 일어나지 않는다.
        claims |= self._claim_declared(mod_lines, declared_records)
        declared_implicits = _declared_implicit_count(item_text)
        anoint_count = 0
        for idx, line in enumerate(mod_lines):
            anoint = self._anoint_verdict(line, (base or {}).get("data", {}).get("category"))
            if anoint is not None:
                anoint_count += 1
                verdicts.append(anoint)
                continue
            # 임플리싯 대조는 **`Implicits: N`이 지목한 줄**에서만 최종이다 (#158). 그 밖의 줄은
            # 문구가 임플리싯과 같아도 **범위 안일 때만** 임플리싯으로 보고, 범위 밖이면 명시 접사
            # 풀에서 다시 본다 — 접사로 맞으면 그것이 답이고, 아니면 임플리싯 사유를 낸다.
            # 실측 2026-09-10: 태양의 목걸이(임플리싯 `+(10-15) to Spirit`)에 단 `IncreasedSpirit3`
            # 렌더 줄 `+40 to Spirit`이 임플리싯으로 재해석돼 「범위 밖」으로 거부됐다 — 선언을
            # 함께 줘도 그대로였고 PoB는 Spirit 155로 정상 계산했다. 게이트만 틀렸다(#148의
            # 반대 방향).
            in_implicit_block = declared_implicits is not None and idx < declared_implicits
            found = _match_implicit(line, implicits)
            if found is not None and (in_implicit_block or found.status == "LEGAL"):
                verdicts.append(found)
                continue
            # Native coalescing produces one untagged explicit row. Repeated rows
            # must not each consume the same declared contribution budget. Scaled
            # catalyst/jewel effects remain outside this narrow additive repair.
            if (
                not in_implicit_block
                and not catalyst
                and not suffix_effect
                and not prefix_effect
                and sum(_norm(other) == _norm(line) for other in mod_lines) == 1
            ):
                merged = self._merged_declared_verdict(line, declared_records, base, ilvl)
                if merged is not None:
                    verdicts.append(merged)
                    continue
            verdict = self._check_line(
                line,
                base,
                ilvl,
                only_ids=claims.get(idx),
                suffix_effect=suffix_effect,
                prefix_effect=prefix_effect,
                sockets=sockets,
                rune_effect=rune_effect,
                catalyst=catalyst,
                catalyst_quality=catalyst_quality,
            )
            if found is not None and verdict.status not in ("LEGAL", "CONDITIONAL"):
                verdict = found  # 접사로도 안 맞는다 — 임플리싯 범위 밖이 더 정확한 사유다
            verdicts.append(verdict)
            if verdict.modifier_id:
                matched[verdict.modifier_id] = next(
                    m
                    for cands in self._mods.values()
                    for m in cands
                    if m["id"] == verdict.modifier_id
                )
                # Explicit in-game origin tags also distinguish naturally rollable
                # affixes; the editor's item-level Crafted header does not.
                if matched[verdict.modifier_id]["data"].get("affix_type") in {"prefix", "suffix"}:
                    for origin in ("crafted", "desecrated"):
                        if "{" + origin + "}" in line.lower():
                            special_overrides[verdict.modifier_id] = origin
        # 접사 수·group 배타 (매칭된 모드 기준 — UNKNOWN 줄은 여기 안 들어간다)
        category = (base or {}).get("data", {}).get("category")
        caps, total_cap, cap_label = self._affix_limits(rarity, category)
        base_caps, base_total = apply_base_affix_limits(caps, total_cap, base)
        if (base_caps, base_total) != (caps, total_cap):
            cap_label += " + 베이스 임플리싯"
        caps, total_cap = base_caps, base_total
        rune_caps = self._additional_rune_affix_limits(
            item_text, mod_lines, sockets, rune_effect, base
        )
        if rune_caps:
            caps = {kind: cap + rune_caps.get(kind, 0) for kind, cap in caps.items()}
            total_cap += sum(rune_caps.values())
            cap_label += " + 검증된 룬 공급"
        modifier_caps = self._matched_affix_limit_changes(matched)
        if modifier_caps:
            for kind, amount in modifier_caps.items():
                caps[kind] = max(0, caps[kind] + amount)
            total_cap = max(0, min(total_cap + sum(modifier_caps.values()), sum(caps.values())))
            cap_label += " + 매칭된 한도 공급 모드"
        counts = {"prefix": 0, "suffix": 0}
        groups: dict[str, str] = {}
        for rec in matched.values():
            d = rec["data"]
            affix = d.get("affix_type")
            if affix in counts:
                counts[affix] += 1
            g = d.get("group")
            if g:
                if g in groups:
                    errors.append(f"group 중복: {g} ({groups[g]} vs {rec['id']})")
                groups[g] = rec["id"]
        # **group이 달라도 배타인 계열**이 있다 (백로그 #59, 사용자 판정 2026-08-11).
        # 「+N to Level of all … Skills」는 poe2db에서 대상별로 group이 나뉘어 있어
        # (`GlobalIncreaseSpellSkillGemLevel` vs `…ProjectileSkillGemLevel`) group 배타로는
        # 안 잡힌다 — 실측: 한 목걸이에 스펠 +3과 투사체 +3이 동시에 LEGAL이었다.
        # 규칙은 하드코딩하지 않고 판 규칙 정본에서 읽는다(범위 조정도 그 파일에서).
        errors.extend(self._family_exclusion_errors(matched))
        limits = special_affix_limits(self._rules)
        extra = self._additional_special_limits(item_text, mod_lines, sockets, rune_effect)
        for origin, limit in limits.items():
            used = [
                rid
                for rid, rec in matched.items()
                if special_overrides.get(rid, special_affix_origin(rec["data"])) == origin
            ]
            allowed = limit + extra.get(origin, 0)
            if len(used) > allowed:
                errors.append(
                    f"{origin} {len(used)}개 — 한도 {allowed} 초과 "
                    f"(기본 {limit} + 검증된 룬 공급 {extra.get(origin, 0)}): {', '.join(used)}"
                )
        cap_errors = False
        for affix, n in counts.items():
            if n > caps[affix]:
                errors.append(f"{affix} {n}개 — {cap_label} 한도 {caps[affix]} 초과")
                cap_errors = True
        if sum(counts.values()) > total_cap:
            errors.append(f"접사 총 {sum(counts.values())}개 — {cap_label} 총한도 {total_cap} 초과")
            cap_errors = True
        if cap_errors:
            errors.extend(self._rune_hint(mod_lines))
        # 반경 부여 줄이 있는데 `Radius:` 선언이 없으면 **조용히 0**이 된다(제안 B).
        # 실측 2026-08-09: 선언 없이는 반경 내 노터블 6개에도 Δ0, `Radius: Very Large`면
        # CritChance 10.44 → 15.84. 오류가 아니라 과소 계상이라 아무도 모른다.
        if needs_radius_declaration(item_text):
            errors.append(
                "반경 부여 줄이 있는데 `Radius:` 선언이 없다 — PoB가 반경을 정하지 못해 "
                f"**아무 노드도 안 걸리고 델타가 0이 된다**. {list(RADIUS_LABELS)} 중 그 "
                "주얼의 실제 반경을 적을 것(engine.jewels.render_radius_jewel)"
            )
        # 룬도 같은 계열이다 — 선언이 없으면 모드는 들어가고 **증폭만** 빠진다(3.00배).
        errors.extend(needs_rune_declaration(item_text, mod_lines=mod_lines))
        if anoint_count > 1:
            errors.append("성유 중복 — 목걸이당 Allocates 부여는 1개만 허용(anoint-rules)")
        inventory = {
            "rarity": rarity,
            "category": category,
            "used": dict(counts),
            "capacity": dict(caps),
            "total_used": sum(counts.values()),
            "total_capacity": total_cap,
            "total_headroom": max(0, total_cap - sum(counts.values())),
            "capacity_source": cap_label,
            "rune_unlocked_tags": list(rune_unlocked_tags),
            "counts_complete": base is not None
            and all(v.status in ("LEGAL", "CONDITIONAL") for v in verdicts),
            "modifiers": [
                {
                    "id": rec["id"],
                    "affix_type": rec["data"]["affix_type"],
                    "group": rec["data"].get("group"),
                }
                for rec in matched.values()
                if rec["data"].get("affix_type") in counts
            ],
            "scope": "matched affixes and rule capacity, not quality or craftability; "
            "headroom does not guarantee another compatible affix",
        }
        return LegalityReport(
            verdicts=tuple(verdicts), errors=tuple(errors), affix_inventory=inventory
        )

    def _base_with_rune_unlocks(
        self,
        item_text: str,
        mod_lines: list[str],
        sockets: int,
        base: dict[str, Any] | None,
    ) -> tuple[dict[str, Any] | None, tuple[str, ...]]:
        """Add crafting tags only from real socketed rune effects for this base.

        Influence markers and arbitrary custom text never supply tags. Clone
        base data so a successful check cannot unlock the next checked item.
        """
        names = re.findall(r"^Rune:\s*(.+)$", item_text, re.M | re.I)
        if base is None or not names or len(names) > sockets:
            return base, ()
        keys = slot_keys(base)
        written = {
            _RUNE_PREFIX.sub("", _MOD_DECORATION.sub("", line).strip()).strip()
            for line in mod_lines
            if _RUNE_PREFIX.match(_MOD_DECORATION.sub("", line).strip())
        }
        declared: list[RuneOption] = []
        supplied: set[str] = set()
        for name in names:
            if name.strip().lower() == "none":
                continue
            rec = self._runes_by_name.get(name.strip().lower())
            if rec is None:
                return base, ()
            lines = tuple(
                dict.fromkeys(
                    str(line)
                    for key, texts in (rec["data"].get("per_slot") or {}).items()
                    if key.lower() in keys
                    for line in texts
                    if not str(line).startswith("Bonded:")
                )
            )
            if not lines:
                return base, ()
            declared.append(RuneOption(str(rec["id"]), str(rec["name"]["en"]), lines))
            for line in lines:
                match = re.fullmatch(r"Can roll ([A-Za-z]+) modifiers", line)
                if match and line in written:
                    supplied.add(match[1].lower())
        if not supplied or check_rune_rules(declared):
            return base, ()
        data = dict(base["data"])
        data["spawn_tags"] = {**data.get("spawn_tags", {}), **dict.fromkeys(supplied, True)}
        return {**base, "data": data}, tuple(sorted(supplied))

    def _additional_rune_affix_limits(
        self,
        item_text: str,
        mod_lines: list[str],
        sockets: int,
        rune_effect: float,
        base: Mapping[str, Any] | None,
    ) -> dict[str, int]:
        """Expand ordinary caps only from a valid named, socketed supplier (#191).

        Bare/custom capacity text is not an acquisition route. Match the rune's
        unconditional effect for this base, preserve unique-rune restrictions and
        require its rendered seed; a repeated/forged seed cannot mint capacity.
        """
        names = re.findall(r"^Rune:\s*(.+)$", item_text, re.M | re.I)
        if not base or not names or len(names) > sockets:
            return {}
        keys = slot_keys(base)
        declared: list[RuneOption] = []
        supplied: dict[str, int] = {}
        for name in names:
            if name.strip().lower() == "none":
                continue
            rec = self._runes_by_name.get(name.strip().lower())
            if not rec:
                return {}
            lines = tuple(
                dict.fromkeys(
                    str(line)
                    for key, texts in (rec["data"].get("per_slot") or {}).items()
                    if key.lower() in keys
                    for line in texts
                    if not str(line).startswith("Bonded:")
                )
            )
            if not lines:
                return {}
            declared.append(RuneOption(str(rec["id"]), str(rec["name"]["en"]), lines))
            for line in lines:
                if (match := _BASE_AFFIX_LIMIT.fullmatch(line)) and int(match[1]) > 0:
                    kind = match[2].lower()
                    supplied[kind] = supplied.get(kind, 0) + int(match[1])
        if check_rune_rules(declared):
            return {}
        written: dict[str, int] = {}
        for line in mod_lines:
            body = _MOD_DECORATION.sub("", line).strip()
            if not _RUNE_PREFIX.match(body):
                continue
            body = _RUNE_PREFIX.sub("", body).strip()
            if (match := _BASE_AFFIX_LIMIT.fullmatch(body)) and int(match[1]) > 0:
                kind = match[2].lower()
                written[kind] = written.get(kind, 0) + int(match[1])
        return {
            kind: amount
            for kind, amount in written.items()
            if 0 < amount <= math.floor(supplied.get(kind, 0) * (1 + rune_effect / 100))
        }

    @staticmethod
    def _matched_affix_limit_changes(matched: Mapping[str, Mapping[str, Any]]) -> dict[str, int]:
        """Apply capacity only from a canonical modifier that actually matched the item.

        The 0.5 global jewel override cannot survive into 1.0: the official patch
        notes retain capacity as explicit Liquid-granted fractured modifiers, and
        PoB 0.25.0 applies their own lines side-by-side.  Arbitrary custom text is
        therefore insufficient; the supplier record must be in ``matched``.
        """
        changes: dict[str, int] = {}
        for rec in matched.values():
            for line in rec.get("data", {}).get("texts") or []:
                match = _BASE_AFFIX_LIMIT.fullmatch(str(line))
                if match:
                    kind = match[2].lower()
                    changes[kind] = changes.get(kind, 0) + int(match[1])
        return {kind: amount for kind, amount in changes.items() if amount}

    def _additional_special_limits(
        self, item_text: str, mod_lines: list[str], sockets: int, rune_effect: float
    ) -> dict[str, int]:
        """Only a named, socketed KB supplier can expand the origin budget (#173).

        Unparsed-by-PoB effects still exist. Conversely an arbitrary custom line,
        another rune's name, or repeated effect text cannot manufacture capacity.
        """
        names = re.findall(r"^Rune:\s*(.+)$", item_text, re.M | re.I)
        if not names or len(names) > sockets:
            return {}
        supplied: dict[str, int] = {}
        for name in names:
            rec = self._runes_by_name.get(name.strip().lower())
            if not rec:
                continue
            for text in set(_mod_texts(rec["data"])):
                if match := _ADDITIONAL_SPECIAL.fullmatch(text):
                    kind = match[2].lower()
                    supplied[kind] = supplied.get(kind, 0) + int(match[1])
        written: dict[str, int] = {}
        for line in mod_lines:
            body = _MOD_DECORATION.sub("", line).strip()
            if not _RUNE_PREFIX.match(body):
                continue
            body = _RUNE_PREFIX.sub("", body).strip()
            if match := _ADDITIONAL_SPECIAL.fullmatch(body):
                kind = match[2].lower()
                written[kind] = written.get(kind, 0) + int(match[1])
        return {
            kind: min(written.get(kind, 0), math.floor(amount * (1 + rune_effect / 100)))
            for kind, amount in supplied.items()
        }

    def _anoint_verdict(self, line: str, category: str | None) -> LineVerdict | None:
        body = _MOD_DECORATION.sub("", line).strip()
        match = re.fullmatch(r"Allocates (.+)", body)
        if match is None or category != "amulet":
            return None
        name = match.group(1).lower()
        notable = self._anoint_passives.get(name) or self._notables.get(name)
        if notable is None:
            return LineVerdict(line, "UNKNOWN", reason="성유 부여 패시브가 KB에 없음")
        acquisition = notable["data"].get("acquisition")
        if acquisition not in {"anointable", "anoint-only"}:
            return LineVerdict(line, "ILLEGAL", reason="성유로 부여할 수 없는 패시브")
        return LineVerdict(
            line, "LEGAL", str(notable["id"]), f"실존하는 성유 부여 패시브 ({acquisition})"
        )

    def _rune_hint(self, mod_lines: list[str]) -> list[str]:
        """접사 칸이 넘쳤을 때, **룬으로도 붙는 줄**이 섞여 있으면 그렇게 말해 준다.

        룬 접두(`{rune}`)를 붙이면 접사 칸 밖으로 빠지는데, 규약을 모르면 오류가
        "접미 4개 — 초과"로만 보여 원인이 룬이라는 단서가 없다. 실측 2026-08-06
        (빌드 회차): 세션이 이 오류를 만나고 **룬 소켓 13칸 중 6칸을 비운 채
        출고**했다 — 냉기 저항 병목이 그대로 남았다. 규약을 아는 사람만 통과하는
        검사는 조용한 손실을 만든다.

        평문 줄은 접사 풀에 **먼저** 매칭되므로 매칭 결과만 봐서는 룬 가능성을 알 수
        없다 — 줄 텍스트로 룬 색인을 다시 조회해야 한다.
        """
        runic = [ln for ln in mod_lines if not _RUNE_PREFIX.match(ln) and self._rune_line(ln)]
        if not runic:
            return []
        sample = "; ".join(ln.strip()[:40] for ln in runic[:2])
        return [
            f"↳ 위 줄 중 {len(runic)}건은 **룬으로도 붙는다**({sample}"
            f"{'…' if len(runic) > 2 else ''}) — 룬으로 쓸 것이면 줄 앞에 `{{rune}}`를 "
            f"붙여라. 접사 칸에서 빠져 이 초과가 해소된다 "
            f"(남는 칸은 check_constraints(exhaustion.sockets)로 확인 — 칸 수 초과는 "
            f"조립·계산이 자동으로 막는다)"
        ]

    def _affix_limits(self, rarity: str, category: str | None) -> tuple[dict[str, int], int, str]:
        """판 규칙의 접사 한도 → ({prefix, suffix} 한도, 총한도, 라벨).

        베이스 category 섹션(예: jewel rare 2/2)이 있으면 그것을, 없으면
        equipment를 쓴다. 개별 공급 모드의 증가는 아이템 매칭 후 별도로 적용한다.
        """
        section = self._affix_caps.get(category or "", {})
        raw = section.get(rarity) if isinstance(section, dict) else None
        label = f"{category} {rarity}"
        if not isinstance(raw, dict):
            section = {}
            raw = self._affix_caps.get("equipment", {}).get(rarity)
            label = f"equipment {rarity}"
        if not isinstance(raw, dict):
            raw = self._FALLBACK_CAPS.get(rarity, self._FALLBACK_CAPS["rare"])
        caps = {"prefix": int(raw["prefixes"]), "suffix": int(raw["suffixes"])}
        total = caps["prefix"] + caps["suffix"]
        return caps, total, label

    def _check_unique(self, item_text: str) -> LegalityReport:
        """유니크 = 고정 모드 아이템. 이름이 KB 유니크에 실존하고 각 모드 줄의
        수치가 KB explicits의 롤 범위 안이면 LEGAL (모드풀 검사 부적용).

        롤이 고정 텍스트가 아닌 고유 주얼 3종(Prism of Belief·Megalomaniac·
        Heart of the Well)은 전용 모듈로 위임한다 — KB 레코드의 플레이스홀더
        ("Specific Skill"·"Allocates Passive Skill"·"[Custom Desecrated …]")는
        실물 아이템 줄과 직접 대조가 불가능하기 때문(사용자 확립 2026-07-31)."""
        lines = [ln.strip() for ln in item_text.strip().splitlines() if ln.strip()]
        name = lines[1] if len(lines) > 1 else ""
        rec = self._uniques.get(name.lower())
        if rec is None:
            return LegalityReport(verdicts=(), errors=(f"KB에 없는 유니크: {name!r}",))
        # ⚠ 여기 **자기만의 5개짜리 목록**이 있었다 — 같은 규칙이 두 벌이면 어긋난다
        # (§0 ④ 판정 주체가 둘이면 어긋난다). 실측 2026-08-10: `_SPEC_LINE_PREFIXES`에
        # `variant:`를 넣어 뒀는데도 유니크 경로가 그걸 안 타서 `Variant:` 두 줄이
        # UNKNOWN으로 찍혔다. `item.the-unborn-lich`는 **변형 12종**이고 변형을 적어야
        # 어느 스킬을 부여받는지 정해지는데, 적으면 비적법이 됐다(§0 ⑤).
        try:
            active_lines = _selected_unique_lines(lines[3:])
        except ValueError:
            return LegalityReport(verdicts=(), errors=("유니크 변형 번호 형식이 잘못됨",))
        mod_lines = [
            ln
            for ln in active_lines
            if not ln.lower().startswith(_SPEC_LINE_PREFIXES) and ln.lower() not in _SPEC_MARKERS
        ]
        special = {
            "prism of belief": self._check_prism,
            "megalomaniac": self._check_megalomaniac,
            "heart of the well": self._check_heart,
        }.get(name.lower())
        if special is not None:
            return special(rec, mod_lines)
        # "(A/B/C)" 선택지 열거(고유 주얼 롤 변형)는 펼쳐서 대조한다
        ranged = [
            e
            for t in rec["data"].get("explicits", []) + rec["data"].get("implicits", [])
            for e in _expand_enum(t)
        ]
        known = [_norm(t) for t in ranged]
        placeholders = any("[" in text and "]" in text for text in rec["data"].get("explicits", []))
        native_ranges = _native_variant_ranges(name, lines, self._root) if placeholders else []
        native_shapes = [_norm(text) for text in native_ranges]
        verdicts: list[LineVerdict] = []
        anoint_count = 0
        for ln in mod_lines:
            anoint = self._anoint_verdict(ln, rec["data"].get("category"))
            if anoint is not None:
                anoint_count += 1
                verdicts.append(anoint)
                continue
            if _norm(ln) not in known:
                if _norm(ln) in native_shapes:
                    if sum(_norm(other) == _norm(ln) for other in mod_lines) > native_shapes.count(
                        _norm(ln)
                    ):
                        verdicts.append(
                            LineVerdict(ln, "ILLEGAL", rec["id"], "선택한 네이티브 옵션 줄 중복")
                        )
                    else:
                        ok, why = _values_in_range(ln, native_ranges)
                        verdicts.append(
                            LineVerdict(
                                ln,
                                "CONDITIONAL" if ok else "ILLEGAL",
                                rec["id"],
                                "핀된 네이티브 유니크의 해당 선택/롤 범위와 일치; 게임 가용성 별도"
                                if ok
                                else f"네이티브 선택 롤 범위 밖: {why}",
                            )
                        )
                    continue
                # **유니크에도 룬 소켓이 있다.** 고정 모드에 없다고 UNKNOWN으로 끝내면
                # 유니크 무기·방어구의 룬 계획이 조립 게이트를 통과하지 못한다 —
                # 실측 2026-08-05: `Gain 5% of Damage as Extra Damage of all Elements`가
                # 그렇게 막혔다. 일반 아이템 경로에는 이미 있는 폴백을 여기에도 둔다.
                rune = self._rune_line(ln)
                verdicts.append(
                    rune
                    if rune is not None
                    else LineVerdict(ln, "UNKNOWN", reason="유니크 고정 모드에도 룬 풀에도 없음")
                )
                continue
            ok, why = _values_in_range(ln, ranged)
            verdicts.append(
                LineVerdict(ln, "LEGAL", rec["id"])
                if ok
                else LineVerdict(ln, "ILLEGAL", rec["id"], f"롤 범위 밖: {why}")
            )
        errors = (
            ("성유 중복 — 목걸이당 Allocates 부여는 1개만 허용(anoint-rules)",)
            if anoint_count > 1
            else ()
        )
        return LegalityReport(verdicts=tuple(verdicts), errors=errors)

    def _family_exclusion_errors(self, matched: dict[str, dict[str, Any]]) -> list[str]:
        """group을 넘어 배타인 계열 검사 — 규칙은 `board-rules.json::family_exclusion`."""
        rule = self._rules.get("family_exclusion") or {}
        pattern = str(rule.get("match") or "")
        if not pattern:
            return []
        wanted = {str(a) for a in (rule.get("scope") or {}).get("affix_types") or ()}
        matcher = re.compile(pattern, re.I)
        hits = [
            rec
            for rec in matched.values()
            if (not wanted or rec["data"].get("affix_type") in wanted)
            and any(matcher.search(text) for text in _mod_texts(rec["data"]))
        ]
        if len(hits) < 2:
            return []
        names = ", ".join(sorted(str(r["id"]) for r in hits))
        return [f"계열 배타 위반 — {rule.get('rule', '')} ({len(hits)}개: {names})"]

    def _rune_line(self, line: str) -> LineVerdict | None:
        """이 문구가 **룬으로** 붙일 수 있는 것인가 (유니크·일반 공통 판정).

        룬은 접사와 별개 축이라 아이템 희귀도와 무관하게 소켓에 들어간다.

        ⚠ `{rune}` 접두를 **여기서 벗긴다** (백로그 #56). 일반 아이템 경로는
        `_check_line`이 미리 벗기지만 유니크 경로는 원문 그대로 넘겨서, 규약대로
        `{rune}+12 to Intelligence`라고 적으면 정규화 키가 어긋나
        `UNKNOWN: 유니크 고정 모드에도 룬 풀에도 없음`이 났다 — 표기법을 지킨
        쪽이 거부당한 것이다. 그래서 한 회차가 **룬 4칸을 비워 뒀다**(#33이 그 축을
        DPS +69.6%로 재 뒀는데도). 금지하려면 대안 경로가 통해야 한다(철칙 5 따름정리).
        """
        line = _MOD_DECORATION.sub("", _RUNE_PREFIX.sub("", line, count=1)).strip()
        for cand in self._mods.get(_norm(line), []):
            if "rune" in (cand.get("data") or {}).get("origins", []):
                return LineVerdict(
                    line,
                    "CONDITIONAL",
                    str(cand["id"]),
                    "고정 모드는 아니지만 **룬으로는 가능** — 유니크에도 룬 소켓이 있다. "
                    "칸 수 자체는 조립·계산이 **자동으로** 검사한다(#120) — 남는 칸은 "
                    "check_constraints(exhaustion.sockets)로 본다" + _rune_value_note(line, cand),
                )
        return None

    def _check_prism(self, rec: dict[str, Any], mod_lines: list[str]) -> LegalityReport:
        """Prism of Belief: "+N to Level of all <스킬> Skills" 1줄 (+Corrupted).

        N은 1~3, <스킬>은 실존 스킬 젬(KB Skill 레코드) ∩ PoB prism 변형 풀
        (Generated.lua 제외 규칙 재현 — support·hidden·fromItem(무기 부여)·
        fromTree·excludedGems 제외, pob/gempool.py)."""
        from pok.pob.gempool import prism_gem_names
        from pok.pob.versions import resolve_snapshot

        pool = prism_gem_names(str(resolve_snapshot(self._root).src_dir))
        verdicts: list[LineVerdict] = []
        errors: list[str] = []
        rolls = 0
        for ln in mod_lines:
            if ln.lower() == "corrupted":
                verdicts.append(LineVerdict(ln, "LEGAL", rec["id"]))
                continue
            m = re.fullmatch(r"\+(\d+) to Level of all (.+) Skills", ln)
            if m is None:
                verdicts.append(LineVerdict(ln, "UNKNOWN", reason="Prism of Belief 모드 형식 아님"))
                continue
            rolls += 1
            level, skill = int(m.group(1)), m.group(2)
            if not 1 <= level <= 3:
                verdicts.append(
                    LineVerdict(ln, "ILLEGAL", rec["id"], f"롤 범위 밖: +{level} (허용 +1~+3)")
                )
            elif skill not in pool:
                verdicts.append(
                    LineVerdict(
                        ln,
                        "ILLEGAL",
                        rec["id"],
                        f"{skill!r}: PoB prism 풀 밖 (서포트·숨김·무기/트리 부여 제외 규칙)",
                    )
                )
            elif skill.lower() not in self._skills:
                verdicts.append(
                    LineVerdict(
                        ln,
                        "UNKNOWN",
                        rec["id"],
                        f"{skill!r}: KB Skill 레코드 없음 (PoB 풀엔 존재 — KB 커버리지 확인 필요)",
                    )
                )
            else:
                verdicts.append(
                    LineVerdict(ln, "LEGAL", rec["id"], "실존 스킬 젬 (KB Skill ∩ PoB prism 풀)")
                )
        if rolls != 1:
            errors.append(f"스킬 레벨 줄 {rolls}개 — 정확히 1줄이 롤된다")
        return LegalityReport(verdicts=tuple(verdicts), errors=tuple(errors))

    def _check_megalomaniac(self, rec: dict[str, Any], mod_lines: list[str]) -> LegalityReport:
        """Megalomaniac: named passive allocations, including anoint-only sockets.

        The KB's single kind is not an eligibility flag. A real Megalomaniac
        can grant Zarokh's Gift (jewel-socket/anoint-only). The pinned PoB
        generator's notable filter must not be treated as game exclusion proof.
        롤은 랜덤 — LEGAL 대신 CONDITIONAL로 조달 가정(트레이드 전제)을 기록에
        남긴다 (validation.json lines에 그대로 실린다)."""
        verdicts: list[LineVerdict] = []
        errors: list[str] = []
        allocs = 0
        for ln in mod_lines:
            if ln.lower() == "corrupted":
                verdicts.append(LineVerdict(ln, "LEGAL", rec["id"]))
                continue
            m = re.fullmatch(r"Allocates (.+)", ln)
            if m is None:
                verdicts.append(LineVerdict(ln, "UNKNOWN", reason="Megalomaniac 모드 형식 아님"))
                continue
            allocs += 1
            name = m.group(1).lower()
            notable = self._anoint_passives.get(name) or self._notables.get(name)
            if notable is None:
                verdicts.append(
                    LineVerdict(ln, "UNKNOWN", rec["id"], f"{m.group(1)!r}: 부여 패시브 미확인")
                )
            elif notable["data"].get("ascendancy"):
                verdicts.append(
                    LineVerdict(
                        ln, "ILLEGAL", notable["id"], "어센던시 노터블 — Megalomaniac 풀 밖"
                    )
                )
            elif notable["data"].get("acquisition") not in {"anointable", "anoint-only"}:
                verdicts.append(
                    LineVerdict(
                        ln,
                        "ILLEGAL",
                        notable["id"],
                        "성유 획득 경로가 확인되지 않은 패시브 — 조달 경로 확인 필요",
                    )
                )
            else:
                verdicts.append(
                    LineVerdict(
                        ln,
                        "CONDITIONAL",
                        notable["id"],
                        "랜덤 롤 조달 가정(트레이드 전제) — 실존 부여 패시브(성유 경로 보유)",
                    )
                )
        if allocs not in (2, 3):
            errors.append(f"Allocates 줄 {allocs}개 — 2~3개여야 함")
        return LegalityReport(verdicts=tuple(verdicts), errors=tuple(errors))

    def _check_heart(self, rec: dict[str, Any], mod_lines: list[str]) -> LegalityReport:
        """Heart of the Well: 훼손 선택 풀에서 접두 2·접미 2를 **선택**한다.

        풀 = KB origins "heart-of-the-well" (ModVeiled.lua UniqueHeart* 수록분,
        kb/ingest/heart_mods.py). 수치는 티어 범위 대조, 접두/접미 각 2개 한도,
        같은 group 중복 금지, weight 0(스폰 불가) 거부."""
        verdicts: list[LineVerdict] = []
        errors: list[str] = []
        counts = {"prefix": 0, "suffix": 0}
        groups: dict[str, str] = {}
        for ln in mod_lines:
            candidates = self._heart.get(_norm(ln), [])
            if not candidates:
                verdicts.append(
                    LineVerdict(ln, "UNKNOWN", reason="Heart of the Well 훼손 풀에 없음")
                )
                continue
            reasons: list[str] = []
            verdict: LineVerdict | None = None
            for cand in candidates:
                d = cand["data"]
                ok, why = _values_in_range(ln, d.get("texts", []))
                if not ok:
                    reasons.append(f"{cand['id']}: {why}")
                    continue
                weights = d.get("spawn_weights", {})
                if not any(v > 0 for v in weights.values()):
                    reasons.append(f"{cand['id']}: 스폰 불가 (weight 0)")
                    continue
                affix = str(d.get("affix_type"))
                if affix in counts:
                    counts[affix] += 1
                g = d.get("group")
                if g:
                    if g in groups:
                        errors.append(f"group 중복: {g} ({groups[g]} vs {cand['id']})")
                    groups[g] = cand["id"]
                verdict = LineVerdict(ln, "LEGAL", cand["id"], "훼손 선택 풀 (아이템 자체 제공)")
                break
            verdicts.append(
                verdict
                if verdict is not None
                else LineVerdict(ln, "ILLEGAL", reason=" / ".join(reasons))
            )
        for affix, n in counts.items():
            if n > 2:
                errors.append(f"{affix} {n}개 — Heart of the Well 한도 2 초과")
        return LegalityReport(verdicts=tuple(verdicts), errors=tuple(errors))

    def _near_texts(self, line: str, limit: int = 3) -> list[str]:
        """정규화 키가 안 맞을 때 표기 확인용 근접 후보 (토큰 유사도 상위 N).

        UNKNOWN의 흔한 원인은 KB 부재가 아니라 **표기 차이**다(실증 2026-08-02:
        "+N to maximum Spirit" vs 정본 "+N to Spirit"). 후보를 보여주면 호출자가
        오타·표기를 스스로 교정할 수 있다.
        """
        want = {t for t in re.findall(r"[a-z]+", _norm(line)) if len(t) > 2}
        if not want:
            return []
        scored: list[tuple[float, str]] = []
        for key in self._mods:
            got = {t for t in re.findall(r"[a-z]+", key) if len(t) > 2}
            if not got:
                continue
            overlap = len(want & got)
            if overlap:
                scored.append((overlap / len(want | got), key))
        scored.sort(key=lambda s: (-s[0], s[1]))
        return [key for score, key in scored[:limit] if score >= 0.34]

    def _rune_value_verdict(
        self,
        line: str,
        runes: list[dict[str, Any]],
        sockets: int,
        rune_effect: float,
    ) -> LineVerdict:
        """룬 줄의 **수치**가 실제 룬 값으로 설명되는가 (백로그 #31).

        문구가 룬 풀에 있는지만 보고 통과시켜 왔다 — 값 범위를 안 봤다. 실측 2026-08-09:
        `150% increased Spell Damage`(실제 룬 30%)가 **5배**인 채 통과했다. 일반 접사에는
        티어 범위 검사가 있는데 **룬에만 없었다**.

        상한 = 룬 1개 값 * 소켓 수 * (1 + `increased effect of Socketed Runes`/100).
        같은 룬을 여러 칸에 박는 것이 정상 운용이라 소켓 수를 곱한다. 소켓 수를 모르면
        (선언이 없으면) **판정하지 않는다** — 모르는 것을 위반이라 말하지 않는다.
        """
        written = [float(x) for x in _NUM.findall(line)]
        pool = [
            float(v)
            for rune in runes
            for lines in ((rune.get("data") or {}).get("per_slot") or {}).values()
            for text in lines
            if _norm(text) == _norm(line)
            for v in _NUM.findall(text)
        ]
        base_verdict = LineVerdict(
            line,
            "LEGAL",
            modifier_id=str(runes[0]["id"]),
            reason="룬 부여 — 칸 수는 조립·계산이 자동 검사한다(#120)",
        )
        if not written or not pool or sockets <= 0:
            return base_verdict
        ceiling = max(pool) * sockets * (1.0 + rune_effect / 100.0)
        if max(written) <= ceiling + 1e-6:
            return base_verdict
        return LineVerdict(
            line,
            "ILLEGAL",
            modifier_id=str(runes[0]["id"]),
            reason=(
                f"룬 값이 설명되지 않는다 — 적힌 {max(written):g} > 상한 {ceiling:g} "
                f"(룬 1개 {max(pool):g} * 소켓 {sockets} * 룬 효과 +{rune_effect:g}%). "
                f"소켓 수나 `increased effect of Socketed Runes`를 아이템에 적었는지 확인할 것"
            ),
        )

    def _check_line(
        self,
        line: str,
        base: dict[str, Any] | None,
        ilvl: int,
        *,
        suffix_effect: float = 0.0,
        prefix_effect: float = 0.0,
        sockets: int = 0,
        rune_effect: float = 0.0,
        catalyst: str = "",
        catalyst_quality: float = 0.0,
        only_ids: frozenset[str] | None = None,
    ) -> LineVerdict:
        # `{custom}`은 사용자가 **규격 밖인 걸 알고** 넣은 줄이다(PoB `Craft()`도 이것만
        # 보존한다, L1698). "KB에 없다"와 섞으면 진짜 미수록 신호가 묽어진다.
        if "{custom}" in line.lower():
            body = _MOD_DECORATION.sub("", _CUSTOM_PREFIX.sub("", line, count=1), count=1).strip()
            if any("{" + origin + "}" in line.lower() for origin in ("crafted", "desecrated")):
                return self._check_line(
                    body,
                    base,
                    ilvl,
                    only_ids=only_ids,
                    suffix_effect=suffix_effect,
                    prefix_effect=prefix_effect,
                    sockets=sockets,
                    rune_effect=rune_effect,
                    catalyst=catalyst,
                    catalyst_quality=catalyst_quality,
                )
            candidates = self._mods.get(_norm(body), [])
            for rec in self._custom_corruptions.get(_norm(body), []):
                data = rec["data"]
                if (
                    int(data.get("ilvl", 1)) <= ilvl
                    and (base is None or _fits_base(data, base))
                    and _values_in_range(body, data.get("texts", []))[0]
                ):
                    # A compatible corruption is a real alternative acquisition
                    # route. It occupies no prefix/suffix or Desecrated budget.
                    return LineVerdict(
                        line,
                        "CONDITIONAL",
                        reason=f"검증된 타락 모드 범위·베이스: {rec['id']} — 타락 획득 경로 필요",
                    )
            special = [c for c in candidates if special_affix_origin(c["data"])]
            ordinary = [
                c
                for c in candidates
                if c["data"].get("affix_type") in {"prefix", "suffix"}
                and not special_affix_origin(c["data"])
                and (base is None or _fits_base(c["data"], base))
                and _values_in_range(body, c["data"].get("texts", []))[0]
            ]
            if special and not ordinary:
                # optimize_rare represents KB Desecrated affixes as {custom} because
                # they have no native PoB key. That syntax must not erase their
                # origin, affix slot, group, value, or item-level checks (#173).
                return self._check_line(
                    body,
                    base,
                    ilvl,
                    only_ids=frozenset(str(c["id"]) for c in special),
                    suffix_effect=suffix_effect,
                    prefix_effect=prefix_effect,
                    sockets=sockets,
                    rune_effect=rune_effect,
                    catalyst=catalyst,
                    catalyst_quality=catalyst_quality,
                )
            return LineVerdict(
                line,
                "CONDITIONAL",
                reason=(
                    "사용자가 **의도적으로 넣은** 커스텀 줄 — 규격 밖임을 알고 넣은 것이라 "
                    "미수록(UNKNOWN)과 구분한다. 수치는 검증되지 않는다"
                    + _custom_hint(self._mods, body)
                ),
            )
        # PoB는 룬 부여 줄을 `{rune}` 접두로 표기한다. 룬은 일반 접사와 **다른 풀**이라
        # 접두를 무시하면 동명 접사에 먼저 매칭돼 "티어 범위 밖"으로 오판한다
        # (실측 2026-08-05: 룬 16줄이 전부 UNKNOWN·오판이었다).
        # 장식 접두를 먼저 벗긴다 — `{rune}`·`{custom}`은 **의미**가 있어 위에서 이미
        # 갈랐고, 나머지는 표기라 매칭 전에 떼어야 한다.
        line = _MOD_DECORATION.sub("", line, count=1).strip()
        rune_line = bool(_RUNE_PREFIX.match(line))
        if rune_line:
            line = _RUNE_PREFIX.sub("", line, count=1).strip()
        candidates = self._mods.get(_norm(line), [])
        if only_ids is not None:
            # 연속 줄 묶음이 이 줄을 선점했다 (#118) — **그 묶음의 모드들로만** 본다.
            # 좁히지 않으면 동명 단독 접사가 잡혀 묶음 선점이 무의미해진다.
            # ⚠ `or candidates` 폴백은 두지 않는다 — 두면 선점이 조용히 무효가 되어
            #    「고쳤는데 그대로」가 된다. 묶음이 잡혔는데 후보가 없으면 그건 정본 쪽
            #    문제이므로 UNKNOWN으로 드러나야 한다.
            candidates = [c for c in candidates if str(c["id"]) in only_ids]
        if rune_line:
            # 룬 줄은 룬 풀에서만 찾는다 — 티어 범위는 룬에 적용되지 않는다(고정값)
            runes = [c for c in candidates if "rune" in (c.get("data") or {}).get("origins", [])]
            if runes:
                return self._rune_value_verdict(line, runes, sockets, rune_effect)
            return LineVerdict(
                line, "UNKNOWN", reason="`{rune}` 표기지만 룬 풀에 일치 없음 — 표기 확인 필요"
            )
        if not candidates:
            near = self._near_texts(line)
            hint = (
                f" — 표기 확인 후보: {'; '.join(near)}"
                if near
                else " (근접 후보 없음 — 실제 미수록일 수 있다)"
            )
            # UNKNOWN은 "KB 부재"가 아니라 "매칭 실패"다 — 표기 차이가 흔한 원인이므로
            # 근접 후보를 함께 돌려줘 오진(KB 갭으로 단정)을 구조적으로 막는다 (2026-08-02).
            return LineVerdict(line, "UNKNOWN", reason=f"KB에 일치하는 모드 텍스트 없음{hint}")
        reasons: list[str] = []
        conditional: LineVerdict | None = None  # LEGAL 후보가 뒤에 있을 수 있다 — 즉시 반환 금지
        for rec in candidates:
            d = rec["data"]
            ok, why = _values_in_range(line, d.get("texts", []))
            note = ""
            # 접사 효과 선반영: 표시 수치 = 롤 x (1+효과/100) — 상한 확장 재검사. 효과 줄은
            # 주얼 풀의 Local 모드(LocalSuffixEffect·LocalPrefixEffect)라 **같은 아이템(주얼)
            # 풀의 접사**에만 적용한다 — 동일 텍스트의 장비 티어는 확장 금지.
            # ⛔ 주얼 여부는 `origins`만이 아니다(#156). 신성모독 주얼 접미 `of the Abyss`
            #    ((1-2)% increased Strength, `scope="jewel"`)가 54% 효과 아래 3%로 표시된 것을
            #    「수치 [3.0]가 티어 범위 밖」으로 거짓 거부했다(실측 2026-09-09 — 사용자가
            #    원인을 짚었다). 일반 접미 209건이 통과하니 「지원된다」로 읽혀 안 드러나던 갭.
            effect, effect_label = _affix_effect(d, suffix_effect, prefix_effect)
            if not ok and effect > 0 and _is_jewel_mod(d):
                ok, why = _values_in_range(
                    line,
                    d.get("texts", []),
                    hi_scale=1.0 + effect / 100.0,
                    scale_label=effect_label,
                )
                if ok:
                    note = f"{effect_label} {effect:g}% 반영 상한"
            rounding_assumed = False
            if not ok and catalyst:
                # 촉매는 접사 수치를 **실제로** 올린다 — `Craft()`가 `getCatalystScalar`를
                # `applyRange`에 태운다(L1723). 검사기가 이걸 모르면 **정상 아이템을
                # 티어 범위 밖으로 찍는다** — 실측 2026-08-09: 사용자 정본 목걸이의
                # `50% increased Evasion Rating`(Sibilant 40)이 그렇게 ILLEGAL이 됐다.
                scalar = catalyst_scalar(catalyst, catalyst_quality, d.get("mod_tags") or [])
                label = f"촉매 {catalyst} {catalyst_quality:g}%"
                if scalar > 1.0:
                    ok, why = _values_in_range(
                        line, d.get("texts", []), hi_scale=scalar, scale_label=label
                    )
                    if ok:
                        note = f"{label} 반영 상한"
                    else:
                        # ⛔ **끝수 처리가 미확정이다** (#116). 티어 상한 x 배율이 정수가
                        #    아닐 때 게임이 내리는지 반올림하는지에 따라 한 칸이 갈린다 —
                        #    예: +3 x 1.20 = 3.6 → 내림 3 · 반올림 4.
                        #    PoB는 **내림**이고(`ItemTools.lua:48` floorSymmetric),
                        #    사용자 기억은 반올림이며 웹에서 확정하지 못했다(2026-08-24).
                        #    ⚠ 어느 쪽으로든 박으면 반대 방향 결함이 난다 — 올리면 없는
                        #    아이템을 통과시키고(#115 형태), 내리면 정상을 거부해
                        #    **ILLEGAL 목록을 통째로 무시하게** 만든다(#27이 막으려던 것).
                        #    그래서 그 한 칸만 `CONDITIONAL`로 가르고 가정을 표기한다.
                        ok_round, _ = _values_in_range(
                            line, d.get("texts", []), hi_scale=scalar, round_up=True
                        )
                        #    ⚠ 여기서 바로 통과시키면 **ilvl·스폰 검사를 건너뛴다** —
                        #    실측: 양손무기 전용 +4 티어가 목걸이에서 통과했다. 흐름을
                        #    끊지 말고 표식만 세워 아래 검사를 그대로 받게 한다.
                        if ok_round:
                            ok = True
                            rounding_assumed = True
                            note = f"{label} 반영 상한(끝수 미확정)"
            if not ok:
                reasons.append(f"{rec['id']}: {why}")
                continue
            if int(d.get("ilvl", 1)) > ilvl:
                reasons.append(f"{rec['id']}: 요구 ilvl {d['ilvl']} > 아이템 {ilvl}")
                continue
            if base is not None:
                # 스폰 가중치는 **모드 목록 순서로 처음 맞는 태그**가 정한다 (#149) — `any(양수)`는
                # `boots 0`을 `dex_armour 1`이 덮어 회피 신발에 못 붙는 하이브리드를 통과시켰다.
                if (_spawn_weight(d, base) or 0) > 0:
                    if rounding_assumed:
                        return _rounding_verdict(line, rec["id"], label)
                    return LineVerdict(line, "LEGAL", rec["id"], note)
                routes = [a for a in d.get("acquisition", []) if a not in _CRAFT_EQUIVALENT]
                if routes:
                    fit, why_unfit = _route_base_fit(d, base)
                    if not fit:
                        reasons.append(
                            f"{rec['id']}: 경로({', '.join(routes)}) 있으나 베이스 부적합"
                            f" — {why_unfit}"
                        )
                        continue
                    reason = f"경로 한정: {', '.join(routes)}"
                    conditional = conditional or LineVerdict(
                        line, "CONDITIONAL", rec["id"], f"{reason} / {note}" if note else reason
                    )
                    continue
                reasons.append(f"{rec['id']}: 이 베이스에 스폰 불가 (weight 0·경로 없음)")
                continue
            if rounding_assumed:
                return _rounding_verdict(line, rec["id"], label)
            return LineVerdict(line, "LEGAL", rec["id"], note)
        if conditional is not None:
            return conditional
        # 접사로는 못 붙지만 **룬 풀에 같은 문구가 있으면** 룬으로는 가능하다.
        # PoB 표기는 `{rune}` 접두인데 손으로 아이템을 쓸 때는 그걸 모르므로, 접두
        # 없는 룬 문구가 일반 접사에 매칭돼 "티어 범위 밖"으로 거부되고 접사 한도까지
        # 잡아먹었다 — 실측 2026-08-05: 그 때문에 룬 17칸을 조립본에서 빼야 했고
        # 전달 PoB가 실제치를 과소평가했다(DPS -6.6%·EHP -6.9%).
        runes = [c for c in candidates if "rune" in (c.get("data") or {}).get("origins", [])]
        if runes:
            return LineVerdict(
                line,
                "CONDITIONAL",
                str(runes[0]["id"]),
                "접사로는 불가하나 **룬으로는 가능** — PoB 표기는 `{rune}` 접두다. "
                "칸 수 자체는 조립·계산이 **자동으로** 검사한다(#120) — 남는 칸은 "
                "check_constraints(exhaustion.sockets)로 본다" + _rune_value_note(line, runes[0]),
            )
        return LineVerdict(line, "ILLEGAL", reason=" / ".join(reasons))


def _route_base_fit(d: dict[str, Any], base: dict[str, Any]) -> tuple[bool, str]:
    """비크래프팅 경로(essence·liquid·desecration 등)가 이 베이스에 적용 가능한가 (#34).

    "경로 존재"만으로 CONDITIONAL을 주지 않는다 — 반증 가능한 신호를 순서대로 대조:
    ① spawn_weights의 명시 클래스 키(값 무관 — C-2 "weight 0 ≠ 죽은 모드":
       0은 화폐 크래프팅 불가·클래스 호환의 표기다. 예: liquid 주얼 모드 {"jewel": 0})
    ② applicable_pages (poe2db 페이지명 — 베이스 category·영문명과 대조)
    ③ scope (equipment | jewel | waystone)
    신호가 전혀 없으면 반증 불가 → 적용 가능으로 두고 CONDITIONAL을 유지한다.
    """
    if not _consumable_pool_fits(d, base):
        return False, "플라스크·호신부 전용 접사 풀 밖 베이스"
    base_data = base.get("data", {})
    tags = {t for t in base_data.get("spawn_tags", {}) if t != "default"}
    explicit = {k for k in d.get("spawn_weights", {}) if k != "default"}
    if explicit:
        if tags & explicit:
            return True, ""
        return False, f"클래스 타깃({', '.join(sorted(explicit))}) 밖 베이스"
    category = str(base_data.get("category", ""))
    name = str(base.get("name", {}).get("en", "")).lower()
    pages = d.get("applicable_pages")
    if pages:
        # item_class가 있으면 페이지 슬러그 조인(정본 kb.item_classes)이 결정적이다
        # — 문자열 휴리스틱은 Staves·Foci 같은 불규칙 복수에서 틀렸다(실측 2026-08-06).
        item_class = str(base_data.get("item_class") or "")
        if item_class:
            from pok.kb.item_classes import page_matches_class

            if any(page_matches_class(str(p), item_class) for p in pages):
                return True, ""
            # ⛔ 조인 실패를 **즉시 거부로 만들지 않는다** (#157). `applicable_pages`는 축이
            #    둘이다 — 장비는 클래스 페이지(`Bows`·`Staves`)라 조인이 맞지만, 주얼은
            #    **베이스명**(`Diamond`·`Emerald`·`Ruby`·`Sapphire`)이고 주얼 베이스는 전부
            #    `item_class: "Jewel"`이라 조인이 구조적으로 항상 실패한다. 단락시키니 아래
            #    이름 대조에 영영 못 갔고, 「목록에 Emerald가 있는데 밖」이라는 거부가 주얼
            #    대상 접사 전량에 났다(실측 2026-09-09, 신성모독 `of the Abyss`).
            #    ⚠ 느슨한 부분 문자열 대조(`p in name`)로 넘기지 않는다 — 조인이 옳게 거부한
            #    장비(예: `Rings` 페이지 vs 이름에 ring이 든 방어구)를 다시 통과시킨다.
            #    **정확 일치**만 본다: 주얼의 페이지는 베이스명 그대로다.
            exact = {str(p).lower().replace("_", " ") for p in pages}
            if name in exact or (category and category in exact):
                return True, ""
            pages_s = ", ".join(map(str, pages))
            return False, f"applicable_pages({pages_s}) 밖 베이스({item_class})"
        for page in pages:
            p = str(page).lower().replace("_", " ").rstrip("s")
            if p and (p in name or name in p or (category and (category in p or p in category))):
                return True, ""
        pages_s = ", ".join(map(str, pages))
        return False, f"applicable_pages({pages_s}) 밖 베이스({category or name})"
    scope = str(d.get("scope", ""))
    if scope:
        kind = category if category in ("jewel", "waystone") else "equipment"
        if scope != kind:
            return False, f"scope {scope} ≠ 베이스 종류 {kind}"
    return True, ""


def parse_catalyst(text: str) -> tuple[str, float]:
    """`Catalyst:` + `CatalystQuality:` → (촉매 이름 소문자, 퀄리티). 없으면 ("", 0.0).

    촉매는 **접사 수치를 실제로 올린다** — `Item.lua::Craft`가 `getCatalystScalar`를
    태워 `applyRange`에 넘긴다(L1723). 실측 2026-08-09(사용자 정본 목걸이, Sibilant):
    퀄리티 0 → 주문 피해 30% · 20 → **36%** · 40 → **42%**. 검사기가 이걸 모르면
    정상 아이템을 "티어 범위 밖"으로 찍는다.
    """
    name, quality = "", 0.0
    for line in text.splitlines():
        low = line.strip().lower()
        if low.startswith("catalyst:"):
            name = line.split(":", 1)[1].strip().lower()
        elif low.startswith("catalystquality:"):
            with contextlib.suppress(ValueError):
                quality = float(line.split(":", 1)[1].strip())
    return name, quality


def catalyst_scalar(catalyst: str, quality: float, mod_tags: Sequence[str]) -> float:
    """모드 태그가 촉매 태그와 겹치면 `(100 + quality)/100`, 아니면 1.0 (`Item.lua:32~57`)."""
    tags = _CATALYST_TAGS.get(catalyst)
    if not tags or not mod_tags:
        return 1.0
    if tags & {str(tag).lower() for tag in mod_tags}:
        return (100.0 + quality) / 100.0
    return 1.0


def _parse_item(
    text: str, *, base_names: Sequence[str] = ()
) -> tuple[str, str, int, list[str], int, float]:
    """buildxml.ItemSpec.text 형식 파서 (우리가 생성하는 형식 — 엄격).

    반환에 **소켓 수·룬 효과**가 포함된다 — 룬 값 검증(#31)의 분모다.
    """
    lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
    if not lines or not lines[0].lower().startswith("rarity:"):
        raise ValueError("첫 줄이 'Rarity:' 가 아님")
    rarity = lines[0].split(":", 1)[1].strip().lower()
    known_bases = {name.lower(): name for name in base_names}
    magic_base = None
    if rarity == "magic" and len(lines) > 1:
        # Preserve the legacy name+base form. Native MAGIC may put the base
        # (with prefix/suffix names) on the name line instead: Item.lua:386.
        explicit_base = len(lines) > 2 and lines[2].lower() in known_bases
        if not explicit_base:
            for name in sorted(known_bases, key=len, reverse=True):
                if re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", lines[1], re.I):
                    magic_base = known_bases[name]
                    break
            if magic_base is None and (
                len(lines) == 2
                or lines[2].lower().startswith(_SPEC_LINE_PREFIXES)
                or lines[2].lower() in _SPEC_MARKERS
            ):
                magic_base = lines[1]
    if rarity == "normal" or magic_base is not None:
        base_name, rest = magic_base or lines[1], lines[2:]
    else:
        if len(lines) < 3:
            raise ValueError("이름·베이스 줄 부족")
        base_name, rest = lines[2], lines[3:]
    # ⚠ PoB 정본(`BuildRaw`)에는 `Item Level:` 줄이 **없다** — `LevelReq:`만 쓴다.
    # 1로 두면 고티어 접사가 전부 "요구 ilvl 초과"로 찍힌다: 실측 2026-08-09, 명세로
    # 생성한 목걸이에서 `IncreasedEvasionRatingPercent7`((45-50)%, 실제 50%)이 그렇게
    # ILLEGAL이 됐다. `LevelReq:`가 있으면 거기서 유도한다 — PoB 자신의 관계식이
    # `LevelReq = max(base.req.level, floor(mod.level * 0.8))`(`Craft` L1722)이므로
    # **모드 레벨 상한 ≈ LevelReq / 0.8**이다. 둘 다 없으면 예전대로 1(보수적).
    ilvl = 1
    level_req = 0
    sockets = 0
    rune_effect = 0.0
    mod_lines: list[str] = []
    for ln in rest:
        low = ln.lower()
        if low.startswith("sockets:"):
            # `Sockets: S S S S S` — 칸 하나가 토큰 하나다
            sockets = len(ln.split(":", 1)[1].split())
        elif match := _RUNE_EFFECT.search(ln):
            rune_effect = max(rune_effect, float(match.group(1)))
        if low.startswith("item level:"):
            ilvl = int(ln.split(":", 1)[1].strip())
        elif low.startswith("levelreq:"):
            with contextlib.suppress(ValueError):
                level_req = int(float(ln.split(":", 1)[1].strip()))
        elif low.startswith(_SPEC_LINE_PREFIXES) or low in _SPEC_MARKERS:
            # PoB의 **스펙 줄·표식**이지 모드가 아니다. `Sockets:`·`Rune:`·`Radius:`는
            # `Item.lua:570-580`이 읽는 선언이고 `Corrupted`는 표식이다. 모드로 판정하면
            # **정상 빌드가 비적법으로 찍히고**, 그러면 경고가 신호를 잃는다 —
            # 실측 2026-08-09: 진짜 실격 4건과 이 오탐 6건이 한 목록에 섞여 나왔다(#30).
            #
            # `implicits:` 헤더도 같다 — render_unique가 내는 형식(PoB 허용)이 UNKNOWN으로
            # 판정돼 is_legal을 오염시켰다(실측 2026-08-06). 개수만 버리고 뒤따르는
            # 암묵 모드 줄 자체는 여전히 모드로 검사한다.
            continue
        else:
            mod_lines.append(ln)
    if ilvl == 1 and level_req:
        # `LevelReq = floor(mod.level * 0.8)`의 역산 — **올림**이다. 실측 2026-08-09:
        # `IncreasedEvasionRatingPercent7`은 level 77이고 floor(77*0.8) = **61**이라
        # 사용자 정본의 `LevelReq: 61`과 맞는다. 내림을 쓰면 76이 나와 그 접사를
        # 1 차이로 거부한다(만들다 실제로 걸렸다).
        ilvl = math.ceil(level_req / 0.8)
    return rarity, base_name, ilvl, mod_lines, sockets, rune_effect


def _rounding_verdict(line: str, mod_id: str, label: str) -> LineVerdict:
    """끝수 한 칸이 갈리는 줄 — 통과시키되 **무엇을 가정했는지 적는다** (#116).

    확정 경로: 인게임에서 티어 상한 x 배율이 정수가 아닌 접사 하나를 촉매로 올려
    표시값을 확인하면 끝난다. 그때 이 분기를 지우고 한쪽으로 박으면 된다.
    """
    return LineVerdict(
        line,
        "CONDITIONAL",
        mod_id,
        reason=(
            f"{label} 상한의 **끝수 처리 미확정** — 내림이면 범위 밖, 반올림이면 성립한다. "
            "PoB는 내림(`ItemTools.lua:48`), 인게임은 미확인(#116). "
            "이 값을 설계 근거로 쓰기 전에 인게임 확인 필요"
        ),
    )


def _values_in_range(
    line: str,
    texts: list[str],
    *,
    hi_scale: float = 1.0,
    scale_label: str = "접미어 효과",
    round_up: bool = False,
) -> tuple[bool, str]:
    """줄의 수치들이 어느 한 티어 텍스트의 범위 안에 있는지.

    hi_scale > 1 은 접미어 효과 선반영(주얼): 표시 수치가 롤 x 배율이므로 범위
    상한만 배율만큼 확장해 대조한다 (하한은 유지 — 미적용 표기도 통과 허용).

    `round_up`은 **끝수 처리가 미확정인 축**을 위한 것이다 (#116). 배율을 곱한 상한이
    정수가 아닐 때 게임이 내리는지 올리는지에 따라 한 칸이 갈린다 — 예: 티어 상한 +3에
    촉매 20%면 3.6이고, 내림이면 3 · 반올림이면 4다. 확정 전까지 **양쪽을 다 계산해
    호출자가 `CONDITIONAL`로 가를 수 있게** 한다.
    """
    # PoB raw preserves roll ranges. Both endpoints must fit the same tier;
    # counting their two numbers as two separate stats rejects our own output.
    line_ranges = []
    for token in _NUM.findall(line):
        span = _RANGE.fullmatch(token)
        line_ranges.append(
            (float(span.group(1)), float(span.group(2))) if span else (float(token), float(token))
        )
    for text in texts:
        if _norm(text) != _norm(line):
            continue
        spans = list(_NUM.finditer(text))
        if len(spans) != len(line_ranges):
            continue
        fit = True
        for span, (v_min, v_max) in zip(spans, line_ranges, strict=True):
            m = _RANGE.fullmatch(span.group())
            if m:
                lo, hi = float(m.group(1)), float(m.group(2)) * hi_scale
                # 끝수 처리 미확정(#116) — 반올림 쪽 상한까지 열어 볼 수 있게 한다.
                # PoB는 내림(`ItemTools.lua:48` floorSymmetric)이라 기본은 내림 쪽이다.
                if round_up:
                    hi = math.floor(hi + 0.5)
                if not lo <= v_min <= v_max <= hi + 1e-9:
                    fit = False
                    break
            else:
                # 고정치 티어(범위가 아닌 `+3` 같은 값). 배율을 곱한 결과가 정수가
                # 아니면 여기서도 끝수 한 칸이 갈린다 — 실측: `+3 to Level of all
                # Melee Skills` x 촉매 1.20 = 3.6 (내림 3 · 반올림 4).
                scaled_v = float(span.group()) * hi_scale
                if round_up:
                    scaled_v = math.floor(scaled_v + 0.5)
                if v_min != v_max or (
                    abs(scaled_v - v_min) > 1e-9 and float(span.group()) != v_min
                ):
                    fit = False
                    break
        if fit:
            return True, ""
    # ⚠ 라벨은 **호출자가 준다** — 상한을 넓히는 이유가 접미어 효과만이 아니다.
    #    촉매로 넓힌 거부에 「접미어 효과」라고 적히면 사용자가 엉뚱한 곳을 본다
    #    (거짓 거부 자체보다 **어디를 봐야 하는지 잘못 알려주는 것**이 더 비싸다).
    scaled = f" ({scale_label} 확장 포함)" if hi_scale > 1 else ""
    return False, f"수치 {line_ranges} 가 티어 범위 밖{scaled}"


def _custom_hint(mods: dict[str, list[dict[str, Any]]], line: str) -> str:
    """이 커스텀 문구가 **KB에 실재하는 모드**인가 — 있으면 그걸 쓰라고 말한다.

    실측 2026-08-09: 사용자가 *"PoB에 없어서 커스텀으로 넣었다"*고 한
    `+7% to Fire Spell Critical Hit Chance`는 실은
    `modifier.genesistreefirespellbasecriticalchancecrafted`(「조프」, +(4-5)%)이고,
    7%는 **최대롤 5% x Sibilant 촉매 40%**다. 커스텀 대신 모드 id로 넣을 수 있었다.
    """
    for cand in mods.get(_norm(line), []):
        data = cand.get("data") or {}
        key = data.get("pob_key")
        if key:
            return (
                f" — 이 문구는 KB에 **실재한다**: `{cand['id']}` (`{key}`). "
                f"커스텀 대신 `Suffix: {{range:1}}{key}`로 넣으면 수치·촉매를 PoB가 만든다"
            )
    return ""
