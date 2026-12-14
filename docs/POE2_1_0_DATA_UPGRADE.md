# PoE2 1.0 정식 릴리스 데이터·PoB 갱신

**작업일**: 2026-12-13~15
**게임 패치**: `1.0.0`
**PoB**: `v0.25.0` / `9a094f80853e72e5ca4a71530363dd5ea478dcb0`

## 패치 식별과 출처

마케팅 명칭만으로 내부 패치 문자열을 정하지 않았다. GGG의 공식 패치 노트 제목은
**Content Update 1.0.0 — Path of Exile 2: Full Release**이고, 공식 출시 안내는
2026-12-11 정식 출시와 `1.0.0 Hotfix` 표기를 함께 사용한다. 따라서 정본과 원시
스냅샷의 패치 키는 `1.0`이나 `Full Release`가 아니라 정확히 `1.0.0`이다.

- 공식 패치 노트: <https://pathofexile2.com/community/post/683/comment/1831>
- 공식 출시 FAQ: <https://pathofexile2.com/en/community/post/93>
- 공식 출시 당일 기록: <https://pathofexile2.com/en/community/post/1758>
- poe2db 버전 페이지: <https://poe2db.tw/us/Version_1.0.0>
- poe2db 1.0 패시브 트리: `https://poe2db.tw/data/passive-skill-tree/1.0/data_{lang}.json`
  (`lang=us,kr`)

poe2db는 영문·한글 표시 데이터와 목록/상세 페이지의 수집원이며, PoB는 게임 파일
유래 젬·스킬·베이스·모드·트리의 교차 대사 축이다. 원시는 별도
`skerfolg/poe2-ai-wiki-data` 저장소의 `1.0.0/` 아래에 보존하고, 이 저장소의
`knowledge/ingest/manifest.json`이 그 정확한 commit을 가리킨다. 각 PoB dump 파일의
SHA-256은 원시 저장소 `1.0.0/pob/manifest.json`에 기록한다.

## PoB 호환성 결정

Path of Building Community의 `v0.25.0`은 2026-12-11 12:29:48Z 공개됐고 release
notes가 “1.0 Updates”, “Add 1.0 passive tree”, 1.0 mod/condition 지원을 명시한다.
태그가 가리키는 immutable commit은 아래와 같다.

- release: <https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2/releases/tag/v0.25.0>
- commit: <https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2/commit/9a094f80853e72e5ca4a71530363dd5ea478dcb0>
- commit 시각: 2026-12-11T09:46:50Z
- 이전 pin: `5d173cbf8c9cf394a975cbb813f19d0b6dc67ea6`
- 새 pin: `9a094f80853e72e5ca4a71530363dd5ea478dcb0`

새 snapshot은 `external/pob/9a094f8`에 별도 clone으로 검증했으며 이전 snapshot을
덮어쓰지 않았다. PoB 0.25.0은 `GameVersions.lua`에 `1_0`을 최신 트리로 선언하고
`TreeData/1_0/tree.lua`를 제공한다.

### stock LuaJIT 파생 런타임

0.25.0 원문은 번들된 SimpleGraphic Lua dialect를 사용해 stock LuaJIT이 그대로는
첫 `+=`에서 구문 오류로 종료한다. augmented assignment는 2026-08-28 upstream
commit `249406…`부터 존재해 1.0 직전 commit으로 되돌려 해결할 수 없고, 첫 1.0 트리
commit `be5bc…`도 이미 그 dialect 위에 있다. 따라서 upstream clone은 그대로 두고
`src/`와 `runtime/lua/`의 추적 파일만 아래 고정 변환으로 `var/pob-derived/`에 만든다.

| 항목 | 값 |
|---|---|
| 변환 계약 | `simplegraphic-to-luajit-v1` |
| augmented assignment | 24 (`+=`, `-=`, `*=`, `/=`, `%=`, `..=`) |
| optional chaining | 11 (`?.`) |
| bare `continue` | 4 (검토된 line anchor와 scoped `goto`) |
| expression lambda | 1 (`|_, key| -> …` → `function` 표현) |
| 변경 파일 | 14 |
| source inventory | 1,138 files / 52,894,296 bytes / `7e7d7535d425f3e79a6602652adee193ce59bf2b858f05e4b711825c1cd62f48` |
| derived inventory | 1,138 files / 52,895,063 bytes / `c1761ae631c06bb5c3375f7fe03bc3164f11b789f4d6fcd95148c496e739228b` |
| derived identity | `0124901f88530ee4d973cff9deb1f8b196fda3bfc8bdbd13be2a06a7dfdbd2f8` |

