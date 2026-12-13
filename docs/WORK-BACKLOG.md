# Work Backlog

**Status**: Version-unassigned work registry
**Policy**: [Workflow Governance](WORKFLOW-GOVERNANCE.md)
**Current control**: [CURRENT-PLAN.md](CURRENT-PLAN.md)

This file records work that is intentionally not assigned to a release version yet. Version numbers are assigned later, when completed work is composed into a release via the `workflow-release` skill.

## Backlog Rules

- Do not implement a backlog item from this file alone.
- Backlog items are not version commitments.
- To start work, select one backlog item, create or update a concrete plan/test-spec pair (or the project's equivalent planning artifact), and promote that selected item into `CURRENT-PLAN.md`.
- After one or more items are completed, decide the release/version label during release composition (see `WORKFLOW-GOVERNANCE.md` §7 — Version Closure, and §3 — Composed Milestones Convention).
- Honor any product-boundary rules from the canonical charter or product-governance document; the backlog does not override charter constraints.

## Queue

| Item | Status | Activation gate | Current disposition |
| --- | --- | --- | --- |
| BI-ui-bridge | active | owner approved phase 1 | MCP stdio PoB-document contract implementation |
| BI-search-revision | waiting | resume only by explicit user direction | temporarily closed after PR158 merged; user review work remains |

### Status Vocabulary

| Status | Meaning |
| --- | --- |
| `unstarted` | Identified as a candidate lane; no implementation yet. |
| `active` | Promoted to `CURRENT-PLAN.md`; remains as a backlog history pointer until closed. |
| `waiting / blocked` | Cannot start until a stated gate clears (external dependency, prior lane closure, etc.). |
| `superseded` | Replaced by a different lane; keep the entry only if useful as historical context, otherwise remove. |

## Backlog Items

Each candidate lane gets its own subsection below the Queue table. Use the shape illustrated by the example. Remove the example before adding real items.

## Current Notes

- Keep this file focused on candidate lanes; once a lane is active, its detailed phases live in `CURRENT-PLAN.md`, not here.

### BI-search-revision

**Purpose**: 생성·탐색 접근 개선과 실제 품질 평가.
**Status**: waiting — PR158은 main `dac0c22`에 병합됐고, 미완료 사용자 검토·성유 공동
비교는 임시 종료 상태로 보존한다. 명시 지시 없이 재개하지 않는다.
**Sub-tasks**: S1 기존 표현 검증 → S2 평가 동결 → S3 판단4회 → S4 조건부 발견4회 → S5 확인된 병목 수정 → S6 채택 판단/사용자 검토.
**Budget**: 시험당45분, 총8회/6시간 이내. 임의 재시도 금지.
**Progress**: 구현·복구·실제 비교와 PR158 병합 완료. 사용자 실물 검토, 최종 트리/성유
공동 비교, #188 전체 품질 목표는 미완료. 상세 진행과 증거는
[실행 계획](POK_SEARCH_REVISION_PLAN.md) 및 CURRENT-PLAN의 보존 절을 따른다.

### BI-ui-bridge

**Purpose**: pok-ui가 현행 PoK MCP에 연결해 정확한 PoB XML을 immutable 문서로 캡처,
CAS 편집, 선택 측정, 회수할 수 있는 additive `pok.ui-bridge.v1` 계약을 제공한다.

**Status**: active — owner가 phase 1 구현·검증·PR을 승인했다.

**Sub-task scope**:

| Sub | Subject | Why |
| --- | --- | --- |
| U1 | capability와 live identity 노출 | UI가 레거시 도구 추측 없이 지원 여부를 판정한다 |
| U2 | artifact/evidence schema와 stable error | proposal 근거와 refusal을 기계적으로 소비한다 |
| U3 | capture→inspect→CAS edit→optional compute→read 회귀 | 대표 workflow의 불변성과 정확한 XML을 잠근다 |
| U4 | 소비 문서·호환/rollout 명시 | pok-ui가 Python 내부 구현 없이 adapter를 작성한다 |
| U5 | 단위·통합·CI와 PR | 독립 병합 가능한 additive 변경을 검증한다 |

**Verification**: 관련 단위, stored-result/execution 회귀, native document integration,
Ruff/Mypy, CI가 통과하고 기존 도구·성공 필드를 제거하지 않는다.

**Risks**: `server_info`가 16KB 인라인 한계를 넘으면 기존 stored-result paging으로
회수하며, standalone worker 수렴과 구조적 item/tree/gem 편집은 이 lane에서 제외한다.

### 이전 진행 기록 보존

기존 CURRENT-PLAN의 M5/R0–R7 혼재 기록은 [원문](POK_SEARCH_PREVIOUS_PLAN.md)에 보존했다.
#188 품질 미입증은 완료 처리하지 않는다. 새 lane 활성화는 사용자의 구체 goal 지시를 따른다.
