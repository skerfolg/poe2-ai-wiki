"""The pok-ui bridge is additive, bounded, and machine-readable."""

from __future__ import annotations

import asyncio
from threading import Event
from time import sleep
from uuid import uuid4

from fastmcp import Client, FastMCP
from fastmcp.tools.function_tool import FunctionTool
from jsonschema import Draft202012Validator

from pok.engine import ui_bridge
from pok.engine.execution_requests import RequestManager
from pok.mcp import server


def _descriptor(pob_commit: str = "a" * 40) -> dict:
    return ui_bridge.descriptor(
        loaded_commit="abc1234",
        source_commit="abc1234",
        identity_status="verified",
        stale=False,
        pob_runtime_declaration={"status": "declared", "pob_commit": pob_commit},
        runtime_identity={
            "apiVersion": 1,
            "pok": {
                "version": "test",
                "sourceCommit": "b" * 40,
                "sourceDigest": "c" * 64,
            },
            "pob": {
                "commit": pob_commit,
                "sourceDigest": "d" * 64,
                "runtimeTransform": "simplegraphic-to-luajit-v1",
                "runtimeSourceSha256": "1" * 64,
                "runtimeDerivedSha256": "2" * 64,
                "runtimeDerivedIdentity": "3" * 64,
            },
            "kb": {
                "manifestSha256": "e" * 64,
                "contentSha256": "f" * 64,
                "patch": "test",
            },
            "capabilities": {
                "computeXml": True,
                "renderItem": True,
                "catalogExport": True,
            },
        },
        wire_result_bytes=16_000,
        stored_result_page_bytes=4096,
    )


def test_descriptor_publishes_required_surface_formats_limits_and_schemas():
    contract = _descriptor()
    assert contract["format"] == "pok.ui-bridge.v1"
    assert contract["version"] == 1
    assert contract["transport"] == {
        "protocol": "mcp",
        "framing": "stdio",
        "http_endpoint": None,
    }
    assert contract["required_tools"] == list(ui_bridge.REQUIRED_TOOLS)
    assert contract["required_tools"][:2] == ["compute_pob_xml", "render_pob_item"]
    assert contract["formats"]["execution_ref"] == "pok.execution-ref.v1"
    assert contract["formats"]["stored_result"] == "pok.tool-result.v1"
    assert contract["formats"]["stored_result_notice"] == "pok.stored-tool-result.v1"
    assert contract["limits"] == {
        "inline_wire_bytes": 16_000,
        "stored_result_page_bytes": 4096,
        "max_xml_bytes": 8 * 1024 * 1024,
        "max_stats": 1024,
        "compute_pob_xml_timeout_s": 180,
        "compute_pob_xml_native_timeout_s": 180,
        "compute_pob_xml_supervised_request_timeout_s": 1800,
        "render_pob_item_timeout_s": 45,
    }
    assert contract["pok_ui_tools"]["compute_pob_xml"]["large_result"].startswith(
        "stored_tool_result"
    )
    assert contract["pok_ui_tools"]["render_pob_item"]["domain_refusal"].startswith("ok_false")
    assert contract["document_workflow"]["measurement_optional_for_review"] is True
    assert contract["compatibility"]["measurement_comparable_when"] == "exact_pob_commit_match"
    assert contract["stable_errors"]["codes"] == list(ui_bridge.ERROR_CODES)
    assert contract["pok_ui_runtime_identity"]["apiVersion"] == 1
    schemas = contract["structural_schemas"]
    Draft202012Validator.check_schema(schemas["artifact_reference"])
    Draft202012Validator.check_schema(schemas["measurement_reference"])
    Draft202012Validator(schemas["artifact_reference"]).validate(
        {
            "artifact_id": "20261204-ui-evidence",
            "name": "original.xml",
            "sha256": "sha256:" + "1" * 64,
            "media_type": "application/xml",
        }
    )
    evidence = schemas["evidence"]
    assert evidence["required"] == ["xml_ref", "xml_revision", "bridge_identity"]
    assert "document_measurement_ref" in evidence["properties"]
    assert "measurement_pob_commit" in evidence["properties"]


