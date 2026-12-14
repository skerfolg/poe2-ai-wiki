"""Derive an immutable stock-LuaJIT runtime from the exact upstream PoB pin.

PoB 0.25.0 is authored for the bundled SimpleGraphic Lua dialect.  The project
uses stock LuaJIT on macOS and in its portable worker, so the pinned source is
copied to ``var/`` and only the dialect syntax is lowered.  The upstream clone
is never edited.  Both source and derived trees are content-addressed in a
fail-closed manifest that pok-ui can reproduce and compare byte-for-byte.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from pok.common.paths import var_dir
from pok.common.stdio import force_utf8_stdio

FORMAT = "pok.pob-derived-runtime.v1"
TRANSFORM_ID = "simplegraphic-to-luajit-v1"
MANIFEST = "runtime/derivation.json"
PROVENANCE = "tracked upstream src and runtime/lua files; visual-only assets excluded"
_VISUAL_SUFFIXES = {".png", ".jpg", ".jpeg", ".tga", ".tgf", ".webp"}
_EXPECTED = {
    "9a094f80853e72e5ca4a71530363dd5ea478dcb0": {
        "augmented_assignment": 24,
        "optional_chaining": 11,
        "continue": 4,
        "expression_lambda": 1,
    }
}


class DerivationError(RuntimeError):
    """The source or derived runtime did not match its declared identity."""


_LONG_OPEN = re.compile(r"\[(=*)\[")
_LONG_COMMENT_OPEN = re.compile(r"--\[(=*)\[")


def _git(root: Path, *args: str) -> str:
    from pok.pob.runner import run_native_capture

    git = shutil.which("git")
    if git is None:
        raise DerivationError("git is required to verify the immutable PoB source")
    result = run_native_capture(
        [git, "-c", f"safe.directory={root.as_posix()}", "-C", str(root), *args],
        cwd=root,
        env=dict(os.environ),
        encoding="utf-8",
        timeout=60,
    )
    if result.returncode:
        raise DerivationError(f"unable to verify PoB source: {args[0]}")
    return result.stdout.rstrip("\n")


def _is_visual(path: Path) -> bool:
    return path.suffix.lower() in _VISUAL_SUFFIXES or path.name.lower().endswith(".dds.zst")


def _source_files(root: Path, commit: str) -> tuple[Path, ...]:
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise DerivationError("a full lowercase PoB commit is required")
    if _git(root, "rev-parse", "HEAD") != commit:
        raise DerivationError("PoB checkout HEAD does not match the declared commit")
    if _git(root, "diff", "--name-only") or _git(root, "diff", "--cached", "--name-only", "HEAD"):
        raise DerivationError("PoB checkout has tracked modifications")
    names = _git(root, "ls-files", "-z", "--", "src", "runtime/lua").split("\0")
    files = tuple(
        root / name
        for name in names
        if name and not _is_visual(Path(name)) and (root / name).is_file()
    )
    if not files or root / "src/HeadlessWrapper.lua" not in files:
        raise DerivationError("tracked headless PoB source inventory is incomplete")
    return files


def _source_contents(root: Path, files: Iterable[Path], commit: str) -> dict[str, bytes]:
    """Read exact pinned Git blobs, never host-converted checkout bytes."""
    from pok.pob.runner import run_native_capture_bytes

    ordered = _ordered_files(root, files)
    relative_names = [relative for _, relative, _ in ordered]
    if any("\n" in relative or "\r" in relative for relative in relative_names):
        raise DerivationError("runtime Git paths cannot contain line breaks")
    requests = b"".join(f"{commit}:{relative}\n".encode() for relative in relative_names)
    git = shutil.which("git")
    if git is None:
        raise DerivationError("git is required to read immutable PoB blobs")
    result = run_native_capture_bytes(
        [
            git,
            "-c",
            f"safe.directory={root.as_posix()}",
            "-C",
            str(root),
            "cat-file",
            "--batch",
        ],
        cwd=root,
        env=dict(os.environ),
        timeout=60,
        stdin_bytes=requests,
    )
    if result.returncode:
        raise DerivationError("unable to read canonical PoB Git blobs")
    payload = result.stdout
    cursor = 0
    contents: dict[str, bytes] = {}
    for relative in relative_names:
        header_end = payload.find(b"\n", cursor)
        if header_end < 0:
            raise DerivationError(f"truncated Git blob header: {relative}")
        header = payload[cursor:header_end].split()
        if len(header) != 3 or header[1] != b"blob":
            raise DerivationError(f"runtime source is not a Git blob: {relative}")
        try:
            size = int(header[2])
        except ValueError as exc:
            raise DerivationError(f"invalid Git blob size: {relative}") from exc
        start, end = header_end + 1, header_end + 1 + size
        if end >= len(payload) or payload[end : end + 1] != b"\n":
            raise DerivationError(f"truncated Git blob content: {relative}")
        contents[relative] = payload[start:end]
        cursor = end + 1
    if cursor != len(payload):
        raise DerivationError("unexpected trailing Git blob protocol bytes")
    return contents


def _ordered_files(base: Path, files: Iterable[Path]) -> tuple[tuple[bytes, str, Path], ...]:
    """Order inventory entries by canonical relative POSIX UTF-8 path bytes.

    ``Path`` ordering inherits host path semantics, including platform-specific
    case handling.  Runtime identity must not, so every caller shares this one
    explicit byte ordering and rejects duplicate canonical names.
    """
    resolved_base = base.resolve()
    entries: list[tuple[bytes, str, Path]] = []
    seen: set[bytes] = set()
    for supplied in files:
        path = supplied.resolve()
        if not path.is_file() or not path.is_relative_to(resolved_base):
            raise DerivationError(f"runtime inventory escapes or is missing: {supplied}")
        relative = path.relative_to(resolved_base).as_posix()
        encoded = relative.encode("utf-8")
        if encoded in seen:
            raise DerivationError(f"duplicate canonical runtime path: {relative}")
        seen.add(encoded)
        entries.append((encoded, relative, path))
    return tuple(sorted(entries, key=lambda entry: entry[0]))


def _inventory(
    base: Path,
    files: Iterable[Path],
    *,
    contents: Mapping[str, bytes] | None = None,
) -> dict[str, Any]:
    digest = hashlib.sha256()
    count = byte_count = 0
    used: set[str] = set()
    for name, relative, path in _ordered_files(base, files):
        raw = path.read_bytes() if contents is None else contents[relative]
        used.add(relative)
        digest.update(len(name).to_bytes(8, "big"))
        digest.update(name)
        digest.update(len(raw).to_bytes(8, "big"))
        digest.update(raw)
        count += 1
        byte_count += len(raw)
    if not count:
        raise DerivationError("runtime inventory is empty")
    if contents is not None and used != set(contents):
        raise DerivationError("canonical Git blob inventory does not match runtime paths")
    return {"sha256": digest.hexdigest(), "files": count, "bytes": byte_count}


def _mask_lua_non_code(text: str) -> str:
    """Mask strings and comments while preserving offsets and newlines."""
    out = list(text)
    i = 0

    def mask(start: int, end: int) -> None:
        for index in range(start, end):
            if out[index] not in "\r\n":
                out[index] = " "

    while i < len(text):
        if text.startswith("--", i):
            long = _LONG_COMMENT_OPEN.match(text, i)
            if long:
                close = "]" + long.group(1) + "]"
                end = text.find(close, long.end())
                end = len(text) if end < 0 else end + len(close)
            else:
                end = text.find("\n", i)
                end = len(text) if end < 0 else end
            mask(i, end)
            i = end
            continue
        if text[i] in {'"', "'"}:
            quote, end = text[i], i + 1
            while end < len(text):
                if text[end] == "\\":
                    end += 2
                elif text[end] == quote:
                    end += 1
                    break
                else:
                    end += 1
            mask(i, min(end, len(text)))
            i = end
            continue
        long = _LONG_OPEN.match(text, i)
        if long:
            close = "]" + long.group(1) + "]"
            end = text.find(close, long.end())
            end = len(text) if end < 0 else end + len(close)
            mask(i, end)
            i = end
            continue
        i += 1
    return "".join(out)


_SAFE_LHS = r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*|\[[A-Za-z_]\w*\])*"
_ASSIGN = re.compile(rf"(?P<lhs>\b{_SAFE_LHS})[ \t]*(?P<op>\.\.|[+\-*/%])[ \t]*=")


def _lower_augmented_assignments(text: str) -> tuple[str, int]:
    lines = text.splitlines(keepends=True)
    changed = 0
    for line_index, line in enumerate(lines):
        masked = _mask_lua_non_code(line)
        replacements: list[tuple[int, int, str]] = []
        for match in _ASSIGN.finditer(masked):
            tail = masked[match.end() :]
            boundary = re.search(r"(?:^|[ \t])(?P<keyword>elseif|else|end)\b", tail)
            rhs_end = (
                match.end() + boundary.start("keyword") if boundary else len(line.rstrip(" \t\r\n"))
            )
            rhs = line[match.end() : rhs_end].strip()
            if not rhs:
                raise DerivationError("augmented assignment has no right-hand expression")
            lhs, op = match.group("lhs"), match.group("op")
            replacements.append((match.start(), rhs_end, f"{lhs} = {lhs} {op} ({rhs})"))
        for start, end, replacement in reversed(replacements):
            line = line[:start] + replacement + line[end:]
            changed += 1
        lines[line_index] = line
    lowered = "".join(lines)
    if _ASSIGN.search(_mask_lua_non_code(lowered)):
        raise DerivationError("unlowered augmented assignment remains")
    return lowered, changed


def _optional_matches(masked: str) -> list[tuple[int, int, str, str]]:
    matches: list[tuple[int, int, str, str]] = []
    search_from = 0
    while (optional_at := masked.find("?.", search_from)) >= 0:
        base_match = re.search(rf"(?P<base>\b{_SAFE_LHS})$", masked[:optional_at])
        if base_match is None:
            raise DerivationError("unsupported optional-chaining base expression")
        index = optional_at + 2

        def consume_brackets(start: int) -> int:
            depth, cursor = 0, start
            while cursor < len(masked):
                if masked[cursor] == "[":
                    depth += 1
                elif masked[cursor] == "]":
                    depth -= 1
                    if depth == 0:
                        return cursor + 1
                cursor += 1
            raise DerivationError("unclosed optional-chaining index")

        if index < len(masked) and masked[index] == "[":
            end = consume_brackets(index)
        else:
            identifier = re.match(r"[A-Za-z_]\w*", masked[index:])
            if identifier is None:
                raise DerivationError("unsupported optional-chaining member")
            end = index + identifier.end()
        while end < len(masked):
            if masked[end] == ".":
                identifier = re.match(r"[A-Za-z_]\w*", masked[end + 1 :])
                if identifier is None:
                    break
                end += 1 + identifier.end()
            elif masked[end] == "[":
                end = consume_brackets(end)
            else:
                break
        matches.append((base_match.start(), end, base_match.group("base"), masked[index:end]))
        search_from = end
    return matches


def _lower_optional_chaining(text: str) -> tuple[str, int]:
    changed = 0
    while True:
        masked = _mask_lua_non_code(text)
        matches = _optional_matches(masked)
        if not matches:
            break
        for start, end, base, tail in reversed(matches):
            access = tail if tail.startswith("[") else "." + tail
            replacement = f"({base} and {base}{access})"
            text = text[:start] + replacement + text[end:]
            changed += 1
    if "?." in _mask_lua_non_code(text):
        raise DerivationError("unsupported optional-chaining expression remains")
    return text, changed


def _require_line(lines: list[str], number: int, expected: str) -> None:
    if number > len(lines) or lines[number - 1].rstrip("\r\n") != expected:
        raise DerivationError(f"continue transform anchor changed at line {number}")


def _lower_continue(relative: str, text: str) -> tuple[str, int]:
    """Lower the four bare ``continue`` statements in the pinned snapshot."""
    lines = text.splitlines(keepends=True)
    inserts: dict[int, list[str]] = {}
    replacements: dict[int, str] = {}
    if relative == "src/Modules/BuildExportPoE2.lua":
        _require_line(lines, 147, "\t\t\tif not activeGem then continue end")
        replacements[147] = (
            "\t\t\tif not activeGem then goto __pok_continue_build_skill_group end\n"
        )
        inserts[176] = ["\t\t::__pok_continue_build_skill_group::\n"]
    elif relative == "src/Classes/Item.lua":
        for number, expected in (
            (752, "\t\t\t\t\t\tcontinue"),
            (1699, "\t\t\t\t\tcontinue"),
            (1711, "\t\t\t\t\t\t\tcontinue"),
        ):
            _require_line(lines, number, expected)
        replacements.update(
            {
                752: "\t\t\t\t\t\tgoto __pok_continue_affix\n",
                1699: "\t\t\t\t\t\tgoto __pok_continue_magnitude_mod\n",
                1711: "\t\t\t\t\t\t\t\tgoto __pok_continue_scaled_mod\n",
            }
        )
        inserts.update(
            {
                770: ["\t\t\t\t\t::__pok_continue_affix::\n"],
                1698: ["\t\t\t\tdo\n"],
                1709: ["\t\t\t\t\t\tdo\n"],
                1761: [
                    "\t\t\t\t\t\tend\n",
                    "\t\t\t\t\t\t::__pok_continue_scaled_mod::\n",
                ],
                1763: [
                    "\t\t\t\tend\n",
                    "\t\t\t\t::__pok_continue_magnitude_mod::\n",
                ],
            }
        )
    else:
        return text, 0
    out: list[str] = []
    for number, line in enumerate(lines, 1):
        out.extend(inserts.get(number, ()))
        out.append(replacements.get(number, line))
    lowered = "".join(out)
    masked = _mask_lua_non_code(lowered)
    bare = sum(
        1
        for line in masked.splitlines()
        if re.fullmatch(r"\s*continue\s*", line) or re.search(r"\bthen\s+continue\s+end\b", line)
    )
    if bare:
        raise DerivationError(f"{relative}: unlowered continue remains")
    return lowered, len(replacements)


def _lower_expression_lambda(relative: str, text: str) -> tuple[str, int]:
    """Lower the one expression lambda in the pinned snapshot."""
    if relative != "src/Modules/CalcOffence.lua":
        return text, 0
    lines = text.splitlines(keepends=True)
    source = (
        "\t\tlocal critMetatable = { __index = |_, key| -> "
        "skillCfg.skillCond[key] or cfg.skillCond[key] }"
    )
    _require_line(lines, 5539, source)
    newline = "\r\n" if lines[5538].endswith("\r\n") else "\n"
    lines[5538] = (
        "\t\tlocal critMetatable = { __index = function(_, key) return "
        f"skillCfg.skillCond[key] or cfg.skillCond[key] end }}{newline}"
    )
    return "".join(lines), 1


def _transform(relative: str, raw: bytes) -> tuple[bytes, dict[str, int]]:
    if not relative.endswith(".lua"):
        return raw, {name: 0 for name in _EXPECTED[next(iter(_EXPECTED))]}
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DerivationError(f"non-UTF-8 Lua source: {relative}") from exc
    if not any(
        token in text
        for token in ("+=", "-=", "*=", "/=", "%=", "..=", "?.", "continue", "|_, key| ->")
    ):
        return raw, {name: 0 for name in _EXPECTED[next(iter(_EXPECTED))]}
    text, augmented = _lower_augmented_assignments(text)
    text, optional = _lower_optional_chaining(text)
    text, continued = _lower_continue(relative, text)
    text, expression_lambda = _lower_expression_lambda(relative, text)
    return text.encode("utf-8"), {
        "augmented_assignment": augmented,
        "optional_chaining": optional,
        "continue": continued,
        "expression_lambda": expression_lambda,
    }


def _manifest_identity(payload: dict[str, Any]) -> str:
    body = {key: value for key, value in payload.items() if key != "identity"}
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _derived_files(root: Path) -> tuple[Path, ...]:
    return tuple(
        path
        for directory in (root / "src", root / "runtime/lua")
        for path in directory.rglob("*")
        if path.is_file()
    )


def _replay_transform(
    upstream_root: Path,
    source_files: Iterable[Path],
    source_contents: Mapping[str, bytes],
    commit: str,
    *,
    write_root: Path | None = None,
    verify_root: Path | None = None,
) -> tuple[dict[str, int], dict[str, dict[str, Any]]]:
    """Apply the current reviewed transform, optionally writing or verifying bytes."""
    if write_root is not None and verify_root is not None:
        raise DerivationError("transform replay cannot write and verify simultaneously")
    expected = _EXPECTED.get(commit)
    if expected is None:
        raise DerivationError(f"no reviewed syntax contract for PoB commit {commit}")
    totals = {name: 0 for name in expected}
    changed: dict[str, dict[str, Any]] = {}
    for _, relative, _ in _ordered_files(upstream_root, source_files):
        raw = source_contents[relative]
        transformed, counts = _transform(relative, raw)
        if write_root is not None:
            target = write_root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(transformed)
        elif verify_root is not None:
            target = verify_root / relative
            if not target.is_file() or target.read_bytes() != transformed:
                raise DerivationError(
                    f"stale derived runtime does not match the current transform: {relative}"
                )
        for name, count in counts.items():
            totals[name] += count
        if transformed != raw:
            changed[relative] = {
                "source_sha256": hashlib.sha256(raw).hexdigest(),
                "derived_sha256": hashlib.sha256(transformed).hexdigest(),
                "transforms": {name: count for name, count in counts.items() if count},
            }
    if totals != expected:
        raise DerivationError(f"syntax transform count changed: {totals} != {expected}")
    ordered_changed = dict(sorted(changed.items(), key=lambda entry: entry[0].encode("utf-8")))
    return totals, ordered_changed


def _verify(upstream_root: Path, output: Path, commit: str) -> dict[str, Any]:
    manifest_path = output / MANIFEST
    try:
        loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DerivationError(f"derived runtime manifest unavailable: {manifest_path}") from exc
    if not isinstance(loaded, dict):
        raise DerivationError("derived runtime manifest must be an object")
    manifest: dict[str, Any] = loaded
    if (
        manifest.get("format") != FORMAT
        or manifest.get("transform_id") != TRANSFORM_ID
        or manifest.get("pob_commit") != commit
    ):
        raise DerivationError("derived runtime declaration does not match the requested pin")
    source_files = _source_files(upstream_root, commit)
    source_contents = _source_contents(upstream_root, source_files, commit)
    source = _inventory(upstream_root, source_files, contents=source_contents)
    derived = _inventory(output, _derived_files(output))
    if manifest.get("source") != source or manifest.get("derived") != derived:
        raise DerivationError("derived runtime content hash mismatch; refusing to overwrite")
    totals, changed = _replay_transform(
        upstream_root,
        source_files,
        source_contents,
        commit,
        verify_root=output,
    )
    expected_manifest: dict[str, Any] = {
        "format": FORMAT,
        "transform_id": TRANSFORM_ID,
        "pob_commit": commit,
        "source": source,
        "derived": derived,
        "transform_counts": totals,
        "changed_files": changed,
        "provenance": PROVENANCE,
    }
    expected_manifest["identity"] = _manifest_identity(expected_manifest)
    if manifest != expected_manifest:
        raise DerivationError("derived runtime manifest or identity is stale")
    return manifest


def derive_runtime(upstream_root: Path, output: Path, commit: str) -> dict[str, Any]:
    """Generate once, then verify forever; never overwrite an existing runtime."""
    upstream_root, output = upstream_root.resolve(), output.resolve()
    if output.exists():
        return _verify(upstream_root, output, commit)
    source_files = _source_files(upstream_root, commit)
    source_contents = _source_contents(upstream_root, source_files, commit)
    source = _inventory(upstream_root, source_files, contents=source_contents)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=f".{output.name}-", dir=output.parent)).resolve()
    if not temporary.is_relative_to(output.parent.resolve()):
        raise DerivationError("temporary runtime path escaped its parent")
    try:
        totals, changed = _replay_transform(
            upstream_root,
            source_files,
            source_contents,
            commit,
            write_root=temporary,
        )
        derived = _inventory(temporary, _derived_files(temporary))
        manifest: dict[str, Any] = {
            "format": FORMAT,
            "transform_id": TRANSFORM_ID,
            "pob_commit": commit,
            "source": source,
            "derived": derived,
            "transform_counts": totals,
            "changed_files": changed,
            "provenance": PROVENANCE,
        }
        manifest["identity"] = _manifest_identity(manifest)
        path = temporary / MANIFEST
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        os.replace(temporary, output)
    except BaseException:
        if temporary.exists():
            shutil.rmtree(temporary)
        raise
    return _verify(upstream_root, output, commit)


def derived_runtime_path(root: Path, commit: str) -> Path:
    return var_dir(root) / "pob-derived" / f"{commit[:7]}-{TRANSFORM_ID}"


def ensure_derived_runtime(
    root: Path, upstream_root: Path, commit: str
) -> tuple[Path, dict[str, Any]]:
    output = derived_runtime_path(root, commit)
    return output, derive_runtime(upstream_root, output, commit)


def main() -> int:
    force_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    args = parser.parse_args()
    manifest = derive_runtime(args.source, args.output, args.commit)
    print(json.dumps(manifest, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
