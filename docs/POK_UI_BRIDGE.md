# pok-ui MCP bridge

`pok.ui-bridge.v1`은 pok-ui가 PoK에 선택적으로 연결할 때 사용하는 PoB 문서 워크플로
계약이다. 전송은 `python -m pok.mcp`의 MCP stdio뿐이며 HTTP endpoint나 standalone
PoB worker 프로토콜을 포함하지 않는다. standalone worker의 통합·이동은 별도 작업이다.

## 발견과 호환

1. `server_info(include_kb_diagnostics=false)`를 호출한다.
2. `capabilities.ui_bridge`를 아래 v1 schema로 검증한다. 같은 bounded 객체는
   `server_info.capabilities.ui_bridge`와 `get_server_capabilities().ui_bridge`에 있다.
3. `server_info.identity`에서 live runtime identity를 확인한다.
4. `get_ui_bridge_contract`에서 전체 제한·스키마·오류·호환 규칙을 읽는다.

```json
{
  "format": "pok.ui-bridge.v1",
  "version": 1,
  "tools": ["compute_pob_xml", "render_pob_item", "get_tool_result"],
  "error_codes": ["STALE_REVISION", "CANCELLED", "TIMEOUT", "NOT_FOUND", "INCOMPATIBLE_RUNTIME", "INTERNAL"],
  "identity": {"format": "pok.runtime-identity.v1", "api_version": 1},
  "execution": {
    "format": "pok.execution-ref.v1",
    "request_meta": "_meta.pok_execution",
    "result_meta": "_meta.pok_execution",
    "maximum_timeout_s": 1800
  },
  "stored_results": {
    "format": "pok.stored-tool-result.v1",
    "reader": "get_tool_result",
    "mode": "json"
  }
}
```

`tools` 실제 값에는 아래 문서 workflow 도구까지 전부 들어간다. `identity`는 schema
선언이고 live 값은 `server_info.identity`다. descriptor의 exact commit tuple과 혼동하지
않는다.

현행 pok-ui production consumer가 요구하는 `server_info.identity`는 다음
`RuntimeIdentity` shape다. digest는 `sha256:` 접두 없는 64자리 lowercase hex다.

```json
{
  "apiVersion": 1,
  "pok": {
    "version": "0.0.1",
    "sourceCommit": "<40 hex>",
    "sourceDigest": "<64 hex>"
  },
  "pob": {
    "commit": "<40 hex>",
    "sourceDigest": "<64 hex>",
    "runtimeTransform": "simplegraphic-to-luajit-v1",
    "runtimeSourceSha256": "<64 hex>",
    "runtimeDerivedSha256": "<64 hex>",
    "runtimeDerivedIdentity": "<64 hex>"
  },
  "kb": {
    "manifestSha256": "<64 hex>",
    "contentSha256": "<64 hex>",
    "patch": "0.5.4b"
  },
  "capabilities": {
    "computeXml": true,
    "renderItem": true,
    "catalogExport": true
  }
}
```

pok-ui는 이 객체의 모든 필드를 bundle identity와 정확히 비교하고 계산 전후에 다시
확인한다. 기존 top-level `loaded_commit`, `source_commit`, `stale`, `identity_status`,
`pob_runtime_declaration`도 그대로 유지되며, loaded/source 불일치나 identity 변경은
재연결·결과 폐기의 근거다. packaged runtime에서는 검증된 runtime manifest identity가
정본이고 checkout에서는 현재 source·KB·PoB bytes로 같은 shape를 계산한다.
`sourceDigest`는 기존 consumer 호환을 위한 derived `src/` digest이고, stock LuaJIT
실행 정체성은 `runtimeTransform`과 source/derived inventory SHA-256,
`runtimeDerivedIdentity` 네 값을 모두 비교해야 한다. commit만 같은 runtime은 호환으로
간주하지 않는다.

bridge identity는 다음 네 값의 tuple이다.

- `identity.bridge_version`
- `identity.engine_loaded_commit`
- `identity.engine_source_commit`
- `identity.pob_commit`

`engine_stale=true`이거나 commit identity가 바뀌면 UI가 그 연결에 묶은 proposal evidence를
무효화한다. proposal 검토에 measurement는 선택이며, measurement 비교 가능성은 양쪽의
40자리 `pob_commit`이 정확히 같을 때만 성립한다. PoB pin이 다르더라도 측정을 현재 값으로
표시하지 않는 조건으로 문서 제안 자체는 검토할 수 있다.

계약에 새 optional field를 더하는 것은 호환된다. 소비자는 모르는 field를 무시한다.
bridge format이 다르거나 필수 도구가 없으면 선택적 PoK 연동만 비활성화하고 UI의 수동
workspace를 손상시키지 않는다.

필수 도구는 `compute_pob_xml`, `render_pob_item`, `capture_design_material`,
`inspect_pob_document`, `edit_pob_document`, `compute_pob_document`, `read_pob_document`,
`get_tool_result`, `get_execution_status`, `cancel_execution`, `read_execution_result`,
`recover_execution`이다. 하위 문서 도구는 고급 client와 evidence workflow용이고,
앞의 두 convenience tool은 현행 pok-ui TypeScript call site의 호환 표면이다.

## pok-ui convenience tools

`compute_pob_xml`은 UI가 넘긴 XML을 BuildSpec으로 재구성하지 않는다. 정확한 bytes를 먼저
immutable document artifact로 저장하고 그 reference를 기존 문서 측정 서비스에 전달한다.

```json
{"xml":"<PathOfBuilding2>...</PathOfBuilding2>","stats":["*"]}
```

