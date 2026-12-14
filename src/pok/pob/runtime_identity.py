"""Runtime identity shared by pok-ui bundles and the MCP discovery surface."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from pok import __version__
from pok.common.git_identity import read_git as _git
from pok.common.paths import knowledge_dir, project_root
from pok.pob.runtime_derivation import MANIFEST
from pok.pob.versions import pinned_commit, resolve_snapshot

_IGNORED_DIRS = {".git", ".mypy_cache", ".pytest_cache", "__pycache__", "var", "artifacts"}
_CACHE: dict[tuple[str, str], dict[str, Any]] = {}
_SOURCE_INCLUDE = (
    "src/pok/**/*.py",
    "src/pok/**/*.lua",
    "scripts/pob*.lua",
    "skills/AGENTS.md",
    "skills/trade-search/**/*",
    ".agents/skills/trade-search/SKILL.md",
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _interesting(path: Path, root: Path) -> bool:
    return not any(part in _IGNORED_DIRS for part in path.relative_to(root).parts)


def sha256_tree(root: Path, *, include: tuple[str, ...] = ("*",)) -> str:
    """Return a location-independent digest of relative names and file digests."""
    digest = hashlib.sha256()
    files: list[Path] = []
    for pattern in include:
        files.extend(
            path for path in root.glob("**/*" if pattern == "*" else pattern) if path.is_file()
        )
    for path in sorted(set(files), key=lambda candidate: candidate.relative_to(root).as_posix()):
        if not _interesting(path, root):
            continue
        relative = path.relative_to(root).as_posix()
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(sha256_file(path).encode("ascii"))
        digest.update(b"\0")
    return digest.hexdigest()


def _json_sha256(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _source_status(root: Path) -> dict[str, Any]:
    commit = _git(root, "rev-parse", "HEAD")
    status = _git(root, "status", "--porcelain")
    return {
        "commit": commit,
        "dirty": bool(status),
        "statusDigest": hashlib.sha256(status.encode()).hexdigest(),
    }


def _tree_signature(root: Path, *, include: tuple[str, ...] = ("*",)) -> str:
    digest = hashlib.sha256()
    files: list[Path] = []
    for pattern in include:
        files.extend(
            path for path in root.glob("**/*" if pattern == "*" else pattern) if path.is_file()
        )
    for path in sorted(set(files), key=lambda candidate: candidate.relative_to(root).as_posix()):
        if not _interesting(path, root):
            continue
        info = path.stat()
        relative = path.relative_to(root).as_posix()
        digest.update(f"{relative}\0{info.st_size}\0{info.st_mtime_ns}\0".encode())
    return digest.hexdigest()


def _observed_signature(root: Path) -> str:
    snapshot = resolve_snapshot(root)
    return _json_sha256(
        {
            "head": _git(root, "rev-parse", "HEAD"),
            "source": _tree_signature(root, include=_SOURCE_INCLUDE),
            "knowledge": _tree_signature(knowledge_dir(root)),
            "pob": _tree_signature(snapshot.src_dir),
        }
    )


def _packaged_identity(root: Path) -> dict[str, Any] | None:
    manifest = root / "resources" / "runtime-manifest.json"
    if not manifest.is_file():
        return None
    data = json.loads(manifest.read_text(encoding="utf-8"))
    identity = data.get("identity")
    return dict(identity) if isinstance(identity, dict) else None


def _derivation_identity(snapshot_root: Path, expected_identity: str | None) -> dict[str, str]:
    manifest_path = snapshot_root / MANIFEST
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    source = manifest.get("source")
    derived = manifest.get("derived")
    if (
        not isinstance(source, dict)
        or not isinstance(derived, dict)
        or manifest.get("identity") != expected_identity
    ):
        raise RuntimeError("verified PoB derivation identity is unavailable")
    return {
        "runtimeTransform": str(manifest["transform_id"]),
        "runtimeSourceSha256": str(source["sha256"]),
        "runtimeDerivedSha256": str(derived["sha256"]),
        "runtimeDerivedIdentity": str(manifest["identity"]),
    }


def _computed_identity(root: Path) -> dict[str, Any]:
    source = _source_status(root)
    manifest_file = knowledge_dir(root) / "ingest" / "manifest.json"
    ingest = json.loads(manifest_file.read_text(encoding="utf-8"))
    snapshot = resolve_snapshot(root)
    pob_identity = {
        "commit": pinned_commit(root),
        "sourceDigest": sha256_tree(snapshot.src_dir),
        **_derivation_identity(snapshot.root, snapshot.runtime_identity),
    }
    return {
        "apiVersion": 1,
        "pok": {
            "version": __version__,
            "sourceCommit": source["commit"],
            "sourceDirty": source["dirty"],
            "sourceStatusDigest": source["statusDigest"],
            "sourceDigest": sha256_tree(root, include=_SOURCE_INCLUDE),
        },
        "pob": pob_identity,
        "kb": {
            "manifestSha256": sha256_file(manifest_file),
            "contentSha256": sha256_tree(knowledge_dir(root)),
            "patch": str(ingest.get("patch", "")),
        },
        "capabilities": {
            "computeXml": True,
            "renderItem": True,
            "catalogExport": True,
        },
    }


def runtime_identity(root: Path | None = None, *, force_compute: bool = False) -> dict[str, Any]:
    """Return the exact identity shape consumed by pok-ui's RuntimeIdentity."""
    base = (root or project_root()).resolve()
    if not force_compute:
        packaged = _packaged_identity(base)
        if packaged is not None:
            return packaged
    signature = _observed_signature(base)
    key = (str(base), signature)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached
    identity = _computed_identity(base)
    _CACHE.clear()
    _CACHE[key] = identity
    return identity


def invalidate_runtime_identity() -> None:
    _CACHE.clear()
