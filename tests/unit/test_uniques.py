"""P1b ③: PoB 유니크 텍스트 블록 파싱 — 변형(variant) 처리가 핵심."""

from __future__ import annotations

from pathlib import Path

from pok.kb.ingest.uniques import parse_block, parse_pob_uniques
from pok.kb.pob_pin import pob_src_dir

MULTI_VARIANT = """
Astramentis
Stellar Amulet
Variant: Pre 0.2.0
Variant: Current
Implicits: 1
{tags:attribute}+(5-7) to all Attributes
{variant:1}{tags:attribute}+(80-100) to all Attributes
{variant:2}{tags:attribute}+(50-100) to all Attributes
{tags:physical,attack}-4 Physical Damage taken from Attack Hits
"""

NO_VARIANT = """
Fixation of Yix
Stellar Amulet
Implicits: 1
{tags:attribute}+(5-7) to all Attributes
{tags:life}+100 to maximum Life
"""


def test_current_variant_only() -> None:
    """마지막 Variant(=현재 패치본)의 모드만 남기고 과거 값은 버린다."""
    item = parse_block(MULTI_VARIANT, "amulet")
    assert item is not None
    assert item.name == "Astramentis"
    assert item.base_type == "Stellar Amulet"
    assert item.variants == ["Pre 0.2.0", "Current"]
    assert item.implicits == ["+(5-7) to all Attributes"]
    assert item.explicits == [
        "+(50-100) to all Attributes",  # variant 2 = Current
        "-4 Physical Damage taken from Attack Hits",  # variant 태그 없음 = 공통
    ]
    assert "+(80-100) to all Attributes" not in item.explicits, "과거 패치 값 오염 금지"
    assert item.mod_tags == ["attack", "attribute", "physical"]


def test_no_variant_item() -> None:
    item = parse_block(NO_VARIANT, "amulet")
    assert item is not None
    assert item.variants == []
    assert item.implicits == ["+(5-7) to all Attributes"]
    assert item.explicits == ["+100 to maximum Life"]


def test_malformed_block_returns_none() -> None:
    assert parse_block("OnlyOneLine", "amulet") is None
    assert parse_block("", "amulet") is None


def test_parse_real_pob_data() -> None:
    """실제 PoB 데이터가 파싱되는지 (클론이 있을 때만)."""
    d = pob_src_dir() / "Data" / "Uniques"
    if not d.is_dir():
        return  # 클론 없는 환경(CI)에서는 건너뛴다
    items = parse_pob_uniques(d)
    assert len(items) > 400
    assert len({i.name for i in items}) == len(items), "이름 중복 없음"
    astra = next(i for i in items if i.name == "Astramentis")
    assert astra.base_type == "Stellar Amulet"


PAGE_HTML = """
<html><body>
<div class="card"><h5 class="card-header">Armour Unique /2</h5>
 <div class="card-body"><div class="row">
  <div><span>Bramblejack</span><span>Rusted Cuirass</span><span>Requires:</span>
       <span>Level 1</span><span>+(60-100) to maximum Life</span></div>
  <div><span>Blackbraid</span><span>Fur Plate</span><span>Requires:</span>
       <span>Level 4</span><span>10 Str</span><span>+(40-60) to Armour</span></div>
 </div></div></div>
<div class="card"><h5 class="card-header">Cultivated Uniques /1</h5>
 <div class="card-body"><div class="row">
  <div><span>Bramblejack</span><span>Rusted Cuirass</span>
       <span>+(90-150) to maximum Life</span></div>
 </div></div></div>
</body></html>
"""


def test_page_parse_requires_and_groups() -> None:
    from pok.kb.ingest.uniques_page import parse_page

    items = parse_page(PAGE_HTML)
    assert len(items) == 3
    bramble = items[0]
    assert bramble.name == "Bramblejack"
    assert bramble.base_type == "Rusted Cuirass"
    assert bramble.requires == "Level 1", "요구사항은 모드와 분리된다"
    assert bramble.mods == ["+(60-100) to maximum Life"]

    black = items[1]
    assert black.requires == "Level 4, 10 Str", "능력치 요구가 여러 개여도 모두 잡는다"
    assert black.mods == ["+(40-60) to Armour"]

    assert items[2].class_group == "cultivated", "재배판은 별도 분류"


