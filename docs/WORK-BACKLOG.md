# Work Backlog

**Status**: Version-unassigned work registry
**Policy**: [Workflow Governance](WORKFLOW-GOVERNANCE.md)
**Current control**: [CURRENT-PLAN.md](CURRENT-PLAN.md)

This file records work that is intentionally not assigned to a release version yet. Version numbers are assigned later, when completed work is composed into a versioned bundle via the `workflow-release` skill.

## Backlog Rules

- Do not implement a backlog item from this file alone.
- Backlog items are not version commitments.
- To start work, select one backlog item, create or update a concrete plan/test-spec pair (or the project's equivalent planning artifact), and promote that selected item into `CURRENT-PLAN.md`.
- After one or more items are completed, decide the release/version label during release composition (see `WORKFLOW-GOVERNANCE.md` §7 — Version Closure, and §3 — Composed Milestones Convention).
- Honor any product-boundary rules from the canonical charter or product-governance document; the backlog does not override charter constraints.

## Queue

| Item | Status | Activation gate | Current disposition |
| --- | --- | --- | --- |
| BI-poe2-1-0-data-pob | active | owner requested official 1.0 baseline and exact PoB pin | canonical ingest, immutable derived runtime, independent PR |
| BI-search-revision | waiting | resume only by explicit user direction | PR158 merged; user review work remains |

### Status Vocabulary

| Status | Meaning |
| --- | --- |
| `unstarted` | Identified as a candidate lane; no implementation yet. |
| `active` | Promoted to `CURRENT-PLAN.md`; remains as a backlog history pointer until closed. |
| `waiting / blocked` | Cannot start until a stated gate clears (external dependency, prior lane closure, etc.). |
| `superseded` | Replaced by a different lane; keep the entry only if useful as historical context, otherwise remove. |

## Backlog Items

Each candidate lane gets its own subsection below the Queue table.

## Current Notes

- Keep this file focused on candidate lanes; once a lane is active, its detailed phases live in `CURRENT-PLAN.md`, not here.
- `BI-ui-bridge` was merged as PR #159 at main `39441ac`; its durable consumer contract is
  [POK_UI_BRIDGE.md](POK_UI_BRIDGE.md), and it is no longer an active backlog lane.

### BI-poe2-1-0-data-pob

**Purpose**: PoE2 1.0.0 authoritative data baseline과 exact compatible PoB snapshot을
immutable provenance와 함께 갱신한다.

**Status**: active — owner가 canonical ingest, derived stock-LuaJIT runtime, 검증과
독립 PR을 요청했다. 상세 단계는 [CURRENT-PLAN](CURRENT-PLAN.md)이 통제한다.

**Out of scope**: sibling pok-ui 수정과 merge. pok-ui의 동일 derived identity 통합은
[BACKLOG #230](BACKLOG.md#230-pok-ui-독립-런타임을-poe2-10-pob-스냅샷으로-재생성)이며
coordinator가 독립 검증을 소유한다.

### BI-search-revision

**Purpose**: 생성·탐색 접근 개선과 실제 품질 평가.
**Status**: waiting — PR158은 main `dac0c22`에 병합됐고, 미완료 사용자 검토·성유 공동
비교는 임시 종료 상태로 보존한다. 명시 지시 없이 재개하지 않는다.
**Sub-tasks**: S1 기존 표현 검증 → S2 평가 동결 → S3 판단4회 → S4 조건부 발견4회 → S5 확인된 병목 수정 → S6 채택 판단/사용자 검토.
**Budget**: 시험당45분, 총8회/6시간 이내. 임의 재시도 금지.
**Progress**: 구현·복구·실제 비교와 PR158 병합 완료. 사용자 실물 검토, 최종 트리/성유
공동 비교, #188 전체 품질 목표는 미완료. 상세 진행과 증거는
[실행 계획](POK_SEARCH_REVISION_PLAN.md) 및 CURRENT-PLAN의 보존 절을 따른다.

### 이전 진행 기록 보존

기존 CURRENT-PLAN의 M5/R0–R7 혼재 기록은 [원문](POK_SEARCH_PREVIOUS_PLAN.md)에 보존했다.
#188 품질 미입증은 완료 처리하지 않는다. 새 lane 활성화는 사용자의 구체 goal 지시를 따른다.