문자열·주석은 offset을 유지해 마스킹한 뒤에만 구문을 바꾸며, commit별 기대 변환
개수가 하나라도 달라지면 실패한다. 파일 inventory는 호스트 `Path` 정렬이 아니라
canonical relative POSIX UTF-8 path bytes 순으로 해시한다. 서로 다른 빈 출력 디렉터리와
역순/Unicode 파일 순서에서 동일 identity를 확인했고, 기존 출력도 현재 변환을 원문부터
재실행해 byte-for-byte 대조하므로 내부적으로 일관된 오래된 manifest를 재사용할 수 없다.
원문 bytes는 checkout 파일을 읽지 않고 exact commit의 `git cat-file` blob protocol로
가져온다. 따라서 cached Windows checkout의 CRLF 변환은 source/derived inventory에
들어오지 않으며 LF/CRLF worktree가 동일 manifest를 만든다. 이 경로는 newline을 일괄
정규화하지 않고 non-Lua binary fixture도 Git blob 그대로 복사한다.
CI는 derived cache를 쓰지 않고 macOS/Windows에서 빈 출력으로 새로 생성하며, smoke log와
`POK_OK` 검사는 hashed runtime 밖에 둔 뒤 manifest를 다시 검증한다.

## 수집기 호환 변경

1.0 스냅샷은 이전 0.5와 세 가지 형식 차이가 있다.

- 베이스·스킬 Lua 파일 일부가 테이블을 직접 반환하지 않고 기존 테이블을 받는
  factory function을 반환한다. dump와 native export가 두 형식을 모두 읽는다.
- PoB 트리는 `tree.json` 대신 `TreeData/1_0/tree.lua`만 배포한다. 고정 snapshot의
  `GameVersions.lua`에서 최신 버전을 얻어 네이티브 Lua로 결정적 JSON을 만든다.
- poe2db 트리 연결은 `connections[].id`에서 `connections[].to`로 바뀌었고 전체 그래프는
  PoB 생성 연결을 기준으로 병합한다. 숨겨진 기본 능력치 줄이 사라진 선택 노드는 PoB의
  구조화된 option을 사용한다.
- 베이스 테이블 key가 표시명에서 metadata path로 바뀌었다. 같은 표시명 28개가 59개의
  추가 정의를 가지며 일부는 implicit뿐 아니라 무기/방어 수치·요구치·태그도 다르다.
  기존 이름 ID는 마지막 변형에 유지하고 나머지는 metadata 기반 variant ID로 함께
  수록해 1,832개 정의를 모두 보존한다.

또한 `currency fetch|merge`를 추가해 통화 원시를 직접 다운로드하는 우회 없이 같은
멱등·정중함 정책으로 수집한다. 이전 패치의 획득 불가/통합 제외 원장은 새 패치에서
획득 카드가 다시 나타나면 자동 제외하지 않고 `revived_rulings`로 신고한다.

0.5의 희귀 주얼 5접사 전역 override도 제거했다. 1.0 공식 노트는 Liquid가 주는
`+1 Prefix/Suffix Modifier Allowed`가 명시적인 fractured modifier라고 밝히며, PoB
0.25.0도 기본 2/2에서 실제 공급 줄이 있는 쪽만 확장한다. 검사기와 native roundtrip은
이제 canonical 공급 모드가 매칭된 3/2 또는 2/3만 허용하고 임의 5접사는 거부한다.

## 데이터 규모와 결과

| 항목 | 0.5.4b 기준 | 1.0.0 결과 | 변화 |
|---|---:|---:|---:|
| 정본 전체 레코드 | 19,758 | 21,222 | +1,464 |
| PoB 젬 | 966 | 970 | +4 |
| PoB 스킬 엔트리 | 1,436 | 1,441 | +5 |
| PoB 베이스 정의 | 1,768 | 1,832 (고유 표시명 1,773) | +64 |
| 처리 모드 | 8,941 | 8,964 | +23 |
| 정본 Passive 레코드 | 4,561 | 5,498 | +937 |
| 능력치 선택 노드 | 293 | 305 | +12 |

정본 타입별 변화는 Item 2,520→2,669(+149), Mechanic 353→358(+5), Modifier
8,575→8,654(+79), Passive 4,561→5,498(+937), Skill 401→545(+144), Support
534→684(+150)다. Build 33, Defence 3, NodeValue 2,665, Resource 3,
UsageProfile 110은 변하지 않았다.

원시 수집은 plan 2,572/2,572, 실패 0이다. gem 처리 1,286건 중 parse failure 0,
수록 1,161건(implemented 723, acquisition 미확인 66, PoB 미지원 259, basic attack 12,
lineage 101)이며 이름 alias 18건을 명시적으로 대조했다. currency 276, unique 554,
essence item 95/mod 184, oil 957/962, gem stat 1,229 중 1,148(93.4%), cost 819
(no-cost 346), color 532를 갱신했다. 원시 저장소 commit은
`3d66d7bafbef06c82d671050dbaefa73f5d277cc`이고 root manifest가 이를 exact pin한다.

삭제 후보는 자동 삭제하지 않았다. 과거 gem 68건과 tree 509건을 포함한 이전 정본
레코드는 획득/삭제 판정의 별도 authoritative 근거가 없는 경우 보존했으며, report의
source-only/deletion candidate로 계속 드러난다.

