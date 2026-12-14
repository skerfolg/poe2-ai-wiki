"""P1b: 파서(②) + KI-8 판정 매트릭스 + 리포트 end-to-end (픽스처, 네트워크 없음)."""

from __future__ import annotations

import json
from pathlib import Path

from pok.kb.ingest.parse import parse_detail, parse_name_only
from pok.kb.ingest.process import GHOST, IMPLEMENTED, NO_POB, POB_ONLY, _classify, process_patch


def _detail_html(name: str, *, acquisition: bool, tags: str = "Spell , Fire") -> str:
    from_card = (
        '<div class="card"><div class="card-header">From /1</div>'
        '<a href="/us/Uncut_Skill_Gem">Uncut Skill Gem</a></div>'
        if acquisition
        else ""
    )
    return f"""
    <html><head><title>{name} - PoE2DB, Path of Exile Wiki us</title>
    <meta property="og:description" content="{name} 설명."></head><body>
    <span class="typeLine">{name}</span>
    <span class="Stats">{tags} Tier: 7</span>
    <div class="Stats"><span class="explicitMod">engine knob [7]</span></div>
    {from_card}
    <div class="card"><div class="card-header">Level Effect /40</div></div>
    </body></html>
    """


def test_parse_detail_full() -> None:
    page = parse_detail(_detail_html("Spark", acquisition=True))
    assert page.name == "Spark"
    assert page.tags == ["Spell", "Fire"]
    assert page.tier == 7
    assert page.acquisition == ["Uncut Skill Gem"] and page.acquisition_count == 1
    assert page.has_level_effect

    ghost = parse_detail(_detail_html("Bane", acquisition=False))
    assert ghost.acquisition == [] and ghost.acquisition_count is None


def test_parse_name_only_kr() -> None:
    html = "<html><head><title>스파크 - PoE2DB, Path of Exile Wiki kr</title></head></html>"
    assert parse_name_only(html) == "스파크"


def test_classify_matrix() -> None:
    """KI-8 판정 매트릭스 4분면 + 사람 판정 규칙 우선순위."""
    assert _classify(True, True) == IMPLEMENTED
    assert _classify(False, False) == GHOST
    assert _classify(True, False) == NO_POB
    assert _classify(False, True) == POB_ONLY
    # 사람 판정 규칙 (2026-07-29 승인)
    from pok.kb.ingest.process import BASIC, LINEAGE, NOT_A_GEM, SUPERSEDED

    assert _classify(False, False, is_gem=False) == NOT_A_GEM, "보스/맵 페이지"
    assert _classify(False, False, superseded=True) == SUPERSEDED, "통합된 젬"
    assert _classify(False, False, is_basic=True) == BASIC, "무기 기본공격"
    assert _classify(False, True, is_lineage=True) == LINEAGE, "혈통 서포트"
    assert _classify(True, True, is_lineage=True) == IMPLEMENTED, "A∧P는 lineage보다 우선"


