"""Both supported OS jobs must run native Python adapters, not only the Lua spike."""

from pathlib import Path


def test_native_ci_covers_python_adapters_and_owned_process_lifecycle():
    source = (Path(__file__).resolve().parents[2] / ".github/workflows/pob-smoke.yml").read_text(
        encoding="utf-8"
    )
    assert "windows-latest" in source and "macos-latest" in source
    assert 'python-version: "3.12"' in source
    assert "external/pob" in source and "var/pob-derived" in source
    assert 'dir="external/pob/${POB_COMMIT:0:7}"' in source
    assert source.count("python -m pok.pob.runtime_derivation") == 2
    assert "msystem: CLANG64" in source
    assert "mingw-w64-clang-x86_64-luajit" in source
    assert "msystem: MINGW64" not in source
    assert "msystem: UCRT64" not in source
    assert "simplegraphic-to-luajit-v1/src" in source
    assert "var/pob-derived\n" not in source
    assert "refusing to reuse derived runtime" in source
    assert 'git -C "$source_dir" clean -ffdx' in source
    assert 'git -C "$source_dir" diff --name-only' in source
    assert 'git -C "$source_dir" diff --cached --name-only HEAD' in source
    assert "--untracked-files=no" not in source
    assert "github.event.pull_request.head.sha || github.sha" in source
    assert "candidate_sha=$CANDIDATE_SHA" in source
    assert 'tee "$log"' in source and 'grep -q "^POK_OK$" "$log"' in source
    assert "Verify derived identity after smoke" in source
    assert "pob-derivation-${{ runner.os }}-${{ env.CANDIDATE_SHA }}" in source
    assert "Verify derived identity after smoke\n        shell: bash" in source
    assert "runtime/derivation.json" in source
    assert "POK_LUAJIT=" in source
    assert "python -m pytest tests/integration tests/unit/test_owned_process.py" in source
    assert "--junitxml=native-results.xml" in source
    assert "if: always()" in source and "path: native-results.xml" in source