def test_identity_change_and_exact_pob_pin_have_separate_compatibility_meaning():
    current = _descriptor()["identity"]
    assert ui_bridge.compare_evidence_identity(current, current) == {
        "bridge_compatible": True,
        "identity_match": True,
        "measurement_comparable": True,
        "proposal_review_allowed": True,
    }
    changed_engine = {**current, "engine_loaded_commit": "def5678"}
    engine_comparison = ui_bridge.compare_evidence_identity(current, changed_engine)
    assert engine_comparison["identity_match"] is False
    assert engine_comparison["measurement_comparable"] is True
    changed_pob = {**current, "pob_commit": "b" * 40}
    pob_comparison = ui_bridge.compare_evidence_identity(current, changed_pob)
    assert pob_comparison["proposal_review_allowed"] is True
    assert pob_comparison["measurement_comparable"] is False
    assert pob_comparison["error"]["code"] == "INCOMPATIBLE_RUNTIME"


def test_discovery_surfaces_point_to_the_same_live_contract():
    info = server.server_info(include_kb_diagnostics=False)
    capabilities = server.get_server_capabilities()
    contract = server.get_ui_bridge_contract()
    expected = {
        "format": "pok.ui-bridge.v1",
        "version": 1,
        "tools": list(ui_bridge.REQUIRED_TOOLS),
        "error_codes": list(ui_bridge.ERROR_CODES),
        "identity": {"format": "pok.runtime-identity.v1", "api_version": 1},
        "execution": {
            "format": "pok.execution-ref.v1",
            "request_meta": "_meta.pok_execution",
            "result_meta": "_meta.pok_execution",
            "maximum_timeout_s": 1800,
        },
        "stored_results": {
            "format": "pok.stored-tool-result.v1",
            "reader": "get_tool_result",
            "mode": "json",
        },
    }
    for key, value in expected.items():
        assert capabilities["ui_bridge"][key] == value
        assert info["capabilities"]["ui_bridge"][key] == value
    assert capabilities["ui_bridge"]["bridge_identity"] == contract["identity"]
    assert set(contract["required_tools"]) <= set(info["tools"])
    capabilities_wire = FunctionTool.from_function(
        server.get_server_capabilities.__wrapped__
    ).convert_result(capabilities)
    contract_wire = FunctionTool.from_function(
        server.get_ui_bridge_contract.__wrapped__
    ).convert_result(contract)
    assert server._wire_size(capabilities_wire) > server._WIRE_RESULT_BYTES - 512
    assert server._wire_size(contract_wire) <= server._WIRE_RESULT_BYTES - 512

    async def exercise():
        async with Client(server.mcp) as client:
            response = await client.call_tool("get_ui_bridge_contract", {})
            assert response.data == contract

    asyncio.run(exercise())


def test_compute_xml_uses_exact_immutable_document_services(monkeypatch):
    xml = '<PathOfBuilding2><Build level="1"/></PathOfBuilding2>'
    revision = "sha256:" + "1" * 64
    reference = {
        "artifact_id": "material",
        "name": "original.xml",
        "sha256": "sha256:" + "2" * 64,
        "media_type": "application/xml",
    }
    calls = []

    def capture_material(*, xml_text):
        calls.append(("capture", xml_text))
        return {"material": {"xml": reference, "revision": "sha256:" + "3" * 64}}

    def measure_document(xml_ref, *, stats, native_timeout_s, use_cache):
        calls.append(("measure", xml_ref, stats, native_timeout_s, use_cache))
        return {
            "stats": {"Life": 123},
            "missing_stats": [],
            "xml_revision": revision,
            "pob_commit": "a" * 40,
            "source_xml_ref": xml_ref,
        }

    monkeypatch.setattr("pok.engine.design_service.capture_material", capture_material)
    monkeypatch.setattr("pok.engine.pob_documents.measure_document", measure_document)
    result = ui_bridge.compute_xml(xml, ["Life"])
    assert result["ok"] is True
    assert result["xml_sha256"] == "1" * 64
    assert result["stats"] == {"Life": 123}
    assert calls == [
        ("capture", xml),
        ("measure", reference, ["Life"], 180, True),
    ]


