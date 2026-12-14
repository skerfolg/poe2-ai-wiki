"""유니크 아이템 — poe2db 목록 수집·정형화 + PoB 대사 (KB_INGEST §6-2 ③).

수집은 **일괄 페이지 2회**(us/kr)로 끝난다 — 개별 상세 페이지 스크래핑 불필요
(목록 카드에 베이스타입·요구사항·모드가 모두 실려 있다).

KI-8 판정: A = poe2db 목록 멤버십(=존재 증거) · P = PoB Uniques 데이터 존재.
PoB에 있으면 모드 값은 PoB(계산 소스, D8)를, 이름·한국어는 poe2db를 따른다.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import httpx
from bs4 import BeautifulSoup, Tag

from pok.kb.ingest.sources import USER_AGENT
from pok.kb.ingest.uniques import UniqueItem, parse_pob_uniques
from pok.kb.ingest.verify import (
    SourceEntity,
    acquisition_coverage,
    cross_source,
    substance_floor,
    verification_block,
)

PAGE_URL = "https://poe2db.tw/{lang}/Unique_item"
LANGS = ("us", "kr")

# 카드 헤더 접두 → class_group
_GROUPS_US = (
    ("Weapon Unique", "weapon"),
    ("Armour Unique", "armour"),
    ("Other Unique", "other"),
    ("Cultivated Uniques", "cultivated"),
)
# kr 페이지는 분류만 한글화됨 ("Weapon 고유 /88")
_GROUPS_KR = (
    ("Weapon 고유", "weapon"),
    ("무기 고유", "weapon"),
    ("Armour 고유", "armour"),
    ("방어도 고유", "armour"),
    ("Other 고유", "other"),
    ("기타 고유", "other"),
    ("Cultivated Uniques", "cultivated"),
)


# 요구사항 조각: "Level 24" | "레벨 24" | "10 Str" | "10 지능"
_REQ_PART = re.compile(r"^(Level|레벨)\s*\d+$|^\d+\s*\S+$")

# 러시 정규화: "(1 — 3)"→"(1-3)" · "(6-15) %"→"(6-15)%"
_RANGE = re.compile(r"\(\s*([+-]?\d+(?:\.\d+)?)\s*[—–]\s*([+-]?\d+(?:\.\d+)?)\s*\)")  # noqa: RUF001
_PCT_GAP = re.compile(r"([\d)])\s+%")


def _norm_mod(text: str) -> str:
    text = " ".join(text.split())
    return _PCT_GAP.sub(r"\1%", _RANGE.sub(r"(\1-\2)", text)).strip()


def _mod_lines(el: Tag) -> list[str]:
    """모드 요소 1개 → 표시 줄들. `<br>`이 줄 경계, `span.secondary`는 내부 스탯."""
    parts: list[list[str]] = [[]]
    for node in el.descendants:
        if isinstance(node, Tag):
            if node.name == "br":
                parts.append([])
            continue
        parent = node.find_parent(class_="secondary")
        if parent is not None:
            continue
        parts[-1].append(str(node))
    return [line for chunk in parts if (line := _norm_mod("".join(chunk)))]


def _parse_detail_cards(html: str) -> list[dict[str, list[str]]]:
    """상세 페이지 → 아이템 카드별 {implicits, explicits} (완전 동일 카드는 dedupe).

    목록 페이지의 `get_text("\\n")`은 인라인 태그(`span.mod-value`·키워드 링크·
    `span.ndash`) 경계마다 줄을 끊어 모드를 조각낸다 — 상세 페이지의
    `div.implicitMod`/`div.explicitMod`를 **요소 단위**로 읽으면 조각나지 않는다.
    """
    soup = BeautifulSoup(html, "html.parser")
    cards: list[dict[str, list[str]]] = []
    for popup in soup.select("div.newItemPopup"):
        card = {
            "implicits": [
                line for el in popup.select("div.implicitMod") for line in _mod_lines(el)
            ],
            "explicits": [
                line for el in popup.select("div.explicitMod") for line in _mod_lines(el)
            ],
        }
        if (card["implicits"] or card["explicits"]) and card not in cards:
            cards.append(card)
    return cards


@dataclass
class PageUnique:
    name: str
    base_type: str
    class_group: str
    slug: str | None = None
    requires: str | None = None
    mods: list[str] = field(default_factory=list)
    implicits: list[str] = field(default_factory=list)
    explicits: list[str] = field(default_factory=list)


def fetch_pages(raw_dir: Path, client: httpx.Client | None = None) -> dict[str, Any]:
    """Unique_item 페이지(us/kr)를 원시로 저장한다 (멱등)."""
    out = raw_dir / "uniques"
    out.mkdir(parents=True, exist_ok=True)
    own = client is None
    c = client or httpx.Client(
        headers={"User-Agent": USER_AGENT}, timeout=60, follow_redirects=True
    )
    saved: dict[str, Any] = {}
    try:
        for lang in LANGS:
            dst = out / f"{lang}.html"
            if dst.exists():
                saved[lang] = "skipped"
                continue
            r = c.get(PAGE_URL.format(lang=lang))
            r.raise_for_status()
            dst.write_bytes(r.content)
            saved[lang] = len(r.content)
            time.sleep(1.0)
    finally:
        if own:
            c.close()
    return saved


def fetch_detail_pages(
    raw_dir: Path, pob_dir: Path, client: httpx.Client | None = None
) -> dict[str, Any]:
    """Fetch bilingual detail pages for list entries absent from PoB.

    PoB-backed uniques use PoB's exact calculable text. Page-only uniques need
    element-wise detail parsing because the listing's inline markup fragments
    modifier lines. The listing href is the URL authority (names containing
    apostrophes do not always map mechanically to their poe2db slug).
    """
    src = raw_dir / "uniques"
    us = parse_page((src / "us.html").read_text(encoding="utf-8"))
    pob_names = {item.name for item in parse_pob_uniques(pob_dir)}
    targets = {
        item.name: item.slug for item in us if item.name not in pob_names and item.slug is not None
    }
    detail = src / "detail"
    detail.mkdir(parents=True, exist_ok=True)
    own = client is None
    c = client or httpx.Client(
        headers={"User-Agent": USER_AGENT}, timeout=60, follow_redirects=True
    )
    fetched = 0
    skipped = 0
    try:
        for name, slug in sorted(targets.items()):
            filename = name.replace(" ", "_")
            for lang in LANGS:
                dst = detail / f"{lang}_{filename}.html"
                if dst.exists():
                    skipped += 1
                    continue
                response = c.get(f"https://poe2db.tw/{lang}/{slug}")
                response.raise_for_status()
                dst.write_bytes(response.content)
                fetched += 1
                time.sleep(1.0)
    finally:
        if own:
            c.close()
    return {"targets": len(targets), "fetched": fetched, "skipped": skipped}


def parse_page(html: str, kr: bool = False) -> list[PageUnique]:
    """목록 페이지 → 유니크 항목들 (이름/베이스/요구/모드)."""
    soup = BeautifulSoup(html, "html.parser")
    groups = _GROUPS_KR if kr else _GROUPS_US
    req_marker = "요구 사항" if kr else "Requires"
    out: list[PageUnique] = []
    for card in soup.select("div.card"):
        header = card.select_one(".card-header")
        if header is None:
            continue
        htext = header.get_text(" ", strip=True)
        group = next((g for prefix, g in groups if htext.startswith(prefix)), None)
        if group is None:
            continue
        row = card.select_one("div.row")
        if row is None:
            continue
        for col in row.find_all("div", recursive=False):
            if not isinstance(col, Tag):
                continue
            lines = [
                line
                for line in col.get_text("\n", strip=True).split("\n")
                if line.strip() and line not in (",", ":")
            ]
            if len(lines) < 2:
                continue
            link = col.select_one("a.UniqueItem[href]")
            slug = str(link.get("href") or "").rstrip("/").rsplit("/", 1)[-1] if link else None
            # 재배(cultivated) 카드는 **베이스타입 줄이 없다** — 이름 다음이 바로 모드다.
            # 예전엔 lines[1]("(100" 같은 모드 조각)을 베이스로 잡아 48건 전부 오염됐다.
            # 베이스는 동명 일반판에서 승계한다(process()).
            if group == "cultivated":
                name, base_type, rest = lines[0], "", lines[1:]
            else:
                name, base_type, rest = lines[0], lines[1], lines[2:]
            requires = None
            if rest and rest[0].startswith(req_marker):
                # "Requires:" 다음은 레벨·능력치 요구 — 개수가 가변이라 패턴으로 끊는다
                req_parts: list[str] = []
                idx = 1
                while idx < len(rest) and _REQ_PART.match(rest[idx]):
                    req_parts.append(rest[idx])
                    idx += 1
                requires = ", ".join(req_parts) or None
                rest = rest[idx:]
            implicits = [line for el in col.select("div.implicitMod") for line in _mod_lines(el)]
            explicits = [line for el in col.select("div.explicitMod") for line in _mod_lines(el)]
            out.append(
                PageUnique(
                    name=name,
                    base_type=base_type,
                    class_group=group,
                    slug=slug,
                    requires=requires,
                    mods=[*implicits, *explicits] if implicits or explicits else rest,
                    implicits=implicits,
                    explicits=explicits,
                )
            )
    return out


def _verify(pob: dict[str, UniqueItem], items: list[dict[str, Any]]) -> dict[str, Any]:
    """완전성 기준 ⑥⑦⑧ (KB_INGEST §4) — 판정하지 않고 리포트만 한다.

    poe2db 쪽은 **정형화 후**(items)를 본다 — KB에 실제로 들어갈 값을 검증해야 하고,
    재배판 베이스 승계 같은 보정이 반영된 뒤라야 중복 key 충돌이 진짜 결함만 가리킨다.

    ⑧ 유니크의 획득 경로(드랍 출처)는 목록 페이지에 없다 → 커버리지 0이 정상 출력이며,
    그 0 자체가 "상세 페이지 수집이 필요하다"는 누락 신호다(조용히 넘어가지 않는다).
    """
    return verification_block(
        cross=[
            cross_source(
                [
                    SourceEntity(
                        key=i["name_en"],
                        name=i["name_en"],
                        facts={"base_type": str(i["base_type"]).strip()},
                    )
                    for i in items
                ],
                [
                    SourceEntity(key=u.name, name=u.name, facts={"base_type": u.base_type.strip()})
                    for u in pob.values()
                ],
                labels=("poe2db", "pob"),
            )
        ],
        substance=[
            substance_floor(
                (
                    SourceEntity(
                        key=i["name_en"],
                        name=i["name_en"],
                        substance=tuple(i["implicits"]) + tuple(i["explicits"]),
                    )
                    for i in items
                ),
                scope="unique:included",
            )
        ],
        acquisition=[
            acquisition_coverage(
                (SourceEntity(key=i["name_en"], name=i["name_en"]) for i in items),
                entity_type="unique",
            )
        ],
    )


def process(raw_dir: Path, pob_dir: Path, out_dir: Path) -> dict[str, Any]:
    """poe2db 목록과 PoB 데이터를 대사해 중간 산출물 + 리포트를 만든다."""
    src = raw_dir / "uniques"
    us = parse_page((src / "us.html").read_text(encoding="utf-8"))
    kr = parse_page((src / "kr.html").read_text(encoding="utf-8"), kr=True)
    pob = {i.name: i for i in parse_pob_uniques(pob_dir)}

    # 한국어: 1.0 페이지는 언어별 목록 수가 다를 수 있다(실측: kr에
    # Reins_of_the_Lord 1건 추가). 실제 href slug + class_group으로 대응하면
    # 동명 재배판 48건도 일반판을 덮어쓰지 않는다. 축약 테스트 픽스처처럼 href가
    # 없는 구형 입력만 기존 위치 대응을 사용한다.
    stable_keys = all(item.slug is not None for item in [*us, *kr])
    us_keys = {(item.slug, item.class_group) for item in us}
    kr_by_key = {(item.slug, item.class_group): item for item in kr}
    aligned = us_keys <= kr_by_key.keys() if stable_keys else len(us) == len(kr)
    kr_only = sorted(
        f"{slug}:{group}" for slug, group in kr_by_key.keys() - us_keys if slug is not None
    )

    # 재배판은 베이스타입 줄이 없다 → 동명 일반판에서 승계
    base_of = {u.name: u.base_type for u in us if u.class_group != "cultivated" and u.base_type}
    base_ko_of: dict[str, str] = {}
    if aligned:
        pairs = (
            ((u, kr_by_key[(u.slug, u.class_group)]) for u in us)
            if stable_keys
            else zip(us, kr, strict=True)
        )
        base_ko_of = {
            u.name: k.base_type for u, k in pairs if u.class_group != "cultivated" and k.base_type
        }
    unresolved_base: list[str] = []

    items: list[dict[str, Any]] = []
    for idx, u in enumerate(us):
        p = pob.get(u.name)
        k = (
            kr_by_key.get((u.slug, u.class_group))
            if stable_keys
            else (kr[idx] if aligned else None)
        )
        base_type = u.base_type or base_of.get(u.name, "")
        base_type_ko = (k.base_type if k else None) or base_ko_of.get(u.name)
        if not base_type:
            unresolved_base.append(u.name)
        items.append(
            {
                "name_en": u.name,
                "name_ko": k.name if k else u.name,
                "base_type": base_type,
                "base_type_ko": base_type_ko,
                "class_group": u.class_group,
                "category": p.category if p else None,
                "requires": u.requires,
                # 모드 값은 PoB(계산 소스, D8) 우선, 없으면 페이지 텍스트
                # 한국어 모드 텍스트는 페이지에서 조각으로 쪼개져 나와 의미 단위 복원이
                # 불가능하다 → 수집하지 않는다 (서술 트랙 ⑤에서 별도 처리)
                "implicits": p.implicits if p else u.implicits,
                "explicits": p.explicits if p else (u.explicits or u.mods),
                "variants": p.variants if p else [],
                "mod_tags": p.mod_tags if p else [],
                "in_pob": p is not None,
            }
        )

    # 비-PoB(page_only) 항목: 상세 페이지가 수집돼 있으면 element-wise 재추출로
    # 목록 페이지 조각화를 대체한다. 카드가 여러 장이면(진행 상태·변종 공존)
    # 자동 선택하지 않고 큐레이션 테이블(unique_fixes)에 맡긴다.
    detail_dir = src / "detail"
    detail_fixed: list[str] = []
    detail_multi_card: list[str] = []
    detail_missing: list[str] = []
    for item in items:
        if item["in_pob"]:
            continue
        slug = item["name_en"].replace(" ", "_")
        us_path = detail_dir / f"us_{slug}.html"
        if not us_path.exists():
            detail_missing.append(item["name_en"])
            continue
        cards = _parse_detail_cards(us_path.read_text(encoding="utf-8"))
        if len(cards) != 1:
            detail_multi_card.append(item["name_en"])
            continue
        item["implicits"] = cards[0]["implicits"]
        item["explicits"] = cards[0]["explicits"]
        kr_path = detail_dir / f"kr_{slug}.html"
        if kr_path.exists():
            kr_cards = _parse_detail_cards(kr_path.read_text(encoding="utf-8"))
            if len(kr_cards) == 1 and len(kr_cards[0]["explicits"]) == len(cards[0]["explicits"]):
                item["explicits_ko"] = kr_cards[0]["explicits"]
        detail_fixed.append(item["name_en"])

    # 큐레이션 보정 — 조각화(코드 생성분·다중 카드)와 롤 선택지 변형 평탄화 교정
    from pok.kb.ingest.unique_fixes import apply_unique_fixes

    unique_fixed = apply_unique_fixes(items)

    pob_only = sorted(set(pob) - {u.name for u in us})
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "uniques.json").write_text(
        json.dumps(items, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    report = {
        "page_items": len(us),
        "kr_items": len(kr),
        "kr_aligned": aligned,
        "kr_only": kr_only,
        "cultivated_base_inherited": sum(
            1 for u in us if u.class_group == "cultivated" and base_of.get(u.name)
        ),
        "unresolved_base_type": unresolved_base,
        "detail_fixed": len(detail_fixed),
        "detail_multi_card": detail_multi_card,
        "detail_missing": detail_missing,
        "unique_fixed": unique_fixed,
        "pob_items": len(pob),
        "matched_pob": sum(1 for i in items if i["in_pob"]),
        "page_only": sum(1 for i in items if not i["in_pob"]),
        "pob_only": len(pob_only),
        "pob_only_sample": pob_only[:20],
        "verification": _verify(pob, items),
    }
    (raw_dir / "uniques" / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return report


def _base_categories(records: dict[str, Any]) -> dict[str, str]:
    """정본 베이스 레코드의 이름(영/한) → 계열. 유니크 계열 상속용."""
    out: dict[str, str] = {}
    for rec in records.values():
        data = rec.raw.get("data") or {}
        if not data.get("spawn_tags") or not data.get("category"):
            continue  # 베이스만 — 유니크는 spawn_tags가 없다
        name = rec.raw.get("name") or {}
        for key in (name.get("en"), name.get("ko")):
            if key:
                out[str(key)] = str(data["category"])
    return out


def _unique_category(item: dict[str, Any], base_cats: dict[str, str]) -> str | None:
    """유니크의 계열 — PoB 유니크 파일명이 기본이되, **베이스가 알면 베이스를 따른다.**

    `Uniques/staff.lua`가 그 반례다: 육척봉(Warstaff) 유니크와 시전 지팡이(Staff)
    유니크가 한 파일에 섞여 있어 파일명으로는 갈리지 않는다. 파일명만 믿으면
    `갇힌 신의 기둥`(Long Quarterstaff)이 시전 지팡이로 보인다 — 실측 2026-08-05:
    한 세션이 그걸 보고 육척봉 빌드에 caster 전제를 세웠다.

    실측 0.5.4b: 유니크 476건 중 파일명과 베이스 계열이 어긋나는 건 7건(전부
    staff→warstaff)이고 469건은 일치, base_type 미해소 0건이다. 그래서 상속을
    기본으로 두고 파일명은 폴백으로 남긴다.

    `sources`의 `Data/Uniques/<파일>.lua` 참조는 **파일명 그대로** 둔다 — 그건
    계열이 아니라 출처 경로다.
    """
    for key in (item.get("base_type"), item.get("base_type_ko")):
        if key and (cat := base_cats.get(str(key))):
            return cat
    cat = item.get("category")
    return str(cat) if cat else None


def _to_record(
    item: dict[str, Any], patch: str, base_cats: dict[str, str] | None = None
) -> dict[str, Any]:
    from pok.kb.ingest.merge import POB_COMMIT, slug_to_id_part

    data: dict[str, Any] = {
        "rarity": "unique",
        "base_type": item["base_type"],
        "class_group": item["class_group"],
        "implicits": item["implicits"],
        "explicits": item["explicits"],
    }
    for key in ("base_type_ko", "requires", "explicits_ko", "radius", "limited_to"):
        if item.get(key):
            data[key] = item[key]
    if category := _unique_category(item, base_cats or {}):
        data["category"] = category
    if item.get("variants"):
        data["variants"] = item["variants"]
    if item.get("mod_tags"):
        data["mod_tags"] = item["mod_tags"]
    if not item["in_pob"]:
        data["pob_computable"] = False

    sources: list[dict[str, Any]] = [
        {
            "src": "poe2db",
            "ref": f"https://poe2db.tw/us/{item['name_en'].replace(' ', '_')}",
            "patch": patch,
        }
    ]
    if item["in_pob"]:
        sources.append(
            {
                "src": "pob",
                "ref": f"Data/Uniques/{item['category']}.lua",
                "patch": patch,
                "pob": POB_COMMIT,
            }
        )
    # Cultivated(재배) 판은 같은 이름의 별개 아이템 — id로 구분한다 (0.5.4b: 48건)
    suffix = "-cultivated" if item["class_group"] == "cultivated" else ""
    return {
        "id": f"item.{slug_to_id_part(item['name_en'])}{suffix}",
        "type": "Item",
        "name": {"ko": item["name_ko"], "en": item["name_en"]},
        "tags": [],  # 유니크엔 게임 공식 태그가 없다 (모드 태그는 data.mod_tags)
        "data": data,
        "verification": "GAME_DATA" if item["in_pob"] else "SUPPORTED_INFERENCE",
        "sources": sources,
    }


def merge(out_dir: Path, knowledge: Path, patch: str) -> dict[str, Any]:
    """중간 산출물 → knowledge/game-data/uniques/uniques.ndjson."""
    from pok.kb.ingest.merge import MACHINE_VERIFICATION, keep_human_verdict
    from pok.kb.store import load as store_load
    from pok.kb.store import write_shard

    items = json.loads((out_dir / "uniques.json").read_text(encoding="utf-8"))
    # 샤드를 통째로 다시 쓰므로, 이미 정본에 있는 사람 판정(IN_GAME·CONTRADICTED)을
    # 먼저 읽어 둔다 — 없으면 재실행마다 기계 라벨로 되돌아간다.
    before = store_load(knowledge.parent).records
    base_cats = _base_categories(before)
    records: list[dict[str, Any]] = []
    kept_verdicts = 0
    seen: set[str] = set()
    for item in items:
        rec = _to_record(item, patch, base_cats)
        if rec["id"] in seen:
            continue
        seen.add(rec["id"])
        prev = before.get(rec["id"])
        if prev is not None and prev.raw.get("verification") not in MACHINE_VERIFICATION:
            rec = keep_human_verdict(prev.raw, rec)
            kept_verdicts += 1
        records.append(rec)

    dst = knowledge / "game-data" / "uniques"
    shard = dst / "uniques.ndjson"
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
    # 쓰기는 store 단일 경로로 (B-6): 원자적 + 근거 없는 레코드 감소 거부
    # 현 스냅샷 미등재만으로 게임 제거를 단정하지 않는다. 특히 과거 UsageProfile이
    # 참조하는 유니크를 지우면 KB 전체 참조 무결성이 깨진다. 원장 판정 전까지 보존한다.
    write_shard(shard, records, root=knowledge.parent, validate=False)
    after = store_load(knowledge.parent)
    return {
        "written": snapshot_written,
        "preserved_deletion_candidates": len(deletion_candidates),
        "human_verdicts_kept": kept_verdicts,  # 사람 판정 라벨 유지분 (재실행이 덮지 않았다)
        "deletion_candidates": sorted(deletion_candidates),
        "kb_total": len(after.records),
    }


__all__ = ["PageUnique", "asdict", "fetch_pages", "merge", "parse_page", "process"]
