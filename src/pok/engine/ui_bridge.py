"""Versioned PoB-document integration contract for external UI adapters.

This module describes deterministic wire compatibility only.  It does not own
UI proposal state, approval, apply/undo, or a second artifact transport.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

FORMAT = "pok.ui-bridge.v1"
VERSION = 1
IDENTITY_FORMAT = "pok.ui-bridge-identity.v1"
RUNTIME_IDENTITY_FORMAT = "pok.runtime-identity.v1"
ERROR_FORMAT = "pok.ui-bridge.error.v1"
STORED_RESULT_NOTICE_FORMAT = "pok.stored-tool-result.v1"
ARTIFACT_REFERENCE_FORMAT = "pok.artifact-reference.v1"
EVIDENCE_FORMAT = "pok.ui-bridge-evidence.v1"

SUPERVISED_REQUEST_TIMEOUT_S = 1800
NATIVE_COMPUTE_TIMEOUT_S = 180
ITEM_RENDER_TIMEOUT_S = 45

REQUIRED_TOOLS = (
    "compute_pob_xml",
    "render_pob_item",
    "capture_design_material",
    "inspect_pob_document",
    "edit_pob_document",
    "compute_pob_document",
    "read_pob_document",
    "get_tool_result",
    "get_execution_status",
    "cancel_execution",
    "read_execution_result",
    "recover_execution",
)

MAX_XML_BYTES = 8 * 1024 * 1024

ERROR_CODES = (
    "STALE_REVISION",
    "CANCELLED",
    "TIMEOUT",
    "NOT_FOUND",
    "INCOMPATIBLE_RUNTIME",
    "INTERNAL",
)


class BridgeDomainError(ValueError):
    """Known UI-bridge refusal that remains a normal MCP error result."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        recoverable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        if code not in ERROR_CODES:
            raise ValueError(f"Unsupported UI bridge error code: {code}")
        self.code = code
        self.recoverable = recoverable
        self.details = dict(details or {})
        super().__init__(message)

    @property
    def retryable(self) -> bool:
        """Compatibility alias for Python callers predating the UI wire contract."""
        return self.recoverable

    def payload(self, execution_ref: dict[str, str] | None = None) -> dict[str, Any]:
        error = {
            "format": ERROR_FORMAT,
            "code": self.code,
            "message": str(self),
            "recoverable": self.recoverable,
            **({"details": self.details} if self.details else {}),
            **({"execution_ref": dict(execution_ref)} if execution_ref is not None else {}),
        }
        return {"format": ERROR_FORMAT, "ok": False, "error": error}


def compute_xml(
    xml: str,
    stats: list[str] | None = None,
    *,
    native_timeout_s: float = NATIVE_COMPUTE_TIMEOUT_S,
    use_cache: bool = True,
) -> dict[str, Any]:
    """Adapt pok-ui's direct-XML call to the immutable document service."""
    from pok.engine.design_service import capture_material
    from pok.engine.pob_documents import measure_document
    from pok.pob.document import inspect_xml

    if not isinstance(xml, str) or not 0 < len(xml.encode("utf-8")) <= MAX_XML_BYTES:
        raise ValueError("XML is missing or exceeds the 8 MiB bridge bound")
    nodes = inspect_xml(xml)
    if not nodes or nodes[0].tag not in {"PathOfBuilding", "PathOfBuilding2"}:
        raise ValueError("Expected PoB XML")
    selected = ["*"] if stats is None else stats
    if (
        not isinstance(selected, list)
        or len(selected) > 1024
        or any(not isinstance(name, str) or len(name) > 256 for name in selected)
    ):
        raise ValueError("stats must be at most 1024 bounded names")
    captured = capture_material(xml_text=xml)
    xml_ref = captured["material"]["xml"]
    measured = measure_document(
        xml_ref,
        stats=selected,
        native_timeout_s=native_timeout_s,
        use_cache=use_cache,
    )
    revision = str(measured["xml_revision"])
    return {
        "ok": True,
        **measured,
        "calculation_path": "direct_xml_via_immutable_document",
        "xml_sha256": revision.removeprefix("sha256:"),
        "diagnostics": {
            "xml_preserved": True,
            "document_material_revision": captured["material"]["revision"],
            "source_xml_ref": xml_ref,
            "game_feasibility": "not_checked",
        },
    }


