"""PoB 스냅샷 해석 — 커밋 고정·경로·LuaJIT 발견 (AD-2/D4/D21).

스냅샷 = `external/pob/<short-sha>/` 독립 클론. 새 버전은 새 클론(덮어쓰기 금지).
어떤 스냅샷이 정본인지는 `knowledge/ingest/manifest.json`의 `pob_commit`이 결정한다
— KB와 계산 오라클이 같은 증거 체인에 묶인다(KB_INGEST §5).
"""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from pok.common.paths import project_root
from pok.pob.runtime_derivation import (
    MANIFEST,
    TRANSFORM_ID,
    derived_runtime_path,
    ensure_derived_runtime,
)

POB_REPO = "https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2.git"


@dataclass(frozen=True)
class PobSnapshot:
    """검증된 PoB 실행 스냅샷 — 원본 commit과 파생 runtime을 함께 식별한다."""

    commit: str  # 전체 SHA (manifest 기록값)
    root: Path  # var/pob-derived/<pin>-<transform>/
    src_dir: Path  # derived HeadlessWrapper.lua 가 있는 곳
    runtime_identity: str | None = None  # derived-runtime manifest identity
    source_root: Path | None = None  # immutable external/pob/<short>/

    @property
    def short(self) -> str:
        return self.commit[:7]


def pinned_commit(root: Path | None = None) -> str:
    """manifest.json의 pob_commit — KB가 근거한 바로 그 PoB."""
    manifest = (root or project_root()) / "knowledge" / "ingest" / "manifest.json"
    commit = json.loads(manifest.read_text(encoding="utf-8")).get("pob_commit", "")
    if not commit:
        raise RuntimeError(f"manifest에 pob_commit 없음: {manifest}")
    return str(commit)


def runtime_declaration(root: Path | None = None) -> dict[str, object]:
    """Configured PoB pin for clients, deliberately not an execution identity."""
    result: dict[str, object] = {
        "format": "pok.pob-runtime-declaration.v1",
        "claim": "configured_pin_not_observed_execution",
    }
    try:
        base = root or project_root()
        commit = pinned_commit(base)
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError("Expected a full configured PoB commit")
        result.update(
            status="declared",
            pob_commit=commit,
            runtime_transform=TRANSFORM_ID,
            snapshot_available=(
                base / "external/pob" / commit[:7] / "src/HeadlessWrapper.lua"
            ).is_file(),
            derived_runtime_available=(derived_runtime_path(base, commit) / MANIFEST).is_file(),
        )
    except (OSError, ValueError, RuntimeError) as exc:
        result.update(status="unavailable", pob_commit=None, reason=type(exc).__name__)
    return result


def resolve_snapshot(root: Path | None = None, commit: str | None = None) -> PobSnapshot:
    """스냅샷 디렉터리를 찾아 검증한다. 없으면 준비 방법을 담아 실패."""
    base = root or project_root()
    sha = commit or pinned_commit(base)
    snap_root = base / "external" / "pob" / sha[:7]
    src = snap_root / "src"
    if not (src / "HeadlessWrapper.lua").exists():
        # ⛔ `git clone`을 안내하지 않는다 — 전체 히스토리(1.5GB)를 끌어오는데 쓰는 건
        # 커밋 하나뿐이다(실측 2026-08-13: 클론 1.9GB vs 얕은 fetch 746MB, 내용 동일).
        # pob-smoke.yml이 쓰는 것과 같은 4줄이다.
        raise FileNotFoundError(
            f"PoB 스냅샷 없음: {snap_root}\n"
            f"준비:\n"
            f"  git init {snap_root}\n"
            f"  git -C {snap_root} remote add origin {POB_REPO}\n"
            f"  git -C {snap_root} fetch --depth 1 origin {sha}\n"
            f"  git -C {snap_root} checkout FETCH_HEAD"
        )
    runtime_root, derivation = ensure_derived_runtime(base, snap_root, sha)
    return PobSnapshot(
        commit=sha,
        root=runtime_root,
        src_dir=runtime_root / "src",
        runtime_identity=str(derivation["identity"]),
        source_root=snap_root,
    )


def find_luajit() -> str:
    """LuaJIT 실행 파일 — POK_LUAJIT 환경변수 > PATH (Win/mac 공통, D21)."""
    override = os.environ.get("POK_LUAJIT")
    if override:
        if not Path(override).exists():
            raise FileNotFoundError(f"POK_LUAJIT 경로가 없음: {override}")
        return override
    found = shutil.which("luajit")
    if found is None:
        raise FileNotFoundError(
            "luajit을 찾지 못함 — PATH에 추가하거나 POK_LUAJIT로 지정 "
            "(mac: brew install luajit / Windows: MSYS2 mingw-w64-ucrt-x86_64-luajit)"
        )
    return found
