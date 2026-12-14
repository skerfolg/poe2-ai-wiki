"""The SimpleGraphic-to-stock-LuaJIT derivation is immutable and fail-closed."""

from __future__ import annotations

import hashlib
import subprocess

import pytest

from pok.pob import runtime_derivation


def test_syntax_lowering_ignores_strings_and_comments_and_preserves_rhs_precedence():
    source = (
        'value += "x" .. suffix\n'
        'literal = "other += ignored and row?.ignored"\n'
        "-- comment += ignored and row?.ignored\n"
        "selected = row?.items[keys[index]].name\n"
    )

    lowered, augmented = runtime_derivation._lower_augmented_assignments(source)
    lowered, optional = runtime_derivation._lower_optional_chaining(lowered)

    assert 'value = value + ("x" .. suffix)' in lowered
    assert 'literal = "other += ignored and row?.ignored"' in lowered
    assert "-- comment += ignored and row?.ignored" in lowered
    assert "selected = (row and row.items[keys[index]].name)" in lowered
    assert augmented == 1
    assert optional == 1


def test_inventory_orders_canonical_posix_names_by_utf8_bytes(tmp_path):
    files = []
    for name, content in (
        ("src/z.lua", b"z"),
        ("src/A.lua", b"A"),
        ("src/\u00e9.lua", b"unicode"),
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        files.append(path)

    actual = runtime_derivation._inventory(tmp_path, reversed(files))
    digest = hashlib.sha256()
    for name, raw in sorted(
        (
            (path.relative_to(tmp_path).as_posix().encode("utf-8"), path.read_bytes())
            for path in files
        ),
        key=lambda entry: entry[0],
    ):
        digest.update(len(name).to_bytes(8, "big"))
        digest.update(name)
        digest.update(len(raw).to_bytes(8, "big"))
        digest.update(raw)

    assert actual == {"sha256": digest.hexdigest(), "files": 3, "bytes": 9}


def test_derivation_is_reproducible_and_refuses_to_repair_tampering(tmp_path, monkeypatch):
    source = tmp_path / "upstream"
    files = {
        "src/HeadlessWrapper.lua": b"return true\n",
        "src/Main.lua": b'value += "suffix"\n',
        "runtime/lua/xml.lua": b"return {}\n",
        "runtime/lua/blob.bin": b"\x00preserve\r\n\xff\n",
    }
    for name, content in files.items():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    subprocess.run(["git", "init", "-q", source], check=True, encoding="utf-8")
    subprocess.run(
        ["git", "-C", source, "config", "user.name", "test"],
        check=True,
        encoding="utf-8",
    )
    subprocess.run(
        ["git", "-C", source, "config", "user.email", "test@example.invalid"],
        check=True,
        encoding="utf-8",
    )
    subprocess.run(
        ["git", "-C", source, "config", "core.autocrlf", "true"],
        check=True,
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", source, "add", "."], check=True, encoding="utf-8")
    subprocess.run(
        ["git", "-C", source, "commit", "-qm", "fixture"],
        check=True,
        encoding="utf-8",
    )
    commit = subprocess.run(
        ["git", "-C", source, "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout.strip()
    monkeypatch.setitem(
        runtime_derivation._EXPECTED,
        commit,
        {
            "augmented_assignment": 1,
            "optional_chaining": 0,
            "continue": 0,
            "expression_lambda": 0,
        },
    )
    output = tmp_path / "derived-a"

    first = runtime_derivation.derive_runtime(source, output, commit)
    source_files = runtime_derivation._source_files
    monkeypatch.setattr(
        runtime_derivation,
        "_source_files",
        lambda root, sha: tuple(reversed(source_files(root, sha))),
    )
    independent = runtime_derivation.derive_runtime(source, tmp_path / "derived-b", commit)
    second = runtime_derivation.derive_runtime(source, output, commit)

    assert first == independent == second
    assert first["identity"] == runtime_derivation._manifest_identity(first)
    assert first["transform_counts"]["augmented_assignment"] == 1
    assert (source / "src/Main.lua").read_bytes() == files["src/Main.lua"]
    assert (output / "src/Main.lua").read_text(encoding="utf-8") == ('value = value + ("suffix")\n')
    assert (output / "runtime/lua/blob.bin").read_bytes() == files["runtime/lua/blob.bin"]

    # A cached Windows checkout may hold CRLF worktree files while Git's pinned
    # blobs remain LF. Existing and independent output identities must still be
    # the exact blob-derived identity, without touching unrelated binary bytes.
    for name, content in files.items():
        if name.endswith(".lua"):
            (source / name).write_bytes(content.replace(b"\n", b"\r\n"))
    status = subprocess.run(
        ["git", "-C", source, "diff", "--name-only"],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert status.stdout == ""
    from_crlf = runtime_derivation.derive_runtime(source, tmp_path / "derived-crlf", commit)
    cached_from_crlf = runtime_derivation.derive_runtime(source, output, commit)
    assert from_crlf == cached_from_crlf == first
    assert (tmp_path / "derived-crlf/src/Main.lua").read_bytes() == (
        b'value = value + ("suffix")\n'
    )
    assert (tmp_path / "derived-crlf/runtime/lua/blob.bin").read_bytes() == files[
        "runtime/lua/blob.bin"
    ]

    smoke_log = tmp_path / "smoke-logs" / "pob-smoke.log"
    smoke_log.parent.mkdir()
    smoke_log.write_text("POK_OK\n", encoding="utf-8")
    assert runtime_derivation.derive_runtime(source, output, commit) == first
    assert not smoke_log.is_relative_to(output)

    original_transform = runtime_derivation._transform

    def changed_transform(relative, raw):
        transformed, counts = original_transform(relative, raw)
        if relative == "src/Main.lua":
            transformed += b"-- changed implementation\n"
        return transformed, counts

    monkeypatch.setattr(runtime_derivation, "_transform", changed_transform)
    with pytest.raises(runtime_derivation.DerivationError, match="stale derived runtime"):
        runtime_derivation.derive_runtime(source, output, commit)
    monkeypatch.setattr(runtime_derivation, "_transform", original_transform)

    (output / "src/Main.lua").write_text("tampered\n", encoding="utf-8", newline="\n")
    with pytest.raises(runtime_derivation.DerivationError, match="content hash mismatch"):
        runtime_derivation.derive_runtime(source, output, commit)
    assert (output / "src/Main.lua").read_text(encoding="utf-8") == "tampered\n"