def test_page_parse_accepts_1_0_korean_group_names() -> None:
    from pok.kb.ingest.uniques_page import parse_page

    html = """
    <div class="card"><h5 class="card-header">무기 고유 /1</h5><div class="row">
      <div><a class="UniqueItem" href="/kr/Winters_Bite"><span>겨울의 추위</span></a>
      <span>유리 단도</span><span>냉기 피해 추가</span></div>
    </div></div>
    """
    items = parse_page(html, kr=True)
    assert [(item.name, item.class_group, item.slug) for item in items] == [
        ("겨울의 추위", "weapon", "Winters_Bite")
    ]


def test_page_parse_preserves_modifier_element_boundaries() -> None:
    from pok.kb.ingest.uniques_page import parse_page

    html = """
    <div class="card"><h5 class="card-header">Weapon Unique /1</h5><div class="row">
      <div><a class="UniqueItem" href="/us/Riptide"><span>Riptide</span></a>
      <span>Prime Spear</span>
      <div class="implicitMod">Grants Skill: <span>Level 15</span> Spear Throw</div>
      <div class="explicitMod">Adds <span class="mod-value">(118—138)</span> to
      <span>(212—242)</span> Cold Damage</div></div>
    </div></div>
    """
    item = parse_page(html)[0]
    assert item.implicits == ["Grants Skill: Level 15 Spear Throw"]
    assert item.explicits == ["Adds (118-138) to (212-242) Cold Damage"]


def test_unique_detail_fetch_uses_listing_slug_and_is_idempotent(
    tmp_path: Path, monkeypatch
) -> None:
    import httpx

    from pok.kb.ingest import uniques_page

    raw, pob_dir = tmp_path / "raw", tmp_path / "pob"
    (raw / "uniques").mkdir(parents=True)
    pob_dir.mkdir()
    listing = """
    <div class="card"><h5 class="card-header">Weapon Unique /2</h5><div class="row">
      <div><a class="UniqueItem" href="/us/Winters_Bite"><span>Winter's Bite</span></a>
      <span>Glass Dagger</span><span>Cold Damage</span></div>
      <div><a class="UniqueItem" href="/us/Known"><span>Known</span></a>
      <span>Glass Dagger</span><span>Cold Damage</span></div>
    </div></div>
    """
    (raw / "uniques" / "us.html").write_text(listing, encoding="utf-8")
    (pob_dir / "dagger.lua").write_text(
        "[[\nKnown\nGlass Dagger\n+1 to Level\n]]", encoding="utf-8"
    )
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(200, content=b"detail")

    monkeypatch.setattr(uniques_page.time, "sleep", lambda _seconds: None)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        first = uniques_page.fetch_detail_pages(raw, pob_dir, client=client)
        second = uniques_page.fetch_detail_pages(raw, pob_dir, client=client)

    assert first == {"targets": 1, "fetched": 2, "skipped": 0}
    assert second == {"targets": 1, "fetched": 0, "skipped": 2}
    assert requested == [
        "https://poe2db.tw/us/Winters_Bite",
        "https://poe2db.tw/kr/Winters_Bite",
    ]
    assert (raw / "uniques" / "detail" / "us_Winter's_Bite.html").read_bytes() == b"detail"


# 재배 카드가 base_type 자리에 모드 조각을 담은 형태 (0.5.4b 실측 47건의 최소 재현)
BROKEN_CULTIVATED_HTML = """
<html><body>
<div class="card"><h5 class="card-header">Armour Unique /2</h5>
 <div class="card-body"><div class="row">
  <div><span>Bramblejack</span><span>Rusted Cuirass</span>
       <span>+(60-100) to maximum Life</span></div>
  <div><span>Tabula Rasa</span><span>Simple Robe</span></div>
 </div></div></div>
<div class="card"><h5 class="card-header">Cultivated Uniques /1</h5>
 <div class="card-body"><div class="row">
  <div><span>Bramblejack</span><span>(100</span><span>-150) to maximum Life</span></div>
 </div></div></div>
</body></html>
"""

