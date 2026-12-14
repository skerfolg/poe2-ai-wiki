# Current Plan

**Status**: active
**Policy**: [Workflow Governance](WORKFLOW-GOVERNANCE.md)
**History index**: [HISTORY-MAP.md](HISTORY-MAP.md)
**Integration branch**: `main`
**Integration branch override**: `skerfolg/poe2-1-0-data-pob-upgrade`에서 이 lane의
독립 PR을 격리 검증하며 target은 `main`이다. PR이 merge되거나 abandon될 때까지 유지한다.

## Active Lane

Lane: `BI-poe2-1-0-data-pob` — active (2026-12-13).

PoE2 정식 릴리스의 정확한 내부 패치 `1.0.0`을 authoritative game-data baseline으로
수집·병합하고, 1.0을 명시 지원하는 immutable PoB `v0.25.0` commit
`9a094f80853e72e5ca4a71530363dd5ea478dcb0`으로 계산 snapshot을 올린다. 브랜치는
`skerfolg/poe2-1-0-data-pob-upgrade`이며 bridge-contract PR #159가 병합된 최신 main을
포함한 독립 PR로 낸다.
상세 근거는 [1.0 데이터 갱신 기록](POE2_1_0_DATA_UPGRADE.md)에 둔다.

## Status Graph

```mermaid
flowchart LR
 A[공식 패치·PoB 식별 PASS] --> B[원시 수집 PASS]
 B --> C[정본 ingest PASS]
 C --> D[PoB/native 검증 PASS]
 D --> E[독립 PR active]
```

## Baseline Structure

| Phase | Status | Exit criterion |
|---|---|---|
| A. 출처·호환성 고정 | PASS | GGG `1.0.0`, poe2db version/tree, PoB release와 exact commit 기록 |
| B. 원시 snapshot | PASS | 2,572/2,572·실패0, raw commit `3d66d7b…` push·manifest pin |
| C. canonical ingest | PASS | 21,222 records, store 검증, 보고서·완전성·보존 후보 판정 |
| D. snapshot 검증 | PASS | parse gaps·macOS smoke·unit 2,899·integration 169·정적 검사 통과 |
| E. review handoff | active | branch push, 독립 PR, checks clear outcome, merge하지 않음 |

## Canonical Next Step

**E. review handoff: bridge #159가 포함된 최신 main 위 candidate를 push하고 독립 PR을
열어 macOS/Windows fresh derivation manifest와 candidate SHA를 확인한다. checks의 명확한
결과를 기록하되 merge하지 않는다.**

## Deferred Candidates

- sibling pok-ui runtime/editor bundle은 이 작업트리에서 수정하지 않는다. PoB
  `9a094f80853e72e5ca4a71530363dd5ea478dcb0`과 derived identity
  `0124901f88530ee4d973cff9deb1f8b196fda3bfc8bdbd13be2a06a7dfdbd2f8`으로 플랫폼별
  재생성/소비하고 exact byte identity bridge gate를 맞추는 작업은
  [BACKLOG #230](BACKLOG.md#230-pok-ui-독립-런타임을-poe2-10-pob-스냅샷으로-재생성)이다.

## Open Decisions

- 이 lane의 blocking 결정은 없다. coordinator가 독립 두 OS derived hash 및 실제
  pok-ui 통합 검사를 별도 소유한다.
- 현재 브랜치명은 dispatch가 고정한 `skerfolg/poe2-1-0-data-pob-upgrade`라 active lane의
  `BI-` 접두를 포함하지 않는다. 위 Integration Branch Override가 이 의도적 차이를 기록한다.

## Verification

- 기준 main은 bridge-contract PR #159를 포함한 `39441ac`이다.
- PoB dump factory/base variant/skill native 회귀 통과.
- 1.0 tree 연결 schema·markup·구조화 능력치 선택 회귀 통과.
- native catalog 확인: 최신 tree `1_0`, class 10, entries 14,041, error 0.
- `currency fetch|merge`와 patch별 제외 원장 부활 신고 단위 회귀 통과.
- 정본 19,758→21,222(+1,464). tree gap flag 500→763, item gap flag
  1,861→2,011; 두 집합 모두 PoB `9a094f8` snapshot으로 재각인했다.
- derived runtime identity `0124901f…`, macOS `POK_OK`(Life 1,187,
  CombinedDPS 97.3214), unit 2,899(2,891 pass, 8 skip), integration/native
  169/169 통과.
- Ruff/format, Mypy 185 files, strict Mypy 10 files, import-linter 185 files/579
  dependencies, pre-commit 통과. workflow guard error 0(기존 hygiene warning 3)이다.
- 첫 candidate run이 MSYS2의 deprecated `MINGW64` environment를 acknowledgement
  없이 거부했고, acknowledgement 뒤에는 repository가 제거한
  `mingw-w64-x86_64-luajit` package에서 중단됐다. `UCRT64`는 짧은 smoke와
  `POK_OK`를 통과했지만 full native suite에서 `0xC0000005`로 종료됐다. 따라서 현재
  package를 제공하는 supported `CLANG64`/`mingw-w64-clang-x86_64-luajit` lane으로
  Windows native 검증을 고정했다.
- 같은 run의 pre-smoke artifact에서 cached Windows CRLF worktree가 source/derived
  hash를 바꾸는 결함을 확인했다. derivation 입력을 exact commit의 raw Git blob bytes로
  바꾸고 LF/CRLF cached clone·binary byte 보존 회귀를 추가했다.
- 다음 run에서 Windows smoke는 `POK_OK`까지 통과했으나 post-smoke verifier가 default
  PowerShell에서 Bash식 `$POB_COMMIT`을 비워 전달했다. verifier shell을 Bash로 고정하고
  PR artifact/log에는 synthetic merge SHA가 아닌 head candidate SHA를 노출한다.
- 같은 Windows native run에서 `pob_dump.lua`의 POSIX `ls`가 cmd.exe 아래 빈 목록을
  반환했다. host별 `dir /b`/`ls` 열거 후 Lua byte sort와 양쪽 경로 구분자 basename
  추출로 고쳐 base/skill dump가 같은 순서와 내용을 갖게 했다.
- full suite가 1.0 주얼 기본 한도와 트리 확장 fixture의 오래된 0.5 기대값을
  발견했고 supplier-driven/남은 예산 신고 회귀로 재각인했다. 보존된 0.5 deletion
  candidate가 재사용 node id로 current graph를 오염시키던 결함도 active patch filter와
  회귀로 차단했다.

## Governance Fallback

이 저장소에는 `package.json`이 없어 workflow-governance npm CLI를 실행할 수 없다.
정책 문서의 manual fallback에 따라 본문의 상태와 Mermaid를 같은 변경에서 직접
갱신한다. lane은 PR review가 끝나기 전까지 close/release-compose하지 않는다.