## 검증

- PoB dump factory/변형/스킬 회귀와 1.0 tree schema·markup·구조화 능력치 선택 회귀: 통과
- native catalog: 최신 `1_0`, class 10, entries 14,041, error 진단 0
- derived native macOS smoke: `POK_OK`, Life 1,187, CombinedDPS 97.3214
- LuaJIT compile: 적용 가능한 1,082/1,082 통과. 유일한 제외는 Lua 5.3 전용 대체
  backend `runtime/lua/sha1/lua53_ops.lua`이며 LuaJIT 경로에서 선택되지 않는다.
- tree parse audit: 5,422 inspected, gap 764(기록 flag 763, socket 제외 1), KB 누락 0.
  이전 500 flag 대비 +263이며 새 1.0 트리 증가분과 문구 변화다.
- item parse audit: 9,212 records / 13,513 lines, primary failure 2,016, 기록 flag
  2,011, parse exception 2, other-kind 3, 다른 베이스 rescue 0. 이전 1,861 flag 대비
  +150이다. 두 예외는 Atziri's Splendour variant의 upstream `variantList nil`이다.
- unit: 2,899 collected, 2,891 passed, 8 skipped, failure/error 0, 332.312초.
- full integration/native: 169/169 passed, skip/failure/error 0, 1,328.467초.
- Ruff check/format, Mypy 185 files, strict generation Mypy 10 files, import-linter
  185 files/579 dependencies, pre-commit: 통과. workflow guard error 0(기존 worktree/branch
  hygiene warning 3)이다.
- 첫 CI candidate에서 MSYS2 action이 deprecated `MINGW64`를 acknowledgement 없이
  거부했고, acknowledgement 뒤에는 repository가 제거한
  `mingw-w64-x86_64-luajit` package에서 중단됐다. 임시
  `UCRT64`/`mingw-w64-ucrt-x86_64-luajit` lane은 짧은 smoke와 `POK_OK`를 통과했지만
  full native suite가 `0xC0000005` access violation으로 종료됐다. 현재 package를
  제공하는 supported `CLANG64`/`mingw-w64-clang-x86_64-luajit`을 사용하며 workflow
  단위 회귀로 고정한다.
- 그 candidate의 pre-smoke artifact는 cached Windows worktree CRLF가 source inventory에
  들어가 macOS와 다른 hash를 만들 수 있음을 드러냈다. exact pinned Git blob bytes를
  inventory와 transform 양쪽 입력으로 사용하고, LF/CRLF cached checkout·binary 보존
  회귀로 차단했다.
- 교정 run에서 Windows UCRT64 smoke와 `POK_OK`는 통과했고, post-smoke verifier의
  Bash식 환경변수를 PowerShell이 비워 전달하는 workflow 결함을 확인했다. verifier를
  Bash로 고정하고 PR artifact/log 이름은 synthetic merge SHA 대신 head candidate SHA를
  사용한다.
- 같은 run에서 catalog dump가 cmd.exe 아래 POSIX `ls`를 호출해 base/skill 목록을 비운
  결함을 확인했다. `pob_dump.lua`는 Windows `dir /b`, POSIX `ls`의 결과를 Lua에서
  결정적으로 정렬하고 `/`와 `\\` 양쪽 basename을 처리한다.
- 1.0 data에서 확인된 fixture drift는 최신 Four Ring metadata id, Ball Lightning의
  Ignited Ground mode, socket 후보 증가, 현재 Gemling/Gambler·anchor node로 재각인했다.
  보존된 0.5 deletion candidate가 재사용 node id로 current graph를 오염시키지 않도록
  active patch filter와 단위/native radius 회귀를 추가했다.
- PR CI 결과는 candidate SHA와 run이 확정되면 이 검증에 이어 기록한다.

## pok-ui 후속

이 작업트리에서는 sibling `pok-ui`를 수정하지 않는다. 현행 standalone 준비기는
PoB 0.23.1/`5d173cb…`와 자체 runtimeId/catalog schema v1을 사용하므로 commit만 바꿔서는
동일 runtime이 아니다. [BACKLOG #230](BACKLOG.md#230-pok-ui-독립-런타임을-poe2-10-pob-스냅샷으로-재생성)에
따라 exact commit뿐 아니라 위 transform id, source/derived SHA-256, derived identity를
manifest와 bridge identity에 포함하고 byte-for-byte 일치를 fail-closed로 확인해야 한다.
worker pack은 이미 같은 derivation manifest와 identity를 싣고, MCP
`server_info.identity.pob`도 transform/source/derived/identity 네 값을 명시한다.

실제 pok-ui macOS/Windows bundle 재생성과 브리지 통합 검증은 coordinator가 독립적으로
소유한다. 그 결과가 기록되기 전에는 runtime을 이 엔진과 호환으로 표시하거나 자체
변환 결과를 동일 identity로 간주해서는 안 된다.