def test_process_end_to_end(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    (raw / "poe2db" / "us").mkdir(parents=True)
    (raw / "poe2db" / "kr").mkdir(parents=True)
    (raw / "pob").mkdir(parents=True)

    (raw / "fetch-plan.json").write_text(
        json.dumps(
            {
                "patch": "t",
                "source": "poe2db",
                "langs": ["us", "kr"],
                "categories": {
                    "skill-gems": {
                        "listed_count": 3,
                        "planned_count": 2,
                        "items": ["Spark", "Bane"],
                    },
                    # Spark는 두 카테고리에 실림 → dedup 검증
                    "spirit-gems": {"listed_count": 1, "planned_count": 1, "items": ["Spark"]},
                },
            }
        ),
        encoding="utf-8",
    )
    (raw / "poe2db/us/Spark.html").write_text(
        _detail_html("Spark", acquisition=True), encoding="utf-8"
    )
    (raw / "poe2db/kr/Spark.html").write_text(
        "<html><head><title>스파크 - PoE2DB kr</title></head></html>", encoding="utf-8"
    )
    (raw / "poe2db/us/Bane.html").write_text(
        _detail_html("Bane", acquisition=False), encoding="utf-8"
    )
    (raw / "pob/gems.json").write_text(
        json.dumps(
            {
                "Metadata/SkillGemSpark": {
                    "name": "Spark",
                    "gemType": "Spell",
                    "Tier": 5,  # 페이지는 7 → ⑥ 값 불일치
                    "tags": {"spell": True, "lightning": True, "active_skill": True},
                },
                "Metadata/OldPoE1Gem": {"name": "Ancient Relic", "gemType": "Spell"},
            }
        ),
        encoding="utf-8",
    )

    report = process_patch(raw, tmp_path / "out")
    assert report["totals"]["processed"] == 2, "카테고리 중복 dedup"
    assert report["totals"][IMPLEMENTED] == 1
    assert report["ghosts"] == ["Bane"], "획득 없음 ∧ PoB 없음 → 유령"
    assert report["pob_unmatched_new"] == ["Ancient Relic"], "PoB 잔재 역방향 감지 (기준 ②)"

    items = json.loads((tmp_path / "out/intermediate.json").read_text(encoding="utf-8"))
    spark = next(i for i in items if i["slug"] == "Spark")
    assert spark["name_ko"] == "스파크"
    assert spark["engine_stats"] == ["engine knob [7]"]
    assert sorted(spark["categories"]) == ["skill-gems", "spirit-gems"]
    assert (raw / "report.json").exists(), "리포트 = 데이터 repo 증거"

    # 완전성 기준 ⑥⑦⑧ (KB_INGEST §4)
    v = report["verification"]
    cross = v["6_cross_source"][0]
    assert cross["fact_mismatch"]["by_field"] == {"tier": 1}, "⑥ 같은 젬인데 Tier가 다르다"
    assert cross["only_in_poe2db"]["sample"] == ["Bane"], "⑥ 양방향 — poe2db 단독"
    assert cross["only_in_pob"]["sample"] == ["Ancient Relic"], "⑥ 양방향 — PoB 단독"
    tags = cross["set_diff"]["tags"]
    assert tags["only_in_pob"]["sample"][0]["values"] == ["lightning"], "구조 태그는 대조에서 제외"
    assert tags["only_in_poe2db"]["sample"][0]["values"] == ["fire"]
    assert v["7_substance_floor"][0]["empty"]["count"] == 0
    acq = v["8_acquisition_coverage"][0]
    assert (acq["entity_type"], acq["coverage"]) == ("gem", 1.0)
    assert acq["routes_top"] == {"Uncut Skill Gem": 1}


def test_report_flags_gem_without_acquisition_route(tmp_path: Path) -> None:
    """⑧ 수록됐는데 획득 경로가 없는 젬 — 커버리지가 떨어지고 명단에 오른다."""
    raw = tmp_path / "raw"
    (raw / "poe2db" / "us").mkdir(parents=True)
    (raw / "pob").mkdir(parents=True)
    (raw / "fetch-plan.json").write_text(
        json.dumps(
            {
                "patch": "t",
                "categories": {
                    "lineage-supports": {
                        "listed_count": 1,
                        "planned_count": 1,
                        "items": ["Ahns_Citadel"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    (raw / "poe2db/us/Ahns_Citadel.html").write_text(
        _detail_html("Ahn's Citadel", acquisition=False), encoding="utf-8"
    )
    (raw / "pob/gems.json").write_text(json.dumps({}), encoding="utf-8")

    report = process_patch(raw, tmp_path / "out")
    acq = report["verification"]["8_acquisition_coverage"][0]
    assert (acq["total"], acq["coverage"]) == (1, 0.0), "혈통 서포트는 수록되나 From 카드가 없다"
    assert acq["missing"]["sample"] == [{"key": "ahn's citadel", "name": "Ahn's Citadel"}]


def test_new_patch_acquisition_revives_old_exclusion(tmp_path: Path) -> None:
    """0.5 제외 원장은 1.0 획득 카드를 삼키지 않고 부활 후보를 강제 보고한다."""
    raw = tmp_path / "raw"
    (raw / "poe2db" / "us").mkdir(parents=True)
    (raw / "pob").mkdir(parents=True)
    (raw / "fetch-plan.json").write_text(
        json.dumps(
            {
                "patch": "1.0.0",
                "categories": {
                    "support-gems": {
                        "listed_count": 2,
                        "planned_count": 2,
                        "items": ["Old_Unobtainable", "Old_Superseded"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    for slug, name in (
        ("Old_Unobtainable", "Old Unobtainable"),
        ("Old_Superseded", "Old Superseded"),
    ):
        (raw / "poe2db" / "us" / f"{slug}.html").write_text(
            _detail_html(name, acquisition=True), encoding="utf-8"
        )
    (raw / "pob" / "gems.json").write_text(
        json.dumps(
            {
                "Metadata/OldUnobtainable": {
                    "name": "Old Unobtainable",
                    "gemType": "Support",
                },
                "Metadata/OldSuperseded": {
                    "name": "Old Superseded",
                    "gemType": "Support",
                },
            }
        ),
        encoding="utf-8",
    )
    knowledge = tmp_path / "knowledge"
    (knowledge / "ingest").mkdir(parents=True)
    (knowledge / "ingest" / "exclusions.json").write_text(
        json.dumps(
            {
                "superseded": [
                    {"slug": "Old_Superseded", "merged_into": "Replacement", "patch": "0.5.4b"}
                ],
                "unobtainable_gems": [{"patch": "0.5.4b", "slugs": ["Old_Unobtainable"]}],
            }
        ),
        encoding="utf-8",
    )

    report = process_patch(raw, tmp_path / "out", knowledge=knowledge)

    assert report["totals"][IMPLEMENTED] == 2
    assert report["excluded_superseded"] == []
    assert report["excluded_unobtainable"] == []
    assert report["revived_rulings"] == {
        "superseded_with_acquisition": ["Old_Superseded"],
        "unobtainable_with_acquisition": ["Old_Unobtainable"],
    }


def test_rank_one_name_drift_is_matched_but_higher_ranks_are_not_guessed(
    tmp_path: Path,
) -> None:
    """1.0 sources disagree about the rank-I suffix in both directions."""
    raw = tmp_path / "raw"
    (raw / "poe2db" / "us").mkdir(parents=True)
    (raw / "pob").mkdir(parents=True)
    (raw / "fetch-plan.json").write_text(
        json.dumps(
            {
                "patch": "1.0.0",
                "categories": {
                    "support-gems": {
                        "listed_count": 3,
                        "planned_count": 3,
                        "items": ["Fresh_Clip", "Durability_I", "Durability_II"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    for slug, name in (
        ("Fresh_Clip", "Fresh Clip"),
        ("Durability_I", "Durability I"),
        ("Durability_II", "Durability II"),
    ):
        (raw / "poe2db" / "us" / f"{slug}.html").write_text(
            _detail_html(name, acquisition=True), encoding="utf-8"
        )
    (raw / "pob" / "gems.json").write_text(
        json.dumps(
            {
                "Metadata/FreshClip": {"name": "Fresh Clip I", "gemType": "Support"},
                "Metadata/Durability": {"name": "Durability", "gemType": "Support"},
            }
        ),
        encoding="utf-8",
    )

    report = process_patch(raw, tmp_path / "out")
    items = json.loads((tmp_path / "out" / "intermediate.json").read_text(encoding="utf-8"))
    by_name = {item["name_en"]: item for item in items}

    assert by_name["Fresh Clip"]["pob_meta_id"] == "Metadata/FreshClip"
    assert by_name["Durability I"]["pob_meta_id"] == "Metadata/Durability"
    assert by_name["Durability II"]["verdict"] == NO_POB
    assert report["pob_unmatched_new"] == []
    assert report["pob_name_aliases"] == [
        {
            "poe2db": "Durability I",
            "pob": "Durability",
            "metadata_id": "Metadata/Durability",
        },
        {
            "poe2db": "Fresh Clip",
            "pob": "Fresh Clip I",
            "metadata_id": "Metadata/FreshClip",
        },
    ]
