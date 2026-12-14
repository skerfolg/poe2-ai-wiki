"""engine/tree 통합 — 델타 실측·최적화 루프 (환경 없으면 skip). 소예산으로 빠르게."""

from __future__ import annotations

import dataclasses

import pytest

from pok.common.paths import knowledge_dir
from pok.engine.tree.deltas import evaluate_bundles, evaluate_node_deltas
from pok.engine.tree.graph import TreeGraph
from pok.engine.tree.optimize import Objective, optimize_tree
from pok.pob.buildxml import BuildSpec, GemSpec, SkillGroupSpec
from pok.pob.versions import find_luajit, resolve_snapshot


def _env_ready() -> bool:
    try:
        find_luajit()
        resolve_snapshot()
    except (FileNotFoundError, RuntimeError):
        return False
    return True


pytestmark = pytest.mark.skipif(not _env_ready(), reason="LuaJIT 또는 external/pob 스냅샷 없음")


@pytest.fixture(scope="module")
def graph() -> TreeGraph:
    return TreeGraph(knowledge_dir())


SPEC = BuildSpec(
    class_name="Sorceress",
    ascendancy="Sorceress1",
    tree_nodes=(),
    skills=(
        SkillGroupSpec(
            gems=(GemSpec(gem_id="Metadata/Items/Gems/SkillGemSpark", name="Spark", level=20),)
        ),
    ),
)


def test_노드_델타_실측(graph: TreeGraph) -> None:
    # Raw Power(51184, 주문 피해 노터블)는 Spark 빌드에서 DPS 양의 델타여야 한다
    deltas = evaluate_node_deltas(SPEC, graph, [51184], stats=("CombinedDPS", "Life"))
    (d,) = deltas
    assert d.node_id == 51184
    assert d.points == 5  # 시작점에서 거리 5 (경로 포함 소모 포인트)
    assert d.deltas["CombinedDPS"] > 0
    assert d.per_point("CombinedDPS") > 0


_SOCKET = 61419  # 1.0.0 Sorceress 경로에서 소켓 직전까지 일반 19포인트
_JEWEL_TMPL = (
    "Rarity: RARE\nPok Jewel\nSapphire\nItem Level: 81\n"
    "15% increased Spell Damage\n15% increased Critical Hit Chance for Spells"
)


def test_소켓은_가정_주얼과_함께_실측된다(graph: TreeGraph) -> None:
    """빈 소켓은 델타 0 — jewel_templates가 있으면 가정 장착 델타로 평가된다."""
    empty = evaluate_node_deltas(SPEC, graph, [_SOCKET], stats=("CombinedDPS",))
    (e,) = empty
    assert e.kind == "jewel-socket" and e.jewel_text is None

    with_jewel = evaluate_node_deltas(
        SPEC, graph, [_SOCKET], stats=("CombinedDPS",), jewel_templates=(_JEWEL_TMPL,)
    )
    (d,) = with_jewel
    assert d.jewel_text == _JEWEL_TMPL, "채택된 템플릿이 NodeDelta에 기록된다"
    assert d.deltas["CombinedDPS"] > e.deltas["CombinedDPS"], "주문 피해 주얼은 실측 우위"


def test_최적화가_소켓을_채택하면_주얼이_스펙에_편입된다(graph: TreeGraph) -> None:
    """소켓 직전까지 할당된 트리 + 강한 템플릿 → 소켓(1포인트)이 채택돼야 한다."""
    allocated, _paths = graph.connect_anchors("Sorceress", [_SOCKET])
    spec = dataclasses.replace(SPEC, tree_nodes=tuple(n for n in allocated if n != _SOCKET))
    obj = Objective(weights={"CombinedDPS": 1.0})
    # `point_budget`은 **총 예산**이다(#161) — 기반 트리(소켓 직전까지의 경로)를 포함한다.
    base_points = int(graph.point_split(spec.ascendancy, spec.tree_nodes)["general"])
    out = optimize_tree(
        spec,
        graph,
        obj,
        # 1.0.0 반경 1은 1포인트 양수 후보 3개: 51184(17.5), 28975(16.0),
        # 소켓+주얼(17.3). 여유 3이면 순위와 관계없이 소켓까지 채택한다.
        point_budget=base_points + 3,
        candidate_radius=1,
        jewel_templates=(_JEWEL_TMPL,),
    )
    jewel_steps = [s for s in out.steps if s.node_delta.jewel_text is not None]
    assert jewel_steps, "가정 주얼 델타가 양수면 소켓이 채택돼야 한다"
    assert jewel_steps[0].node_delta.node_id == _SOCKET
    # 채택된 소켓의 JewelSpec 편입 + buildxml 계약(소켓이 tree_nodes에 존재)
    assert [j.socket_node_id for j in out.spec.jewels] == [_SOCKET]
    assert out.spec.jewels[0].text == _JEWEL_TMPL
    assert _SOCKET in out.spec.tree_nodes
    assert not out.result.pruned_nodes