def _native_item_context() -> tuple[Any, dict[str, Any], Any]:
    """Open one observed native daemon and its matching catalog."""
    from pok.common.paths import project_root, var_dir
    from pok.pob.daemon import PobDaemon
    from pok.pob.ui_export import catalog_data
    from pok.pob.versions import find_luajit, resolve_snapshot
    from pok.pob.worker import WorkerConfig, _portable_identity

    calculator = None
    try:
        snapshot = resolve_snapshot()
        config = WorkerConfig(
            adapter_root=project_root(),
            pob_root=snapshot.root,
            pob_commit=snapshot.commit,
            luajit=Path(find_luajit()).resolve(),
            cache_home=var_dir().resolve(),
        )
        config.validate()
        calculator = PobDaemon(snapshot, adapter_root=config.adapter_root, kb_diagnostics=False)
        calculator.start()
        observation = calculator.inspect_execution(observe_current=True)
        if observation.get("current_matches_startup") is not True:
            raise ValueError("Native PoB inputs changed while opening item rendering")
        identity = _portable_identity(observation["current_disk"], config)
        catalog = catalog_data(snapshot, identity)
        errors = [row for row in catalog["diagnostics"] if row.get("severity") == "error"]
        if errors:
            raise ValueError(f"Unresolved native catalog diagnostics: {len(errors)}")
        return calculator, catalog, identity
    except Exception as exc:
        if calculator is not None:
            calculator.close()
        if isinstance(exc, FileNotFoundError):
            raise BridgeDomainError("INCOMPATIBLE_RUNTIME", str(exc)) from exc
        raise


def render_item(request: dict[str, Any]) -> dict[str, Any]:
    """Render the current pok-ui ItemRenderRequest through native PoB services."""
    from pok.pob.ui_render import render_item as native_render

    if not isinstance(request, dict):
        raise ValueError("request must be an object")
    allowed = {"kind", "id", "name", "variants", "mods", "rolls", "slot", "buildXml"}
    if set(request) - allowed:
        return {
            "ok": False,
            "reason": "Unsupported item render parameter",
            "diagnostics": [{"code": "INVALID_ITEM_REQUEST"}],
        }
    for key in ("slot", "buildXml"):
        if key in request and not isinstance(request[key], str):
            return {
                "ok": False,
                "reason": f"{key} must be a string",
                "diagnostics": [{"code": "INVALID_ITEM_REQUEST", "field": key}],
            }
    build_xml = request.get("buildXml")
    if isinstance(build_xml, str) and len(build_xml.encode("utf-8")) > MAX_XML_BYTES:
        return {
            "ok": False,
            "reason": "buildXml exceeds the 8 MiB bridge bound",
            "diagnostics": [{"code": "INVALID_ITEM_REQUEST", "field": "buildXml"}],
        }
    calculator = None
    try:
        calculator, catalog, identity = _native_item_context()
        if build_xml:
            calculator.compute(build_xml)
        native_request = {
            key: value for key, value in request.items() if key not in {"slot", "buildXml"}
        }
        result = native_render(native_request, catalog, calculator)
        return {
            **result,
            "diagnostics": [
                {
                    "code": "NATIVE_POB_RENDER",
                    "pob_commit": identity["pob_commit"],
                    "runtime_sha256": identity["sha256"],
                    "build_context_loaded": bool(build_xml),
                    "slot_context": request.get("slot"),
                }
            ],
        }
    except BridgeDomainError:
        raise
    except ValueError as exc:
        return {
            "ok": False,
            "reason": str(exc),
            "diagnostics": [{"code": "INVALID_ITEM_REQUEST"}],
        }
    finally:
        if calculator is not None:
            calculator.close()


def _artifact_reference_schema() -> dict[str, Any]:
    return {
        "$id": ARTIFACT_REFERENCE_FORMAT,
        "type": "object",
        "required": ["artifact_id", "name", "sha256"],
        "properties": {
            "artifact_id": {"type": "string", "minLength": 1, "maxLength": 200},
            "name": {"type": "string", "minLength": 1},
            "sha256": {"type": "string", "pattern": "^sha256:[0-9a-f]{64}$"},
            "media_type": {"type": "string"},
        },
        "additionalProperties": False,
    }


