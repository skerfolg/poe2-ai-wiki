"""Native regression coverage for snapshot-derived PoB data dumps."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from pok.common.paths import project_root
from pok.pob.versions import find_luajit


def _luajit() -> str | None:
    try:
        return find_luajit()
    except FileNotFoundError:
        return None


@pytest.mark.skipif(_luajit() is None, reason="LuaJIT 없음")
def test_1_0_factory_wrapped_bases_are_dumped_with_variants(tmp_path: Path) -> None:
    pob_src = tmp_path / "pob-src"
    bases_dir = pob_src / "Data" / "Bases"
    bases_dir.mkdir(parents=True)
    shutil.copyfile(
        project_root() / "tests" / "fixtures" / "pob_dump" / "bases_factory.lua",
        bases_dir / "test.lua",
    )
    skills_dir = pob_src / "Data" / "Skills"
    skills_dir.mkdir()
    shutil.copyfile(
        project_root() / "tests" / "fixtures" / "pob_dump" / "skills_factory.lua",
        skills_dir / "test.lua",
    )
    out_dir = tmp_path / "dump"
    out_dir.mkdir()

    subprocess.run(
        [
            str(_luajit()),
            str(project_root() / "scripts" / "pob_dump.lua"),
            str(pob_src),
            str(out_dir),
        ],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )

    dumped = json.loads((out_dir / "bases.json").read_text(encoding="utf-8"))
    base = dumped["Metadata/Items/Test/Base1"]
    assert base["name"] == "Test Base"
    assert base["implicit"] == "Second implicit"
    assert base["_base_file"] == "test"
    assert [variant["implicit"] for variant in base["_variants"]] == [
        "First implicit",
        "Second implicit",
    ]
    skills = json.loads((out_dir / "skills.json").read_text(encoding="utf-8"))
    assert skills["test"]["TestSkill"]["name"] == "Test Skill"
    assert skills["test"]["TestSkill"]["mods"][0]["__stub"] == "mod"