def test_render_item_matches_ui_request_and_always_closes_native_context(monkeypatch):
    class Calculator:
        def __init__(self):
            self.loaded = []
            self.closed = False

        def compute(self, xml):
            self.loaded.append(xml)

        def build_item(self, spec):
            return spec

        def close(self):
            self.closed = True

    calculator = Calculator()
    catalog = {
        "entries": [{"type": "base", "id": "Iron Ring", "name": "Iron Ring", "raw": {}}],
    }
    identity = {"pob_commit": "a" * 40, "sha256": "b" * 64}
    monkeypatch.setattr(ui_bridge, "_native_item_context", lambda: (calculator, catalog, identity))
    build_xml = "<PathOfBuilding2/>"
    result = ui_bridge.render_item(
        {"kind": "base", "id": "Iron Ring", "slot": "Ring 1", "buildXml": build_xml}
    )
    assert result["ok"] is True
    assert result["text"].startswith("Rarity: NORMAL")
    assert result["diagnostics"][0]["build_context_loaded"] is True
    assert result["diagnostics"][0]["slot_context"] == "Ring 1"
    assert calculator.loaded == [build_xml]
    assert calculator.closed is True


def test_server_info_exposes_exact_pok_ui_identity_shape(monkeypatch):
    identity = _descriptor()["pok_ui_runtime_identity"]
    monkeypatch.setattr(server, "_runtime_identity", lambda: identity)
    info = server.server_info(include_kb_diagnostics=False)
    assert info["identity"] == identity
    assert info["identity"]["capabilities"] == {
        "computeXml": True,
        "renderItem": True,
        "catalogExport": True,
    }
    assert set(("loaded_commit", "source_commit", "stale", "identity_status")) <= set(info)


def test_bridge_error_payload_is_stable_and_additive():
    error = ui_bridge.BridgeDomainError(
        "STALE_REVISION",
        "XML revision conflict",
        recoverable=True,
        details={"expected_revision": "sha256:old", "actual_revision": "sha256:new"},
    )
    assert isinstance(error, ValueError)
    assert error.payload() == {
        "format": "pok.ui-bridge.error.v1",
        "ok": False,
        "error": {
            "format": "pok.ui-bridge.error.v1",
            "code": "STALE_REVISION",
            "message": "XML revision conflict",
            "recoverable": True,
            "details": {
                "expected_revision": "sha256:old",
                "actual_revision": "sha256:new",
            },
        },
    }


def test_bridge_timeout_keeps_mcp_error_and_adds_stable_code(monkeypatch):
    from pok.common.execution import checkpoint

    api = FastMCP("ui-bridge-timeout")
    manager = RequestManager(cleanup_grace_s=0.2)
    monkeypatch.setattr(server, "mcp", api)
    monkeypatch.setattr(server, "_TOOL_PARAMS", {})
    monkeypatch.setattr(server, "_REQUESTS", manager)
    entered = Event()

    def read_pob_document(xml_ref: dict) -> dict:
        entered.set()
        while True:
            checkpoint()
            sleep(0.01)

    server.tool(read_pob_document)

    async def exercise():
        identity = uuid4().hex
        async with Client(api) as client:
            reply = await client.call_tool(
                "read_pob_document",
                {"xml_ref": {}},
                meta={"pok_execution": {"request_id": identity, "timeout_s": 0.05}},
                raise_on_error=False,
            )
            assert entered.is_set()
            assert reply.is_error
            assert reply.structured_content["error"]["format"] == "pok.ui-bridge.error.v1"
            assert reply.structured_content["error"]["code"] == "TIMEOUT"
            assert reply.structured_content["error"]["recoverable"] is True
            assert reply.structured_content["error"]["execution_ref"] == {
                "format": "pok.execution-ref.v1",
                "server_instance": manager.instance,
                "request_id": identity,
            }
            assert reply.meta["pok_execution"] == {
                "format": "pok.execution-ref.v1",
                "server_instance": manager.instance,
                "request_id": identity,
            }

    asyncio.run(exercise())
