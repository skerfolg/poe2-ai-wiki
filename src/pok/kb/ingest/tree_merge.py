"""패시브 트리 청크 → KB 정본 레코드 (분할 merge).

청크(keystone/ascendancy-start/notable/mastery/jewel/small) 단위로 독립 실행 가능 —
대량 데이터를 한 번에 밀어넣지 않고 검증하며 나눠 반영한다.

엣지(connections)는 P4 Steiner 연결의 기반이라 `data.connections`에 노드 id로 보존한다.
(관계 그래프 `relations`는 KB 엔티티 간 의미 관계용이므로 트리 인접은 data에 둔다.)

⚠️ **트리 엣지는 단방향 저장·무방향 의미**: 소스가 각 엣지를 한쪽에만 기록하므로
어떤 노드의 `connections`가 비어 있어도 고립이 아니다(예: Chaos Inoculation).
소비 측(P4 트리 최적화)은 반드시 **양방향으로 펼쳐** 인접을 구성해야 한다.
0.5.4b 실측: 6,070 무방향 엣지가 5,130 노드를 단일 연결 요소로 연결.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pok.kb.ingest.merge import merge_shard_record, slug_to_id_part
from pok.kb.ingest.tree import POB_TREE_VERSION
from pok.kb.store import load as store_load
from pok.kb.store import write_record, write_shard

_KIND_TO_DATA = {
    "keystone": "keystone",
    "notable": "notable",
    "small": "small",
    "ascendancy-start": "ascendancy-start",
    "mastery": "mastery",
    "jewel": "jewel-socket",
}
_SHARD = {
    "keystone": "keystones.ndjson",
    "ascendancy-start": "ascendancy-starts.ndjson",
    "notable": "notables.ndjson",
    "mastery": "masteries.ndjson",
    "jewel": "jewel-sockets.ndjson",
    "small": "small.ndjson",
}
# _to_record가 채우는 data 키 (기계 소유). 밖의 키(성유 부여 등 후속 보강)는 재실행 시 보존.
_MACHINE_DATA_KEYS = frozenset(
    {
        "kind",
        "node_id",
        "stats",
        "stats_en",
        "connections",
        "position",
        "ascendancy",
        "ascendancy_name",
        "attribute_choice",
        "no_radius",  # PoB 플래그 — 소켓이 반경 판정에서 빠지면 눌러붙지 않게 기계 소유로
        "sinister",
        "pob_computable",
    }
)


def _to_record(item: dict[str, Any], patch: str) -> dict[str, Any]:
    """트리 노드 → Passive 레코드. id는 노드 id를 포함해 동명이인을 구분한다."""
    slug = slug_to_id_part(item["name_en"]) or "unnamed"
    rid = f"passive.{slug}-{item['node_id']}"
    data: dict[str, Any] = {
        "kind": _KIND_TO_DATA[item["kind"]],
        "node_id": item["node_id"],
        "stats": item["stats_ko"] or item["stats_en"],
        "stats_en": item["stats_en"],
        "connections": item["connections"],  # P4 Steiner 기반 (엣지 보존)
    }
    if item.get("position"):
        # PoB 좌표 공간 {x,y} — 주얼 반경 판정(반경x1.2 거리 비교)과 동일 공간 (tree.node_positions)
        data["position"] = item["position"]
    if item.get("ascendancy"):
        data["ascendancy"] = item["ascendancy"]  # 내부 코드 (계보·정렬용)
    if item.get("ascendancy_name"):
        data["ascendancy_name"] = item["ascendancy_name"]  # 실명 {en, ko} — 표시용
    if item.get("attribute_choice"):
        # 셋 중 택1 — 평평한 stats로 두면 "셋 다 부여"로 읽힌다 (tree.extract_attribute_choice).
        # 요구치 충족·스탯 스태킹 판단에 쓰이므로 기계가 읽을 수 있는 형태로 둔다.
        data["attribute_choice"] = item["attribute_choice"]
    if item.get("no_radius"):
        # PoB가 이 소켓의 반경 사전계산(nodesInRadius)을 건너뛴다(PassiveTree.lua:330)
        # — 반경 주얼(Time-Lost/Against the Darkness 류)을 여기 꽂아도 반경 효과가 없다.
        data["no_radius"] = True
    if item.get("sinister"):
        data["sinister"] = True  # Sinister 소켓 계열 (전용 주얼 대상)
    if not item["in_pob"]:
        data["pob_computable"] = False
    sources: list[dict[str, Any]] = [
        {
            "src": "poe2db",
            "ref": f"https://poe2db.tw/us/passive-skill-tree/#{item['node_id']}",
            "patch": patch,
        }
    ]
    if item["in_pob"]:
        sources.append(
            {
                "src": "pob",
                "ref": f"TreeData/{POB_TREE_VERSION} node {item['node_id']}",
                "patch": patch,
            }
        )
    return {
        "id": rid,
        "type": "Passive",
        "name": {"ko": item["name_ko"], "en": item["name_en"]},
        "tags": [],  # 트리 노드엔 게임 공식 태그가 없다 (D11: 없으면 비운다)
        "data": data,
        "verification": "GAME_DATA" if item["in_pob"] else "SUPPORTED_INFERENCE",
        "sources": sources,
    }


def merge_tree(chunk_dir: Path, knowledge: Path, patch: str, kind: str) -> dict[str, Any]:
    """청크 하나를 NDJSON 샤드로 기록하고 전체 재검증한다."""
    items = json.loads((chunk_dir / f"tree_{kind}.json").read_text(encoding="utf-8"))
    existing = store_load(knowledge.parent)

    records: list[dict[str, Any]] = []
    updated_seeds = 0
    # 시드 = 개별 큐레이션 JSON만. 샤드 소속 레코드는 id로 찾아 벌크 재생성 경로로 보낸다
    # (샤드 레코드를 시드로 오인하면 prev.path = 샤드 파일 전체를 덮어쓰게 된다).
    seed_by_name = {
        r.name_en.lower(): r
        for r in existing.records.values()
        if r.type == "Passive" and not r.in_shard
    }
    prev_in_shard = {
        r.id: r.raw for r in existing.records.values() if r.type == "Passive" and r.in_shard
    }
    for item in items:
        rec = _to_record(item, patch)
        seed = seed_by_name.get(item["name_en"].lower())
        if seed is not None:
            merged = dict(seed.raw)
            merged["name"] = rec["name"]
            merged["verification"] = rec["verification"]
            merged["sources"] = rec["sources"]
            merged["data"] = {**seed.raw.get("data", {}), **rec["data"]}
            # 쓰기는 store 단일 경로로 (B-6) — 샤드 경로면 거기서 거부된다
            write_record(seed.path, merged, root=knowledge.parent, validate=False)
            updated_seeds += 1
            continue
        prev = prev_in_shard.get(rec["id"])
        # 성유(액체 감정) 부여 정보처럼 merge 이후 붙은 필드를 재실행이 지우지 않게 보존
        records.append(rec if prev is None else merge_shard_record(prev, rec, _MACHINE_DATA_KEYS))

    out = knowledge / "game-data" / "tree"
    shard = out / _SHARD[kind]
    old_records: dict[str, dict[str, Any]] = {}
    if shard.exists():
        old_records = {
            str(record["id"]): record
            for line in shard.read_text(encoding="utf-8").splitlines()
            if line.strip()
            for record in [json.loads(line)]
        }
    new_ids = {str(record["id"]) for record in records}
    snapshot_written = len(records)
    deletion_candidates = set(old_records) - new_ids
    records.extend(old_records[rid] for rid in sorted(deletion_candidates))
    # 쓰기는 store 단일 경로로 (B-6): 원자적 + 근거 없는 레코드 감소 거부.
    # 트리 청크는 종류별 샤드를 통째로 다시 쓰지만, 현 스냅샷 미등재만으로 제거를
    # 단정하지 않는다. 과거 UsageProfile 참조를 깨지 않도록 원장 판정 전까지 보존한다.
    write_shard(shard, records, root=knowledge.parent, validate=False)
    after = store_load(knowledge.parent)  # 스키마·참조 무결성 재검증
    return {
        "chunk": len(items),
        "written": snapshot_written,
        "preserved_deletion_candidates": len(deletion_candidates),
        "deletion_candidates": sorted(deletion_candidates),
        "updated_seeds": updated_seeds,
        "kb_total": len(after.records),
    }