POB_LUA = """
[[
Bramblejack
Rusted Cuirass
{tags:life}+(60-100) to maximum Life
]]
[[
Ghostwrithe
Silk Robe
]]
"""


def test_process_report_carries_verification(tmp_path: Path) -> None:
    """⑥⑦⑧이 유니크 리포트에 자동으로 실린다 (KB_INGEST §4)."""
    import json

    from pok.kb.ingest.uniques_page import process

    raw, pob_dir, out = tmp_path / "raw", tmp_path / "pob", tmp_path / "out"
    (raw / "uniques").mkdir(parents=True)
    pob_dir.mkdir(parents=True)
    (raw / "uniques/us.html").write_text(BROKEN_CULTIVATED_HTML, encoding="utf-8")
    (raw / "uniques/kr.html").write_text(BROKEN_CULTIVATED_HTML, encoding="utf-8")
    (pob_dir / "body.lua").write_text(POB_LUA, encoding="utf-8")

    report = process(raw, pob_dir, out)
    assert report["cultivated_base_inherited"] == 1, "재배판은 동명 일반판의 베이스를 승계"
    assert report["unresolved_base_type"] == []
    items = json.loads((out / "uniques.json").read_text(encoding="utf-8"))
    cult = next(i for i in items if i["class_group"] == "cultivated")
    assert cult["base_type"] == "Rusted Cuirass", "모드 조각 '(100'이 아니라 진짜 베이스"

    v = report["verification"]
    cross = v["6_cross_source"][0]
    assert cross["duplicate_key_conflict_in_poe2db"]["count"] == 0, (
        "⑥ 승계 후에는 동명 재배판과 일반판의 base_type이 같다"
    )
    assert cross["only_in_pob"]["sample"] == ["Ghostwrithe"], "⑥ 양방향 — PoB 단독"

    floor = v["7_substance_floor"][0]
    assert floor["checked"] == 3
    assert [x["name"] for x in floor["empty"]["sample"]] == ["Tabula Rasa"], (
        "⑦ 모드가 하나도 없는 수록 항목"
    )

    acq = v["8_acquisition_coverage"][0]
    assert (acq["entity_type"], acq["coverage"]) == ("unique", 0.0), (
        "⑧ 드랍 출처 미수집 — 0 자체가 누락 신호"
    )
    assert json.loads((raw / "uniques/report.json").read_text(encoding="utf-8"))["verification"]


VARIANT_BASE = """
Voll's Protector
{variant:1}Ironclad Vestments
{variant:2}Plated Vestments
Variant: Pre 0.1.1
Variant: Pre 0.4.0
Variant: Current
{variant:1}(100-150)% increased Armour and Energy Shield
{variant:2}(150-200)% increased Armour and Energy Shield
25% reduced maximum Mana
"""

META_BEFORE_BASE = """
Hand of Wisdom and Action
Variant: Pre 0.2.0
Variant: Current
Source: Drops from unique{Xesht, We That Are One}
{variant:1}Furtive Wraps
{variant:2}Spiral Wraps
+(15-25) to Dexterity
"""


def test_variant_base_type_falls_back_to_last_declared() -> None:
    """현재 변형에 베이스 선언이 없으면 마지막 선언분을 쓴다 (poe2db와 일치)."""
    item = parse_block(VARIANT_BASE, "body")
    assert item is not None
    assert item.base_type == "Plated Vestments", "변형 3엔 선언이 없어 변형 2의 베이스"
    assert item.explicits == ["25% reduced maximum Mana"], "과거 변형 전용 모드는 버린다"


def test_base_type_after_meta_lines() -> None:
    """메타 줄(Variant/Source)이 이름과 베이스 사이에 끼어도 베이스를 찾는다."""
    item = parse_block(META_BEFORE_BASE, "gloves")
    assert item is not None
    assert item.base_type == "Spiral Wraps", "예전엔 'Variant: Pre 0.2.0'을 베이스로 잡았다"
    assert item.explicits == ["+(15-25) to Dexterity"]