성공 응답은 기존 문서 측정 필드에 `ok: true`, `calculation_path`, 접두 없는
`xml_sha256`, 그리고 exact artifact provenance를 더한다. `stats=["*"]`는 전체 native
statistics이고, `source_xml_ref`, `xml_revision`, `pob_commit`,
`document_measurement_ref`가 결과의 입력과 pin을 고정한다. pok-ui가 감독·취소·결과 회수에
쓰는 MCP request budget은 최대 1,800초이며 progress가 deadline을 늘리지 않는다. 그 안에서
실제 단일 native PoB 계산의 timeout은 계속 최대 180초다. 1,800초 선언은 native 계산 상한을
늘리는 뜻이 아니라 artifact 저장, 감독 종료, stored-result 회수까지 같은 execution ref로
관찰할 수 있게 하는 상한이다.

`render_pob_item` 입력은 pok-ui의 `ItemRenderRequest`와 같다.

```json
{
  "request": {
    "kind": "base",
    "id": "Iron Ring",
    "name": "New Item",
    "variants": [],
    "mods": [],
    "rolls": {},
    "slot": "Ring 1",
    "buildXml": "<PathOfBuilding2>...</PathOfBuilding2>"
  }
}
```

`kind`는 `base|unique|rare`이고 성공은 `{"ok":true,"text":"..."}` 형태다. 잘못된 item
선택은 MCP transport failure로 바꾸지 않고 `ok: false`, `reason`, `diagnostics`로 돌려준다.
`buildXml`이 있으면 같은 pinned native daemon에 먼저 load하고 `slot`은 provenance 진단에
보존한다. 이 도구는 acquisition 또는 game legality를 인증하지 않으며 45초 absolute
budget이다.

## 문서 제안 흐름

필수 도구는 contract의 `required_tools`가 정본이다. 대표 흐름은 다음과 같다.

1. `capture_design_material(xml_text=...)`로 UI의 정확한 XML bytes를 immutable artifact로
   저장하고 `material.xml` 객체의 XML reference와 material revision을 보관한다.
2. `inspect_pob_document(xml_ref=...)`로 `xml_revision`, element path, raw value를 읽는다.
3. `edit_pob_document(xml_ref, expected_revision, changes)`로 attribute, leaf text, 또는 식별된
   direct child 한 곳을 CAS 편집한다. 성공하면 새 immutable child와 `parent_revision`이
   오며 parent는 바뀌지 않는다.
4. 필요할 때만 `compute_pob_document(child_xml_ref)`를 호출한다. 응답의 `xml_revision`,
   `source_xml_ref`, `document_measurement_ref`, `pob_commit`을 함께 evidence로 보관한다.
5. `read_pob_document(child_xml_ref)`로 정확한 child XML을 회수해 UI proposal에 넣는다.
   이 단계는 apply가 아니며 사용자 승인·apply·undo·redo는 pok-ui가 소유한다.

`server_info`를 포함해 XML이나 measurement가 inline limit 16,000 bytes를 넘으면 기존
`pok.tool-result.v1` 저장 payload를 가리키는 additive
`format="pok.stored-tool-result.v1"` notice가 온다. `get_tool_result(mode="json")`을 `next_offset=null`까지
호출하며 `result_sha256`·`result_bytes`를 검증한다. page offset은 Unicode code point
기준이고 page budget은 4,096 bytes다. pok-ui의 `callResult`가 이 절차를 자동 수행하므로
notice를 domain result로 해석하지 않는다.

## Evidence reference

전체 JSON Schema는 `get_ui_bridge_contract().structural_schemas`에 있다. 문서 artifact
reference는 다음 구조를 사용하며 새로운 저장 프로토콜이 아니다.

```json
{
  "artifact_id": "20261204-design-material",
  "name": "original.xml",
  "sha256": "sha256:<64 lowercase hex>",
  "media_type": "application/xml"
}
```

UI evidence에는 이 reference, `xml_revision`, bridge identity를 필수로 묶고 measurement를
사용했다면 `document_measurement_ref`와 그 응답의 `pob_commit`도 보관한다. 로컬 filesystem
path는 evidence identity가 아니다.

## 실행과 오류

요청에는 `_meta.pok_execution`으로 32자리 lowercase hex `request_id`와 contract가 허용한
`timeout_s`를 보낼 수 있다. 응답 `_meta.pok_execution`을 보존하고, status/cancel/result/
recover 도구는 대상 호출과 같은 직렬 queue 뒤에 두지 않는다. client wait 취소는 server
취소를 뜻하지 않으므로 `cancel_execution` 또는 MCP cancellation 뒤 status를 확인한다.
restart recovery는 검증된 checkpoint 회수이며 작업 replay가 아니다.

알려진 domain refusal은 기존 MCP `isError`를 유지하면서 `structuredContent`에 다음 envelope를
추가한다. MCP validation·transport error를 이 형식으로 대체하지 않는다.

```json
{
  "format": "pok.ui-bridge.error.v1",
  "ok": false,
  "error": {
    "format": "pok.ui-bridge.error.v1",
    "code": "STALE_REVISION",
    "message": "XML revision conflict",
    "recoverable": true,
    "details": {},
    "execution_ref": {
      "format": "pok.execution-ref.v1",
      "server_instance": "<32 hex>",
      "request_id": "<32 hex>"
    }
  }
}
```

supervised domain refusal의 `error.execution_ref`와 MCP `_meta.pok_execution`은 같은 값을
가리킨다. 따라서 pok-ui는 `isError`를 유지한 채 오류를 분기하고 status/cancel/result
도구로 같은 실행을 조회할 수 있다.

안정 code는 `STALE_REVISION`, `CANCELLED`, `TIMEOUT`, `NOT_FOUND`,
`INCOMPATIBLE_RUNTIME`, `INTERNAL`이다. code 의미를 분기 기준으로 사용하고 message는 진단
표시용으로 취급한다.
