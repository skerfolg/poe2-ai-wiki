"""headless PoB 실행 — XML을 넣고 스탯을 받는 왕복 (scripts/pob_driver.lua 프로토콜).

한 번 실행 = LuaJIT 프로세스 1회 (~2초, 트리·데이터 로드가 지배적).
동일 (XML, PoB 커밋) 결과는 `var/pob-cache/`에 캐시 — 파생물이므로 삭제 무해.
최적화 루프용 상주 프로세스(daemon)는 P3 Phase 2에서 별도로 다룬다.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from time import monotonic, sleep
from types import CodeType
from typing import Any, cast
from uuid import uuid4
from xml.sax.saxutils import unescape

from pok.common.code_identity import code_sha256
from pok.common.execution import ExecutionStopped, checkpoint, current_execution, remaining_timeout
from pok.common.owned_process import spawn_owned, terminate_owned
from pok.common.paths import project_root, var_dir
from pok.pob.buildxml import BuildSpec, to_xml
from pok.pob.versions import PobSnapshot, find_luajit, resolve_snapshot

_DRIVER = "scripts/pob_driver.lua"
#: `POK_META` 모양의 판 번호 (#119). **드라이버를 고치면 반드시 올린다.**
#  캐시 키가 `(PoB 커밋, XML)`뿐이라 우리 드라이버만 바뀌면 PoB 커밋이 그대로여서
#  **키가 안 움직인다** — 새 필드 없는 payload가 그대로 적중하고, 없는 키는 0으로
#  읽혀 「갭 없음」·「속도 정상」이라는 **거짓 안심**을 준다(형태 ①의 캐시 재발).
#  4 = items[].slot/grant/corrupted(#120) · 3 = items[](#120)
#  2 = mainSkillShowsAverage(#113) · 1 = gap*(#110) · 0 = 그 이전
_META_PROTOCOL = 7  # Separate selected-minion numeric axes and native skill context.
_LUA_PATH = "./?.lua;../runtime/lua/?.lua;../runtime/lua/?/init.lua;;"

#: PoB **아이템 상세보기**가 만드는 룬 드롭다운 수 (`Classes/ItemsTab.lua:696` `for i = 1, 6`).
#  `UpdateRuneControls`(:2016)는 `for i = 1, item.itemSocketCount`로 돌며
#  `self.controls["displayItemRune"..i].list = ...`를 쓴다 — 이 수를 넘기면 nil 인덱싱이라
#  **아이템을 클릭하는 순간 예외**다. 계산 경로에서는 안 터져서 조립이 그냥 통과시켰다.
RUNE_CONTROL_SLOTS = 6


# ⚠ 속성 **순서를 가정하지 않는다** — PoB의 XML 기록기는 `pairs(attrib)`로 도는지라
#    같은 요소라도 순서가 프로세스마다 다를 수 있다. `id`가 첫 속성이라고 보면
#    남의 코드에서만 조용히 못 찾고, 그러면 멀쩡한 아이템이 「버려졌다」로 신고된다.
_ITEM_EL = re.compile(r'<Item\s(?:[^>]*?\s)?id="(\d+)"[^>]*>(.*?)</Item>', re.DOTALL)
_SLOT_EL = re.compile(r"<Slot\s[^>]*>")
_ATTR = re.compile(r'([\w:.-]+)="([^"]*)"')


def find_dropped_items(xml_text: str, meta: dict[str, object]) -> tuple[dict[str, str], ...]:
    """보냈는데 **PoB가 들고 있지 않은** 아이템 — 통째로 버려진 것 (#135).

    ⚠ 신고하는 것은 **사실(PoB의 아이템 목록에 없다)**이지 원인이 아니다. 알려진 원인은
    베이스명 미매칭이고, 다른 이유로 버려진 것도 같은 자리로 나온다 — 어느 쪽이든
    「이 수치는 그 장비를 안 낀 것」이라는 결론은 같다(AD-3: 판정은 호출자 몫).

    베이스명이 `Data/Bases/*.lua`에 없으면 PoB는 그 아이템을 **오류 없이 버린다** —
    암시도 접사도 하나도 안 붙고 계산은 그대로 끝난다. 실측 2026-08-28(희귀 갑옷):

        Conjurer Mantle              → Spirit 130 · 저항 -10/-10/-10
        Runemastered Conjurer Mantle → Spirit 100 · 저항 -50/-50/-50  (**착용 안 한 것과 동일**)

    조립이 통과하고 수치만 틀리므로 사고는 **원인이 아닌 곳**에서 찾게 된다 —
    실측: 저항 붕괴를 「장비 선택 실수」로 오진했다(형태 ⑩ 조용한 거짓 성립).

    ⛔ 이름 대조를 우리가 다시 구현하지 않는다(AD-1) — **PoB에게 무엇을 들고 있는지
    묻는다.** 드라이버가 `POK_META.items`에 남은 아이템을 id째 실어 주므로, 보낸 id와
    맞춰 보면 버려진 것이 그대로 드러난다. 주얼도 그 목록에 들어오므로 오탐이 없다
    (실측: 주얼은 `slot="Jewel 61419"`로 실린다).
    """
    kept = meta.get("items")
    if not isinstance(kept, list):
        return ()  # `items` 이전 프로토콜의 결과 — 모르는 것을 신고하지 않는다
    if xml_text.count("</Item>") == len(kept):
        return ()  # 빠른 경로: 개수가 맞으면 파싱하지 않는다 (계산 대부분이 여기서 끝난다)
    kept_ids = {str(row.get("id")) for row in kept if isinstance(row, dict)}
    slots: dict[str, str] = {}
    for tag in _SLOT_EL.findall(xml_text):
        attrs = dict(_ATTR.findall(tag))
        if "itemId" in attrs:
            slots[attrs["itemId"]] = attrs.get("name", "")
    out: list[dict[str, str]] = []
    for item_id, body in _ITEM_EL.findall(xml_text):
        if item_id in kept_ids:
            continue
        lines = [ln.strip() for ln in unescape(body).splitlines() if ln.strip()]
        out.append(
            {
                "id": item_id,
                "slot": slots.get(item_id, ""),
                "name": lines[1] if len(lines) > 1 else "",
                # PoB 아이템 텍스트는 `Rarity` / 이름 / **베이스** 순서다
                "base": lines[2] if len(lines) > 2 else "",
            }
        )
    return tuple(out)


def _gap_count(meta: dict[str, object], key: str) -> int:
    """`POK_META`의 갭 카운터 하나를 읽는다 (#110).

    `meta`는 드라이버 JSON이라 값 타입이 `object`다 — `int(...)`를 그대로 부르면
    strict mypy가 거부한다(`call-overload`). 드라이버는 `%d`로 찍으므로 정수이고,
    아니면 프로토콜이 깨진 것이라 0으로 둔다.

    ⚠ **없는 키를 0으로 읽는다** — 갭 키가 없던 시절의 결과에도 안 깨지게 하려는
    선택이다. 그 등가("없는 것 = 0")는 **갭 키 없는 payload가 안 읽힐 때만** 참이고,
    지금 `_cache_path`는 드라이버 프로토콜을 키에 안 넣어 그 보장이 없다(BACKLOG #119).
    """
    value = meta.get(key)
    # bool은 int의 하위형이라 먼저 걸러낸다 (buildxml._config_value_attrs와 같은 이유)
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value


@dataclass(frozen=True)
class PobResult:
    """PoB 계산 결과 + 적법성 신호."""

    stats: dict[str, float]  # mainOutput의 유한 숫자 전부
    meta: dict[str, object]  # class/ascendancy/level/alloc* — 드라이버 POK_META
    allocated_nodes: tuple[int, ...]  # 실제 할당된 트리 노드 (시작점 제외)
    pruned_nodes: tuple[int, ...]  # 요청했지만 PoB가 해제한 노드 (비연결 등)
    cached: bool
    # 보냈는데 PoB가 **베이스명을 못 맞춰 버린** 아이템 (#135). 비어 있지 않으면
    # 이 결과는 그 장비를 **안 낀 채** 계산된 것이다 — `find_dropped_items` 참조.
    dropped_items: tuple[dict[str, str], ...] = ()

    @property
    def oracle_gaps(self) -> dict[str, int]:
        """PoB가 **보고도 안 센 것** — 0이 아니면 이 빌드의 딜은 과소평가다 (#110).

        PoB 0.23.1은 플레이어의 트리거·미라주 계산을 꺼 뒀다
        (`Modules/CalcPerform.lua:3433`). 되살려 보니 `CalcTriggers.lua:396`·
        `CalcMirages.lua:59`이 둘 다 `skillFlags`(nil)에서 죽는다 — 정책이 아니라
        **미완성**이고, 상류 `dev` HEAD가 우리 스냅샷이라 올라갈 곳도 없다
        (실측 2026-08-23). 그래서 발동 스킬의 딜은 `CombinedDPS`에 **0**으로 들어간다.

        ⛔ 이 값이 0이 아닌 빌드에서 「딜이 낮다」고 판정하면 안 된다 — 못 잰 것이다.
        """
        return {
            "triggered_skills": _gap_count(self.meta, "gapTriggeredSkills"),
            "mirage_skills": _gap_count(self.meta, "gapMirageSkills"),
            # 방향이 다르다 — 주력기가 발동이면 발동률이 안 걸려 **과대평가** 쪽이다
            "main_skill_triggered": _gap_count(self.meta, "gapMainSkillTriggered"),
        }

    @property
    def main_skill_shows_average(self) -> bool:
        """주력기의 `CombinedDPS`가 **속도 배수를 잃었는가** (#113).

        `CalcOffence.lua:6136`이 `showAverage`일 때 `CombinedDPS`의 밑값을 `TotalDPS`가
        아니라 `AverageDamage`로 잡는다 — 1회 평균 피해라 공격·시전 속도가 안 곱해진다.
        참이면 **`CombinedDPS`로 속도를 판정하면 안 된다**(실측: 채택 35수 중 공격 속도
        노터블 0건).

        ⚠ 이 플래그는 스킬 **피해 모델**의 결함 표지가 아니다 — `TotalDPS`(:4447 =
        Avg x (HitSpeed or Speed))는 정상이고, 망가지는 것은 축 선택 하나다.
        BACKLOG §3이 그 오독을 한 번 뒤집었다.
        """
        return _gap_count(self.meta, "mainSkillShowsAverage") == 1

    @property
    def dps_axis(self) -> str:
        """이 결과에서 **딜로 읽어야 할 축 이름** (#113).

        ⚠ `TotalDPS`로 바뀌면 DoT·상태이상·임페일 가산분이 빠진다. 그건 `TotalDot` 등
        **별도 축에 그대로 실려 있으니 필요한 쪽이 더한다** — 여기서 합성하면 PoB
        재구현이 된다(AD-1).
        """
        return "TotalDPS" if self.main_skill_shows_average else "CombinedDPS"

    @property
    def measures_all_damage(self) -> bool:
        """딜 수치를 **그대로 믿어도 되는가** — 발동·미라주가 없어야 참이다 (#110)."""
        return not any(self.oracle_gaps.values())

    @property
    def is_tree_legal(self) -> bool:
        """요청한 노드가 전부 반영됐는가 — 비연결 노드는 PoB가 소리 없이 잘라낸다."""
        return not self.pruned_nodes

    @property
    def items(self) -> tuple[dict[str, Any], ...]:
        """PoB가 **실제로 읽은** 아이템별 소켓 사실 (#120) — 판정이 아니라 관측.

        각 행: `id`·`name`·`base`·`rarity`·`slot`·`sockets`(PoB의 `itemSocketCount`)·
        `limit`(PoB 베이스/유니크 표현용 참고 한도)·`limitSource`(`unique`/`base`/`none`)·
        `grant`(그 부위에 트리가 더해 준 칸)·`corrupted`·`unknownRunes`.
        `limit`는 일반 제작 예산이나 획득 가능 소켓 수가 아니다.
        옛 캐시·옛 스냅샷에는 없을 수 있으므로 없으면 빈 튜플이다.
        """
        rows = self.meta.get("items")
        if not isinstance(rows, list):
            return ()
        return tuple(r for r in rows if isinstance(r, dict))

    @property
    def item_socket_problems(self) -> tuple[str, ...]:
        """**PoB가 표현하지 못하는** 룬 소켓 — 차단 사유 (#120). 비어 있으면 통과.

        표현 한계만 검사한다. 인게임 획득 경로·타락 결과 공존은 엔진의 별도
        소켓 획득 검사가 담당하며, 경고가 없다는 사실로 성립을 증명하지 않는다.
        """
        return socket_problems(self.items)

    @property
    def item_socket_warnings(self) -> tuple[str, ...]:
        """PoB 참고 한도 초과와 미상 룬 진단. 인게임 획득 판정은 아니다."""
        return socket_warnings(self.items)

    @property
    def is_item_sockets_legal(self) -> bool:
        """PoB 표현 검사만 통과했는가. 최종 판정에는 별도 획득 검사가 필요하다."""
        return not self.item_socket_problems


def socket_budget(row: dict[str, Any]) -> int:
    """PoB 메타데이터의 참고 한도(`limit` + 관측된 `grant`).

    호환성을 위해 함수 이름은 유지하지만 게임의 일반 제작 예산이나 획득 가능한
    소켓 수를 반환하지 않는다. `base.socketLimit`에는 추가 홈이 포함될 수 있으며,
    `Corrupted` 표식도 그 획득 경로나 다른 타락 결과와의 공존을 증명하지 않는다.
    획득 규칙은 엔진의 별도 검사에 두고, 여기서는 원시 PoB 수치를 보존한다.
    실제 편집기의 표현 상한은 이 참고값과 별개인 `RUNE_CONTROL_SLOTS`다.
    """
    return _as_int(row.get("limit")) + _as_int(row.get("grant"))


def socket_problems(items: Sequence[dict[str, Any]]) -> tuple[str, ...]:
    """**차단**할 것만 — PoB가 그 아이템을 표현하지 못하는 경우 (#120).

    `socket_budget`의 원시 참고값은 게임 획득 예산이 아니므로 이 함수의 차단
    기준으로 쓰지 않는다. 일반 홈·추가 홈 획득 경로·타락 결과 예산은 엔진에서
    별도로 검사한다. 이 함수가 통과해도 그 획득 검사가 실패하면 출고할 수 없다.

    막는 것은 하나뿐이다: **`RUNE_CONTROL_SLOTS`(6)을 넘는 칸.** 이건 인게임
    가부와 무관한 **도구 한계**다 — PoB가 룬 드롭다운을 6개만 만들어서, 그 아이템을
    클릭하는 순간 nil 인덱싱으로 죽는다. 계산 경로에서는 안 터지므로 여기서만 잡힌다.
    열어 볼 수 없는 빌드 코드를 출고하는 것은 산출물이 아니다.

    ## 금지하려면 대안 경로를 먼저 만든다 (철칙 5 따름정리)

    거부 사유에 **우회로를 함께 적는다** — 없으면 다음 세션은 게이트를 피하는 법을
    배운다. 넘치는 칸은 그 값만 따로 주입해 재현한다. 실측 2026-08-25(모리오르 7칸 →
    6칸 + `customMods` 4줄): `Life`·`Spirit`·`TotalEHP`·`CombinedDPS`가
    **소수점까지 동일**했다.
    """
    out: list[str] = []
    for row in items:
        sockets = _as_int(row.get("sockets"))
        if sockets > RUNE_CONTROL_SLOTS:
            out.append(
                f"{_label(row)}: 룬 소켓 {sockets}칸 > {RUNE_CONTROL_SLOTS}칸 — "
                f"**PoB가 표현하지 못한다**. 인게임 가부와 무관한 도구 한계다: "
                f"`ItemsTab.lua`가 룬 드롭다운을 {RUNE_CONTROL_SLOTS}개만 만드는데 "
                f"`UpdateRuneControls`는 `itemSocketCount`까지 돌며 인덱싱해서, 이 "
                f"아이템을 **클릭하는 순간 예외**가 난다(계산은 통과한다). "
                f"→ 획득 경로가 검증된 구성은 `Sockets:`를 {RUNE_CONTROL_SLOTS}칸으로 "
                f"줄이고 넘치는 칸의 값은 "
                f"`ItemSpec.substitutes`(그 아이템에 붙는다·산출물에 추산으로 자동 기록) "
                f"또는 config `customMods`(전역)로 주입한다. ⚠ 두 가지를 함께 보정할 것: "
                f"①주입 줄에는 `increased effect of Socketed Runes` 증폭이 **안 곱해진다** "
                f"②`per Socket filled` 모드는 실제 룬 수를 세므로(`RunesSocketedIn`) "
                f"줄어든 칸만큼 **직접 더해 줘야** 한다"
            )
    return tuple(out)


def socket_warnings(items: Sequence[dict[str, Any]]) -> tuple[str, ...]:
    """PoB 참고 한도 초과와 미상 룬 이름을 보고한다 (#120).

    여기에는 획득 규칙을 복사하지 않는다. 초과 여부나 타락 표식만으로 적법성을
    판정하지 않으며, 경고가 없는 입력도 별도 소켓 획득 검사를 통과해야 한다.
    """
    out: list[str] = []
    for row in items:
        sockets = _as_int(row.get("sockets"))
        budget = socket_budget(row)
        label = _label(row)
        if sockets > budget:
            source = {
                "unique": "유니크 정의",
                "base": "베이스 socketLimit",
                "none": "PoB 한도 정보 없음",
            }.get(str(row.get("limitSource")), str(row.get("limitSource")))
            grant = _as_int(row.get("grant"))
            grant_note = f" + 트리 부여 {grant}" if grant else ""
            out.append(
                f"⚠ {label}: 룬 소켓 {sockets}칸 — PoB 메타데이터의 참고 한도 {budget}칸"
                f"({source} {_as_int(row.get('limit'))}{grant_note})을 넘는다. 이 값은 "
                f"게임의 일반 제작 예산이 아니다. 별도 소켓 획득 검사에서 추가 홈 경로와 "
                f"타락 결과 공존을 확인해야 한다. `Corrupted` 표식만으로는 이를 증명할 수 없다"
            )
        unknown = row.get("unknownRunes")
        if isinstance(unknown, list) and unknown:
            names = " · ".join(str(u) for u in unknown)
            out.append(
                f"⚠ {label}: PoB가 모르는 룬 이름 {len(unknown)}건({names}) — 하나라도 "
                f"있으면 PoB가 `UpdateRunes()`를 **안 돌린다**(`Item.lua:1046~1058`). "
                f"손으로 쓴 `{{rune}}` 줄이 그대로 남아 값이 조용히 어긋난다"
            )
    return tuple(out)


def _label(row: dict[str, Any]) -> str:
    slot = str(row.get("slot") or "")
    where = f"{slot}/" if slot else ""
    return f"{where}{row.get('name') or '?'}({row.get('base') or '?'})"


def _as_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0
    return int(value)


class PobRunError(RuntimeError):
    """드라이버가 POK_OK 없이 끝났다 — stderr/stdout 꼬리를 담는다."""


def native_mode_error_hint(xml_text: str, native_error: str) -> str | None:
    """Explain known active effect bindings only after a native statSet failure.

    This is a KB diagnostic, not a replacement for the native error or a mode
    selector. Unknown effects, inactive sets and raw inspection stay untouched.
    Successful calculations never pay for this lookup.
    """
    if "statSet" not in native_error:
        return None
    try:
        from pok.kb.skill_facts import gem_effects, skill_gates
        from pok.pob.document import inspect_xml, xml_node_pointer

        nodes = inspect_xml(xml_text)
        by_path = {node.path: node for node in nodes}
        skills = next((node for node in nodes if node.tag == "Skills"), None)
        if skills is None:
            return None
        sets = [node for node in nodes if node.path[:-1] == skills.path and node.tag == "SkillSet"]
        scope = skills.path
        if sets:
            selected = [
                node
                for node in sets
                if node.attributes.get("id") == skills.attributes.get("activeSkillSet", "1")
            ]
            if len(selected) != 1:
                return None
            scope = selected[0].path
        effects = gem_effects()
        gates = skill_gates()
        bindings: list[dict[str, Any]] = []
        for gem in nodes:
            if gem.tag != "Gem" or gem.path[: len(scope)] != scope:
                continue
            group = by_path.get(gem.path[:-1])
            if group is None or group.tag != "Skill":
                continue
            if (
                gem.attributes.get("enabled", "true") == "false"
                or group.attributes.get("enabled", "true") == "false"
            ):
                continue
            identities = effects.get(gem.attributes.get("gemId", ""), ())
            known = {identity: gates[identity] for identity in identities if identity in gates}
            for binding in nodes:
                if binding.path[:-1] != gem.path or binding.tag not in {
                    "StatSetIndex",
                    "StatSetCalcsIndex",
                }:
                    continue
                identity = binding.attributes.get("grantedEffect", "")
                gate = known.get(identity)
                if gate is None or not gate.stat_sets:
                    continue
                raw_index = binding.attributes.get("index", "")
                # Native tonumber also accepts other numeric spellings. Do not
                # call those invalid using a stricter Python integer parser.
                if not re.fullmatch(r"[0-9]+", raw_index):
                    continue
                index = int(raw_index)
                if 1 <= index <= len(gate.stat_sets):
                    continue
                bindings.append(
                    {
                        "xml_node": xml_node_pointer(binding.path),
                        "gem_id": gem.attributes.get("gemId", ""),
                        "effect_id": identity,
                        "environment": "MAIN" if binding.tag == "StatSetIndex" else "CALCS",
                        "requested_index": raw_index,
                        "available_modes": [
                            {"index": i, "label": label}
                            for i, label in enumerate(gate.stat_sets, 1)
                        ],
                        "gem_effect_modes": {
                            effect: [
                                {"index": i, "label": label}
                                for i, label in enumerate(item.stat_sets, 1)
                            ]
                            for effect, item in known.items()
                        },
                    }
                )
        if not bindings:
            return None
        return "POK_EFFECT_MODE_DIAGNOSTIC:" + json.dumps(
            {
                "claim": "known_active_KB_bindings_not_native_root_cause_certification",
                "bindings": bindings[:16],
                "bindings_total": len(bindings),
                "truncated": len(bindings) > 16,
                "input_rewritten": False,
                "input_route": (
                    "Use stat_set_indices and stat_set_calcs_indices keyed by explicit effect ID. "
                    "Scalar stat_set_index addresses the primary effect, not main_active_skill."
                ),
            },
            ensure_ascii=False,
        )
    except (ImportError, OSError, ValueError, KeyError, TypeError):
        return None  # Optional KB/diagnostic failure must not conceal the native error.


def _execution_observation(
    snapshot: PobSnapshot | None = None, *, adapter_root: Path | None = None
) -> dict[str, Any]:
    from pok.pob.execution_identity import observe_execution_inputs

    try:
        digest = hashlib.sha256(sys.version.encode("utf-8"))
        for function in (
            run_xml,
            native_mode_error_hint,
            _run_driver,
            _run_owned_driver,
            run_native_capture,
            _parse,
            parse_lines,
        ):
            code = getattr(function, "__code__", None)
            if not isinstance(code, CodeType):
                raise ValueError("Loaded adapter code identity is unavailable")
            digest.update(code_sha256(code).encode("ascii"))
        return observe_execution_inputs(
            snapshot or resolve_snapshot(),
            adapter_root=adapter_root.resolve() if adapter_root is not None else project_root(),
            executable=Path(find_luajit()),
            adapter_code_sha256=digest.hexdigest(),
            launch_config={
                "driver": str(
                    (
                        (adapter_root if adapter_root is not None else project_root()) / _DRIVER
                    ).resolve()
                ),
                "lua_path": _LUA_PATH,
            },
        )
    except (OSError, ValueError, RuntimeError) as exc:
        return {"status": "unavailable", "diagnostics": [{"reason": str(exc)}]}


def _cache_path(
    xml_text: str,
    commit: str,
    *,
    snapshot: PobSnapshot | None = None,
    observation: dict[str, Any] | None = None,
) -> Path:
    # ⛔ 판 번호가 키에 **들어가야 한다**(#119) — 빼면 드라이버 개정이 캐시를
    #    무효화하지 못해 옛 payload가 적중한다. 캐시는 `var/` 파생물이라
    #    무효화 비용이 없다(재계산 ~2초/건).
    observed = observation if observation is not None else _execution_observation(snapshot)
    digest = hashlib.sha256(
        json.dumps(
            {
                "format": "pok.pob-cache.v2",
                "protocol": _META_PROTOCOL,
                "commit": commit,
                "xml": xml_text,
                "execution": observed,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()[:32]
    return var_dir() / "pob-cache" / f"{digest}.json"


def _payload_digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
            "utf-8"
        )
    ).hexdigest()


def _publish_cache(cache: Path, payload: dict[str, object]) -> None:
    """다른 호출이 읽는 JSON을 직접 덮어쓰지 않고 완성본만 공개한다."""
    cache.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache.with_name(f"{cache.name}.{uuid4().hex}.tmp")
    try:
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, sort_keys=True),
            encoding="utf-8",
            newline="\n",
        )
        deadline = monotonic() + 5.0
        while True:
            try:
                tmp.replace(cache)
                break
            except PermissionError as exc:
                # Windows의 열린 캐시 독자가 잠깐 교체를 막을 수 있다.
                if getattr(exc, "winerror", None) not in {5, 32, 33} or monotonic() >= deadline:
                    raise
                sleep(0.05)
    finally:
        tmp.unlink(missing_ok=True)


def parse_lines(
    lines: list[str],
) -> tuple[dict[str, float], dict[str, object], tuple[int, ...]]:
    """POK_* 프로토콜 공통 파서 (driver·daemon 동일 계약). POK_ERR는 예외로 승격."""
    meta: dict[str, object] = {}
    stats: dict[str, float] = {}
    alloc: tuple[int, ...] = ()
    for line in lines:
        if line.startswith("POK_META:"):
            meta = json.loads(line[len("POK_META:") :])
        elif line.startswith("POK_ALLOC:"):
            alloc = tuple(json.loads(line[len("POK_ALLOC:") :]))
        elif line.startswith("POK_JSON:"):
            stats = {k: float(v) for k, v in json.loads(line[len("POK_JSON:") :]).items()}
        elif line.startswith("POK_ERR:"):
            raise PobRunError(line[len("POK_ERR:") :])
    if not stats or not meta:
        tail = "\n".join(lines[-8:])
        raise PobRunError(f"POK_META/POK_JSON 누락:\n{tail}")
    return stats, meta, alloc


def _parse(stdout: str) -> tuple[dict[str, float], dict[str, object], tuple[int, ...]]:
    lines = stdout.splitlines()
    result = parse_lines(lines)  # POK_ERR 사유가 있으면 여기서 먼저 예외로 승격
    if "POK_OK" not in lines:
        raise PobRunError("드라이버가 POK_OK 없이 종료:\n" + "\n".join(lines[-8:]))
    return result


def run_xml(
    xml_text: str,
    *,
    requested_nodes: tuple[int, ...] = (),
    snapshot: PobSnapshot | None = None,
    use_cache: bool = True,
    timeout: float = 120.0,
    adapter_root: Path | None = None,
) -> PobResult:
    """XML 하나를 PoB로 계산한다. requested_nodes를 주면 잘린 노드를 판정."""
    checkpoint()
    snap = snapshot or resolve_snapshot()
    if adapter_root is not None:
        adapter_root = adapter_root.resolve()
    before = (
        _execution_observation(snap, adapter_root=adapter_root)
        if adapter_root is not None
        else _execution_observation(snap)
    )
    cache = _cache_path(xml_text, snap.commit, observation=before)
    cache_enabled = use_cache and before["status"] == "observed"
    hit = False
    if cache_enabled:
        try:
            envelope = json.loads(cache.read_text(encoding="utf-8"))
            payload = envelope["result"]
            hit = (
                envelope["format"] == "pok.pob-cache.v2"
                and envelope["cache_key"] == cache.stem
                and envelope["execution_sha256"] == before["sha256"]
                and envelope["result_sha256"] == _payload_digest(payload)
                and isinstance(payload, dict)
                and all(
                    isinstance(payload.get(name), expected)
                    for name, expected in (
                        ("stats", dict),
                        ("meta", dict),
                        ("alloc", list),
                    )
                )
            )
        except (FileNotFoundError, ValueError, TypeError, KeyError):
            pass  # 없거나 구 버전의 중간 쓰기 잔재이면 오라클로 재계산한다.
    after = before
    if not hit:
        try:
            payload = (
                _run_driver(xml_text, snap, timeout, adapter_root=adapter_root)
                if adapter_root is not None
                else _run_driver(xml_text, snap, timeout)
            )
        except PobRunError as exc:
            hint = native_mode_error_hint(xml_text, str(exc))
            if hint:
                raise PobRunError(f"{hint}\nOriginal native error:\n{exc}") from exc
            raise
        checkpoint()
        after = (
            _execution_observation(snap, adapter_root=adapter_root)
            if adapter_root is not None
            else _execution_observation(snap)
        )
        if cache_enabled and before == after:
            _publish_cache(
                cache,
                {
                    "format": "pok.pob-cache.v2",
                    "cache_key": cache.stem,
                    "execution_sha256": before["sha256"],
                    "result_sha256": _payload_digest(payload),
                    "result": payload,
                },
            )
    allocated = tuple(int(n) for n in payload["alloc"])
    pruned = tuple(sorted(set(requested_nodes) - set(allocated)))
    meta = dict(payload["meta"])
    meta["execution_inputs"] = {
        "observation": before,
        "after_sha256": after.get("sha256"),
        **({"after_observation": after} if after != before else {}),
        "status": "unavailable"
        if before["status"] != "observed"
        else "unverified_after_calculation"
        if after["status"] != "observed"
        else "stable_at_lookup"
        if hit
        else "stable_observation"
        if before == after
        else "changed_during_calculation",
        "cache": "hit" if hit else "miss" if cache_enabled else "disabled",
        "loaded_native_modules": "not_verified",
    }
    checkpoint()
    return PobResult(
        stats=dict(payload["stats"]),
        meta=meta,
        allocated_nodes=allocated,
        pruned_nodes=pruned,
        cached=hit,
        # ⚠ **캐시 적중에서도 판정한다** — 옛 결과를 그대로 돌려주면 신고가 캐시에서
        #   조용히 사라진다(#119가 같은 자리에서 걸린 적이 있다). meta는 캐시에
        #   실려 있으므로 다시 계산할 필요는 없다.
        dropped_items=find_dropped_items(xml_text, meta),
    )


@dataclass(frozen=True)
class StabilityReading:
    """같은 입력을 **새 프로세스로 N회** 계산한 결과의 분포 (#132)."""

    axis: str
    values: tuple[float, ...]  # 회차 순서 그대로
    counts: tuple[tuple[float, int], ...]  # (값, 횟수) — 많은 순

    @property
    def stable(self) -> bool:
        """한 값으로만 나왔나. 거짓이면 이 빌드의 **절대값은 인용할 수 없다**."""
        return len(self.counts) <= 1

    @property
    def mode(self) -> float:
        """최빈값 — 회피책이 쓰라고 한 대표값(BACKLOG #132)."""
        return self.counts[0][0] if self.counts else 0.0

    @property
    def ratio(self) -> float:
        """최대/최소. 1.0이면 완전 동일 (실측된 갈림은 1.481·1.501이었다)."""
        lo = min(self.values, default=0.0)
        return max(self.values, default=0.0) / lo if lo else 0.0


def measure_stability(
    spec: BuildSpec, *, samples: int = 5, axis: str = "CombinedDPS", **kwargs: Any
) -> StabilityReading:
    """같은 빌드를 새 프로세스로 여러 번 재서 **값이 갈리는지** 본다 (#132).

    PoB가 같은 XML에 두 값을 내는 것이 실측됐다(2026-08-28, Mac · 녹아내린 폭발):

        pob-S 10회 : 251030 x7 / 169413 x3   비율 1.481
        pob-Q  6회 : 122617 x4 / 184055 x2   비율 1.501

    원인은 **상류에 있다**(2026-09-01 규명): LuaJIT의 `pairs()` 문자열 키 순회 순서가
    프로세스마다 다른데, `CalcOffence.lua:2364-2372`의 전환표 적용이 같은 키에
    `=`(덮어쓰기)와 `+=`(누적)를 섞어 **그 순서에 의존한다**. 항목이 둘이면 결과도
    정확히 둘이다. 조건은 「A의 `conv`가 쓰는 타입을 B가 `fromType`으로 갖는 것」이라
    **전역 전환 두 개가 사슬로 겹칠 때** 선다(예: 물리→화염 + 화염→번개). 스냅샷은
    손대지 않으므로(AD-2) 우리가 할 수 있는 것은 **재서 아는 것**이다.

    회피책("N회 재서 최빈값을 쓰고 절대값 대신 같은 회차 안의 비율로 판단하라")이
    문서에만 있어 지켜지지 않았다 — 한 세션이 같은 파일을 184,055 → 122,617로 두 번
    보고하고 「데몬 상태 누적」이라는 **틀린 진단**까지 냈다(철칙 5).

    ⚠ **캐시를 끄고 매번 새 프로세스로 돈다** — 같은 프로세스 안에서는 값이 안 갈리고,
    캐시를 켜면 첫 값을 그대로 돌려주므로 둘 다 갈림을 **못 본다**.

    ⛔ 안정으로 나왔다고 「이 빌드는 안전」이 아니다 — 표본이 적으면 3/10짜리 모드를
    놓친다(위 실측에서 6회 표본이면 놓칠 수 있다). 판정은 호출자 몫이다(AD-3).

    실측(2026-09-01, 윈도우·5d173cb · 몽크 90 · 녹아내린 폭발 · 반지 접사만 다르게):

        전역 P→Fire + 전역 Fire→Lightning  308.92 x5 / 252.70 x5   ← 충돌
        전역 P→Cold 만                     309.32 x10              ← 안정
    """
    from collections import Counter

    values = [
        float(run_xml(to_xml(spec), use_cache=False, **kwargs).stats.get(axis, 0.0))
        for _ in range(max(1, samples))
    ]
    tally = Counter(values).most_common()
    return StabilityReading(axis=axis, values=tuple(values), counts=tuple(tally))


def run_build(spec: BuildSpec, **kwargs: object) -> PobResult:
    """BuildSpec → XML 직렬화 → 계산. 트리 적법성 판정까지 한 번에."""
    return run_xml(to_xml(spec), requested_nodes=spec.tree_nodes, **kwargs)  # type: ignore[arg-type]


def _run_owned_driver(
    command: list[str], *, timeout: float, **options: Any
) -> subprocess.CompletedProcess[bytes]:
    scope = current_execution()
    checkpoint()
    deadline = monotonic() + remaining_timeout(timeout)
    try:
        proc = spawn_owned(command, **options)
    except BaseException as exc:
        retained = getattr(exc, "owned_process", None)
        cleanup = getattr(exc, "owned_cleanup", None)
        if retained is not None and scope is not None:
            key = f"pob-driver:{id(retained)}"
            scope.acquire_resource(
                key, kind="pob_driver", identity=str(retained.pid), handle=retained
            )
            scope.release_resource(
                key,
                state="terminated"
                if cleanup and cleanup["status"] == "confirmed"
                else "unconfirmed",
                details=cleanup,
            )
        if isinstance(exc, ExecutionStopped) and cleanup is not None:
            exc.details["native_spawn_cleanup"] = cleanup
        raise
    key = f"pob-driver:{id(proc)}"
    if scope is not None:
        scope.acquire_resource(key, kind="pob_driver", identity=str(proc.pid), handle=proc)
    try:
        while True:
            checkpoint()
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, timeout)
            try:
                code = proc.wait(timeout=min(0.05, remaining))
                break
            except subprocess.TimeoutExpired:
                continue
        checkpoint()
    except BaseException as exc:
        cleanup = terminate_owned(proc)
        cast(Any, exc).owned_cleanup = cleanup
        if scope is not None:
            scope.release_resource(
                key,
                state="unconfirmed" if cleanup["status"] != "confirmed" else "terminated",
                details=cleanup,
            )
        elif cleanup["status"] != "confirmed":
            cast(Any, exc).owned_process = proc
        if isinstance(exc, ExecutionStopped):
            exc.details["native_cleanup"] = cleanup
        exc.add_note(f"PoB native cleanup: {cleanup}")
        raise
    cleanup = terminate_owned(proc)
    if scope is not None:
        scope.release_resource(
            key,
            state="released" if cleanup["status"] == "confirmed" else "unconfirmed",
            details=cleanup,
        )
    if cleanup["status"] != "confirmed":
        error = PobRunError(f"Native cleanup unconfirmed: {cleanup}")
        cast(Any, error).owned_process = proc
        raise error
    return subprocess.CompletedProcess(command, code)


def run_native_capture(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout: float,
    encoding: str = "utf-8",
    errors: str = "replace",
) -> subprocess.CompletedProcess[str]:
    """Owned native command with bounded file-backed output and cooperative cancellation."""
    if encoding != "utf-8":
        raise ValueError("Native protocol encoding must be UTF-8")
    command = [str(Path(command[0]).resolve()), *command[1:]]
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as error:

        def snapshot(stream: Any) -> bytes:
            size = os.fstat(stream.fileno()).st_size
            stream.seek(0)
            return bytes(stream.read(size))

        try:
            process = _run_owned_driver(
                command,
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=error,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            exc.output = snapshot(output)
            exc.stderr = snapshot(error)
            raise
        except ExecutionStopped as exc:
            exc.details["native_stdout"] = snapshot(output).decode(encoding, errors=errors)
            exc.details["native_stderr"] = snapshot(error).decode(encoding, errors=errors)
            raise
        return subprocess.CompletedProcess(
            command,
            process.returncode,
            snapshot(output).decode(encoding, errors=errors),
            snapshot(error).decode(encoding, errors=errors),
        )


def run_native_capture_bytes(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout: float,
    stdin_bytes: bytes | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Owned native command for binary protocols with bounded file-backed I/O."""
    command = [str(Path(command[0]).resolve()), *command[1:]]
    with (
        tempfile.TemporaryFile() as input_stream,
        tempfile.TemporaryFile() as output,
        tempfile.TemporaryFile() as error,
    ):

        def snapshot(stream: Any) -> bytes:
            size = os.fstat(stream.fileno()).st_size
            stream.seek(0)
            return bytes(stream.read(size))

        stdin: Any = subprocess.DEVNULL
        if stdin_bytes is not None:
            input_stream.write(stdin_bytes)
            input_stream.seek(0)
            stdin = input_stream
        try:
            process = _run_owned_driver(
                command,
                cwd=cwd,
                env=env,
                stdin=stdin,
                stdout=output,
                stderr=error,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            exc.output = snapshot(output)
            exc.stderr = snapshot(error)
            raise
        except ExecutionStopped as exc:
            exc.details["native_stdout"] = snapshot(output).decode("utf-8", errors="replace")
            exc.details["native_stderr"] = snapshot(error).decode("utf-8", errors="replace")
            raise
        return subprocess.CompletedProcess(
            command,
            process.returncode,
            snapshot(output),
            snapshot(error),
        )


def _run_driver(
    xml_text: str, snap: PobSnapshot, timeout: float, *, adapter_root: Path | None = None
) -> dict[str, object]:
    checkpoint()
    driver = (adapter_root.resolve() if adapter_root is not None else project_root()) / _DRIVER
    digest = hashlib.sha256(xml_text.encode()).hexdigest()[:16]
    # 같은 XML도 동시 실행되므로 콘텐츠 해시만으로는 요청 소유권을 나눌 수 없다.
    xml_file = var_dir() / "pob-cache" / f"_input-{digest}-{uuid4().hex}.xml"
    xml_file.parent.mkdir(parents=True, exist_ok=True)
    xml_file.write_text(xml_text, encoding="utf-8", newline="\n")
    env = {**os.environ, "LUA_PATH": _LUA_PATH}
    try:
        proc = run_native_capture(
            [str(Path(find_luajit()).resolve()), str(driver), str(xml_file)],
            cwd=snap.src_dir,
            env=env,
            timeout=timeout,
        )
        stdout, stderr = proc.stdout, proc.stderr
    finally:
        xml_file.unlink(missing_ok=True)
    if proc.returncode != 0 and "POK_" not in stdout:
        raise PobRunError(f"luajit 종료 코드 {proc.returncode}:\n{stderr[-2000:]}")
    stats, meta, alloc = _parse(stdout)
    return {"stats": stats, "meta": meta, "alloc": list(alloc)}