def test_cultivated_gets_distinct_id() -> None:
    """같은 이름의 재배판은 별개 아이템이므로 id가 갈린다."""
    from pok.kb.ingest.uniques_page import _to_record

    base = {
        "name_en": "Bramblejack",
        "name_ko": "가시나무 갑옷",
        "base_type": "Rusted Cuirass",
        "base_type_ko": None,
        "class_group": "armour",
        "category": "body",
        "requires": None,
        "implicits": [],
        "explicits": [],
        "variants": [],
        "mod_tags": [],
        "in_pob": True,
    }
    cultivated = {**base, "class_group": "cultivated"}
    assert _to_record(base, "t")["id"] == "item.bramblejack"
    assert _to_record(cultivated, "t")["id"] == "item.bramblejack-cultivated"


def test_unique_fixes_scope() -> None:
    """큐레이션은 표에 있는 (이름, 분류)에만 닿고 다른 항목은 건드리지 않는다."""
    from pok.kb.ingest.unique_fixes import UNIQUE_FIXES, apply_unique_fixes

    assert len(UNIQUE_FIXES) == 26  # 주얼 15레코드(task #32) + 비주얼 11레코드
    items = [
        {"name_en": "Megalomaniac", "class_group": "other", "explicits": ["Allocates"]},
        {"name_en": "Astramentis", "class_group": "other", "explicits": ["+(50-100)"]},
    ]
    assert apply_unique_fixes(items) == 1
    assert items[0]["explicits"] == [
        "Allocates Passive Skill",
        "Allocates Passive Skill",
        "Allocates Passive Skill",
        "Corrupted",
    ]
    assert items[1]["explicits"] == ["+(50-100)"]  # 비대상 불변


def test_unique_fixes_no_fragments() -> None:
    """보정 결과에 조각 줄("+"·"(1"·"—" 따위)이 남지 않는다."""
    from pok.kb.ingest.unique_fixes import UNIQUE_FIXES

    for (name, _), fix in UNIQUE_FIXES.items():
        for line in fix.get("explicits", []) + fix.get("explicits_ko", []):
            assert len(line) > 3 or line == "타락", (name, line)
            assert "—" not in line, (name, line)


ALT_VARIANT_BLOCK = """
Mageblood
Utility Belt
Has Alt Variant: true
Has Alt Variant Two: true
Has Alt Variant Three: true
Selected Variant: 1
Selected Alt Variant: 2
Selected Alt Variant Two: 3
Selected Alt Variant Three: 4
Allow Duplicate Variants: true
Variant: Legacy of Amethyst
Variant: Legacy of Topaz
League: Runes of Aldur
{variant:1}Legacy of Amethyst
{variant:2}Legacy of Topaz
Implicits: 2
Has (1-3) Charm Slot
20% of Flask Recovery applied Instantly
All Mage's Legacies have (25-50)% increased effect per duplicate Mage's Legacy you have
"""


def test_alt_variant_meta_never_leaks() -> None:
    """Alt Variant 계열 메타 줄이 모드로 새지 않는다 (0.5.4b: 4종 실증 후 강화)."""
    item = parse_block(ALT_VARIANT_BLOCK, "belt")
    assert item is not None
    for line in item.implicits + item.explicits:
        assert "Alt Variant" not in line and "Allow Duplicate" not in line, line


DETAIL_HTML = """
<html><body>
<div class="newItemPopup UniquePopup">
 <div class="content"><div class="Stats">
  <div class="implicitMod">Adds a <a href="Delirium">Mirror of Delirium</a> to a Map<br/>
   <span class="mod-value">10</span> uses remaining</div>
  <div class="explicitMod">Map contains
   <span class="mod-value">(14<span class="ndash">—</span>18)</span>
   additional Abysses</div>
  <div class="explicitMod"><span class="secondary">map abyss tower augment
   quantity [-75]</span></div>
 </div></div>
</div>
</body></html>
"""


