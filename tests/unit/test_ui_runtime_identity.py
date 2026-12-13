"""pok-ui RuntimeIdentity is reproducible from the checkout's exact bytes."""

from __future__ import annotations

import json

from pok.pob import runtime_identity as subject


def _checkout(tmp_path):
    commit = "5d173cbf8c9cf394a975cbb813f19d0b6dc67ea6"
    (tmp_path / "pyproject.toml").write_text("[project]\nname='fixture'\n", encoding="utf-8")
    ingest = tmp_path / "knowledge" / "ingest"
    ingest.mkdir(parents=True)
    (ingest / "manifest.json").write_text(
        json.dumps({"pob_commit": commit, "patch": "0.test"}), encoding="utf-8"
    )
    source = tmp_path / "src" / "pok"
    source.mkdir(parents=True)
    (source / "fixture.py").write_text("VALUE = 1\n", encoding="utf-8")
    pob = tmp_path / "external" / "pob" / commit[:7] / "src"
    pob.mkdir(parents=True)
    (pob / "HeadlessWrapper.lua").write_text("return 1\n", encoding="utf-8")
    return commit, source, ingest


def test_identity_matches_pok_ui_schema_and_observes_source_and_kb(monkeypatch, tmp_path):
    commit, source, ingest = _checkout(tmp_path)

    def git(_root, *args):
        if args == ("rev-parse", "HEAD"):
            return "a" * 40
        if args == ("status", "--porcelain"):
            return ""
        raise AssertionError(args)

    monkeypatch.setattr(subject, "_git", git)
    subject.invalidate_runtime_identity()
    first = subject.runtime_identity(tmp_path, force_compute=True)
    assert first["apiVersion"] == 1
    assert first["pok"]["sourceCommit"] == "a" * 40
    assert first["pob"]["commit"] == commit
    assert first["kb"]["patch"] == "0.test"
    for digest in (
        first["pok"]["sourceDigest"],
        first["pob"]["sourceDigest"],
        first["kb"]["manifestSha256"],
        first["kb"]["contentSha256"],
    ):
        assert len(digest) == 64 and digest == digest.lower()
    assert first["capabilities"] == {
        "computeXml": True,
        "renderItem": True,
        "catalogExport": True,
    }

    (source / "fixture.py").write_text("VALUE = 2\n", encoding="utf-8")
    second = subject.runtime_identity(tmp_path, force_compute=True)
    assert second["pok"]["sourceDigest"] != first["pok"]["sourceDigest"]
    assert second["kb"]["contentSha256"] == first["kb"]["contentSha256"]

    (ingest / "extra.json").write_text('{"new":true}\n', encoding="utf-8")
    third = subject.runtime_identity(tmp_path, force_compute=True)
    assert third["kb"]["contentSha256"] != second["kb"]["contentSha256"]


def test_packaged_manifest_identity_is_authoritative(tmp_path):
    identity = {
        "apiVersion": 1,
        "pok": {"version": "bundle", "sourceCommit": "a" * 40, "sourceDigest": "b" * 64},
        "pob": {"commit": "c" * 40, "sourceDigest": "d" * 64},
        "kb": {
            "manifestSha256": "e" * 64,
            "contentSha256": "f" * 64,
            "patch": "bundle",
        },
        "capabilities": {"computeXml": True, "renderItem": True, "catalogExport": True},
    }
    resources = tmp_path / "resources"
    resources.mkdir()
    (resources / "runtime-manifest.json").write_text(
        json.dumps({"identity": identity}), encoding="utf-8"
    )
    assert subject.runtime_identity(tmp_path) == identity