def _measurement_reference_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "required": ["format", "artifact_id", "sha256", "manifest_sha256"],
        "properties": {
            "format": {"const": "pok.document-measurement-ref.v1"},
            "artifact_id": {"type": "string"},
            "sha256": {"type": "string", "pattern": "^sha256:[0-9a-f]{64}$"},
            "manifest_sha256": {
                "type": "string",
                "pattern": "^sha256:[0-9a-f]{64}$",
            },
        },
        "additionalProperties": False,
    }


def descriptor(
    *,
    loaded_commit: str,
    source_commit: str,
    identity_status: str,
    stale: bool,
    pob_runtime_declaration: dict[str, Any],
    runtime_identity: dict[str, Any],
    wire_result_bytes: int,
    stored_result_page_bytes: int,
) -> dict[str, Any]:
    """Return the complete machine-readable bridge contract and live identity."""
    pob_commit = pob_runtime_declaration.get("pob_commit")
    return {
        "format": FORMAT,
        "version": VERSION,
        "transport": {"protocol": "mcp", "framing": "stdio", "http_endpoint": None},
        "required_tools": list(REQUIRED_TOOLS),
        "formats": {
            "execution_ref": "pok.execution-ref.v1",
            "stored_result": "pok.tool-result.v1",
            "stored_result_notice": STORED_RESULT_NOTICE_FORMAT,
            "artifact_reference": ARTIFACT_REFERENCE_FORMAT,
            "document_measurement_ref": "pok.document-measurement-ref.v1",
            "error": ERROR_FORMAT,
            "evidence": EVIDENCE_FORMAT,
        },
        "identity": {
            "format": IDENTITY_FORMAT,
            "bridge_version": FORMAT,
            "engine_loaded_commit": loaded_commit or None,
            "engine_source_commit": source_commit or None,
            "engine_identity_status": identity_status,
            "engine_stale": stale,
            "pob_commit": pob_commit if isinstance(pob_commit, str) else None,
            "pob_declaration_status": pob_runtime_declaration.get("status"),
            "claim": "configured_exact_identity_not_observed_native_execution",
        },
        "identity_tuple_fields": [
            "identity.bridge_version",
            "identity.engine_loaded_commit",
            "identity.engine_source_commit",
            "identity.pob_commit",
        ],
        "pok_ui_runtime_identity": runtime_identity,
        "limits": {
            "inline_wire_bytes": wire_result_bytes,
            "stored_result_page_bytes": stored_result_page_bytes,
            "max_xml_bytes": MAX_XML_BYTES,
            "max_stats": 1024,
            "compute_pob_xml_timeout_s": NATIVE_COMPUTE_TIMEOUT_S,
            "compute_pob_xml_native_timeout_s": NATIVE_COMPUTE_TIMEOUT_S,
            "compute_pob_xml_supervised_request_timeout_s": SUPERVISED_REQUEST_TIMEOUT_S,
            "render_pob_item_timeout_s": ITEM_RENDER_TIMEOUT_S,
        },
        "pok_ui_tools": {
            "compute_pob_xml": {
                "input": {"xml": "string", "stats": "string[]|null"},
                "success": "document_measurement_fields_plus_ok_and_exact_provenance",
                "large_result": "stored_tool_result_then_get_tool_result_mode_json",
            },
            "render_pob_item": {
                "input": "pok_ui_ItemRenderRequest",
                "success": "ok_true_with_native_text",
                "domain_refusal": "ok_false_with_reason_and_diagnostics",
            },
        },
        "execution": {
            "request_metadata": "_meta.pok_execution",
            "result_metadata": "_meta.pok_execution",
            "maximum_timeout_s": SUPERVISED_REQUEST_TIMEOUT_S,
            "native_compute_timeout_s": NATIVE_COMPUTE_TIMEOUT_S,
            "cancellation": "explicit_cancel_execution_or_mcp_cancel_notification",
            "client_wait_cancel": "does_not_imply_server_cancel",
            "recovery": "verified_checkpoint_retrieval_not_replay",
            "control_calls_must_not_wait_behind_target": True,
        },
        "document_workflow": {
            "steps": ["capture", "inspect", "cas_edit", "optional_measure", "read_child"],
            "edit_scope": "explicit_attributes_leaf_text_and_identified_direct_children",
            "revision_fields": {
                "document": "xml_revision",
                "expected": "expected_revision",
                "parent": "parent_revision",
                "measurement_subject": "xml_revision",
                "measurement_pin": "pob_commit",
            },
            "parent_immutable": True,
            "measurement_optional_for_review": True,
        },
        "compatibility": {
            "bridge": "exact_format_match",
            "unknown_fields": "ignore",
            "additive_fields": "compatible",
            "proposal_review_on_pob_mismatch": "allowed_without_comparable_measurement",
            "measurement_comparable_when": "exact_pob_commit_match",
            "engine_identity_change": "invalidate_bound_client_evidence",
        },
        "stable_errors": {
            "format": ERROR_FORMAT,
            "codes": list(ERROR_CODES),
            "delivery": "mcp_isError_with_structuredContent_when_available",
            "transport_errors_replaced": False,
        },
        "structural_schemas": {
            "artifact_reference": _artifact_reference_schema(),
            "measurement_reference": _measurement_reference_schema(),
            "evidence": {
                "$id": EVIDENCE_FORMAT,
                "type": "object",
                "required": ["xml_ref", "xml_revision", "bridge_identity"],
                "properties": {
                    "xml_ref": {"$ref": ARTIFACT_REFERENCE_FORMAT},
                    "xml_revision": {
                        "type": "string",
                        "pattern": "^sha256:[0-9a-f]{64}$",
                    },
                    "bridge_identity": {"type": "object"},
                    "document_measurement_ref": _measurement_reference_schema(),
                    "measurement_pob_commit": {
                        "type": "string",
                        "pattern": "^[0-9a-f]{40}$",
                    },
                },
                "additionalProperties": False,
            },
        },
    }