def test_detail_cards_element_wise() -> None:
    """상세 페이지 요소 단위 추출 — 조각 없음, `<br>`=줄 경계, secondary 제외."""
    from pok.kb.ingest.uniques_page import _parse_detail_cards

    cards = _parse_detail_cards(DETAIL_HTML)
    assert len(cards) == 1
    assert cards[0]["implicits"] == [
        "Adds a Mirror of Delirium to a Map",
        "10 uses remaining",
    ]
    assert cards[0]["explicits"] == ["Map contains (14-18) additional Abysses"]


def test_merge_rerun_keeps_human_verdict(tmp_path: Path) -> None:
    """샤드 재생성이 사람 인게임 판정(IN_GAME·CONTRADICTED)을 기계 라벨로 되돌리지 않는다."""
    import json
    import shutil

    from pok.common.paths import project_root
    from pok.kb.ingest.uniques_page import merge

    out = tmp_path / "out"
    out.mkdir()
    (out / "uniques.json").write_text(
        json.dumps(
            [
                {
                    "name_en": "Grand Spectrum",
                    "name_ko": "장대한 파장",
                    "base_type": "Ruby",
                    "base_type_ko": "루비",
                    "class_group": "other",
                    "category": "jewel",
                    "requires": "Level 20",
                    "implicits": [],
                    "explicits": ["2% increased Maximum Life per socketed Grand Spectrum"],
                    "explicits_ko": [],
                    "in_pob": True,
                    "pob_ref": "Data/Uniques/jewel.lua",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    root = tmp_path / "repo"
    knowledge = root / "knowledge"
    root.mkdir()
    (root / "pyproject.toml").write_text("", encoding="utf-8")
    shutil.copytree(project_root() / "knowledge" / "schema", knowledge / "schema")
    (knowledge / "game-data").mkdir()

    first = merge(out, knowledge, "t")
    assert first["human_verdicts_kept"] == 0

    # 사용자 인게임 판정을 반영한 상태 (라벨·근거·메모)
    shard = knowledge / "game-data/uniques/uniques.ndjson"
    rec = json.loads(shard.read_text(encoding="utf-8").splitlines()[0])
    rec["verification"] = "IN_GAME"
    rec["notes"] = "인게임 확인분(Ruby)만 남긴다"
    rec["sources"].append({"src": "in-game", "ref": "사용자 인게임 확인", "patch": "t"})
    shard.write_text(json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")
    judged = shard.read_text(encoding="utf-8")

    second = merge(out, knowledge, "t")
    assert second["human_verdicts_kept"] == 1
    assert second["deletion_candidates"] == []
    assert shard.read_text(encoding="utf-8") == judged, "재실행이 판정을 덮지 않는다"


def test_merge_preserves_ids_absent_from_snapshot_until_ruled(tmp_path: Path) -> None:
    """현 스냅샷 미등재만으로 삭제하지 않고 사람 판정 후보로 보존한다."""
    import json
    import shutil

    from pok.common.paths import project_root
    from pok.kb.ingest.uniques_page import merge

    out = tmp_path / "out"
    out.mkdir()
    item = {
        "name_en": "Grand Spectrum",
        "name_ko": "장대한 파장",
        "base_type": "Ruby",
        "base_type_ko": "루비",
        "class_group": "other",
        "category": "jewel",
        "requires": "Level 20",
        "implicits": [],
        "explicits": ["2% increased Maximum Life per socketed Grand Spectrum"],
        "explicits_ko": [],
        "in_pob": True,
        "pob_ref": "Data/Uniques/jewel.lua",
    }
    (out / "uniques.json").write_text(json.dumps([item]), encoding="utf-8")
    root = tmp_path / "repo"
    knowledge = root / "knowledge"
    root.mkdir()
    (root / "pyproject.toml").write_text("", encoding="utf-8")
    shutil.copytree(project_root() / "knowledge" / "schema", knowledge / "schema")
    (knowledge / "game-data").mkdir()

    merge(out, knowledge, "t")
    item["name_en"] = "Replacement Spectrum"
    (out / "uniques.json").write_text(json.dumps([item]), encoding="utf-8")
    report = merge(out, knowledge, "t")

    assert report["deletion_candidates"] == ["item.grand-spectrum"]
    assert report["written"] == 1 and report["kb_total"] == 2
    assert report["preserved_deletion_candidates"] == 1