def test_최적화_소예산(graph: TreeGraph) -> None:
    obj = Objective(weights={"CombinedDPS": 1.0, "Life": 0.5})
    out = optimize_tree(
        SPEC, graph, obj, point_budget=6, candidate_radius=6, max_candidates_per_round=8
    )
    assert out.steps, "예산 6이면 최소 1수는 채택돼야 한다"
    spent = sum(s.node_delta.points for s in out.steps)
    assert spent <= 6
    # 모든 채택 수에 실측 근거(델타)와 양의 점수가 있다 — Exit 기준의 단위 검증
    for step in out.steps:
        assert step.score > 0
        assert step.node_delta.deltas
    assert not out.result.pruned_nodes  # 최종 트리 전체 연결


def test_explicit_exclusion_blocks_node_and_bundle_oracle_routes(graph: TreeGraph) -> None:
    """#177: the same positive destination cannot return through a bundle."""
    excluded = frozenset({51184})
    assert (
        evaluate_node_deltas(
            SPEC,
            graph,
            [51184],
            stats=("CombinedDPS",),
            exclude_nodes=excluded,
        )
        == []
    )
    (blocked,) = evaluate_bundles(
        SPEC,
        graph,
        [{"name": "excluded", "nodes": [51184]}],
        stats=("CombinedDPS",),
        exclude_nodes=excluded,
    )
    assert blocked.path == () and blocked.unreachable == (51184,)


def test_excluded_transit_is_not_added_by_node_or_bundle(graph: TreeGraph) -> None:
    old_path = graph.shortest_path({graph.start_of(SPEC.class_name)}, 51184)
    assert old_path and len(old_path) > 1
    excluded = frozenset({old_path[-2]})
    legal_path = graph.shortest_path(
        {graph.start_of(SPEC.class_name)},
        51184,
        exclude_nodes=excluded,
    )
    nodes = evaluate_node_deltas(
        SPEC,
        graph,
        [51184],
        stats=("CombinedDPS",),
        exclude_nodes=excluded,
    )
    (bundle,) = evaluate_bundles(
        SPEC,
        graph,
        [{"name": "detour", "nodes": [51184]}],
        stats=("CombinedDPS",),
        exclude_nodes=excluded,
    )
    if legal_path is None:
        assert nodes == [] and bundle.path == ()
    else:
        assert nodes[0].path == tuple(legal_path) == bundle.path
    assert not excluded.intersection(bundle.path)


def test_final_selection_preserves_target_with_native_tradeoff():
    """Native calculator probes, not obtainable-item or build-quality claims."""
    from pok.engine.objective import Target
    from pok.engine.tree.optimize import _better
    from pok.pob.daemon import PobDaemon

    damage = dataclasses.replace(SPEC, config=(("customMods", "100% increased Spell Damage"),))
    life = dataclasses.replace(SPEC, config=(("customMods", "+100 to maximum Life"),))
    with PobDaemon() as daemon:
        damage_result = daemon.compute_build(damage)
        life_result = daemon.compute_build(life)
    assert life_result.stats["Life"] > damage_result.stats["Life"]
    assert damage_result.stats["CombinedDPS"] > life_result.stats["CombinedDPS"]
    objective = Objective(
        weights={"CombinedDPS": 1.0},
        targets=(Target("Life", ">=", life_result.stats["Life"]),),
    )
    selected = _better(objective, (damage, damage_result), (life, life_result))
    assert selected[0] is life
    assert selected[1].stats["Life"] >= objective.targets[0].value