def capability_summary(contract: dict[str, Any]) -> dict[str, Any]:
    """Bounded discovery row consumed directly by the current pok-ui client."""
    return {
        "format": contract["format"],
        "version": VERSION,
        "tools": list(REQUIRED_TOOLS),
        "error_codes": list(ERROR_CODES),
        "identity": {"format": RUNTIME_IDENTITY_FORMAT, "api_version": 1},
        "execution": {
            "format": "pok.execution-ref.v1",
            "request_meta": "_meta.pok_execution",
            "result_meta": "_meta.pok_execution",
            "maximum_timeout_s": SUPERVISED_REQUEST_TIMEOUT_S,
        },
        "stored_results": {
            "format": STORED_RESULT_NOTICE_FORMAT,
            "reader": "get_tool_result",
            "mode": "json",
        },
        "descriptor_tool": "get_ui_bridge_contract",
        "transport": "mcp-stdio",
        "required_tools": list(REQUIRED_TOOLS),
        "bridge_identity": dict(contract["identity"]),
    }


def compare_evidence_identity(expected: dict[str, Any], observed: dict[str, Any]) -> dict[str, Any]:
    """Compare reconnect evidence without claiming cross-PoB measurement equivalence."""
    fields = (
        "bridge_version",
        "engine_loaded_commit",
        "engine_source_commit",
        "pob_commit",
    )
    identity_match = all(expected.get(field) == observed.get(field) for field in fields)
    bridge_compatible = expected.get("bridge_version") == observed.get("bridge_version") == FORMAT
    expected_pob = expected.get("pob_commit")
    observed_pob = observed.get("pob_commit")
    measurement_comparable = (
        bridge_compatible
        and isinstance(expected_pob, str)
        and expected_pob != ""
        and expected_pob == observed_pob
    )
    result: dict[str, Any] = {
        "bridge_compatible": bridge_compatible,
        "identity_match": identity_match,
        "measurement_comparable": measurement_comparable,
        "proposal_review_allowed": bridge_compatible,
    }
    if bridge_compatible and not measurement_comparable:
        result["error"] = BridgeDomainError(
            "INCOMPATIBLE_RUNTIME",
            "Exact PoB commits differ; the measurement is not comparable",
            details={"expected_pob_commit": expected_pob, "observed_pob_commit": observed_pob},
        ).payload()["error"]
    return result
