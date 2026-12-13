# Windows 추가 검토 5·6 및 추가 검토 결과

기준 커밋은 `9d72302`이다. Windows 11 x64에서 요청서 5의 G1~G34와 요청서 6의 H1·H2를 확인했다.
작업 중 발견한 동일 경로의 회귀인 H3도 추가로 재현해 수정했다. 이어서 사용자 승인을 받은 요청서 8의 I1~I4도 확인했다.
배포판 버전은 0.1.5를 유지했다. 모델 호출은 로컬 모의 응답으로 검증했다.

## 재현 절차

원본 파일을 수정하지 않고 저장소 루트에서 실행했다. 먼저 `repro_checks.py`와 `repro-5`의 23개를 실행했다.
작업 도중 추가된 `repro-6` H01과 H02는 G1을 수정한 상태에서 먼저 실행했다. 수정 후 각 묶음을 다시 실행했다.
요청서 8의 I01~I03은 수정 전후, I04는 자체 재현으로 첫 수정을 마친 뒤와 최종 수정 뒤에 실행했다.
스크립트마다 별도 임시 폴더를 사용했다. G18에만 빈 폴더 인수를 추가했다.

```powershell
$env:PYTHONUTF8 = '1'
.\.venv\Scripts\python.exe ..\freehand-fix-request\repro_checks.py
.\.venv\Scripts\python.exe <파이썬 스크립트>
powershell.exe -NoProfile -ExecutionPolicy Bypass -File <PowerShell 스크립트>
node.exe <자바스크립트>
```

`repro_checks.py`에서 수정 전에도 실패는 0건이었다. 수정 후의 전체 출력은 다음과 같다.

```text
[OK  ] A1 긴 명령: 8,000~31,000자 명령이 모두 온전히 실행됨
[OK  ] A2 역슬래시: 모든 명령이 스크립트 파일로 실행한 결과와 같음
[SKIP] A3 python3 간접 호출: python3이 Store 스텁이 아님: <repo>/src/freehand/runtime/bin/python3
[OK  ] A4 환경 설명: bash에서 그대로 쓸 수 있는 정보
[INFO] A5 명령당 시작 비용: 포트 경로(bash -lc) 223ms, bash -c 55ms
[OK  ] A6 터미널 한글: '가' 61,181개 출력 중 깨짐 문자(U+FFFD) 0개
[OK  ] B1 소켓 accept: recv -> b'hello\n'
[OK  ] B2 파일 잠금: POSIX flock과 같은 동작
[OK  ] B3 저장 재시도: 2.0초 뒤 저장됨
[OK  ] B4 inherit: core: Windows 기본 변수가 유지됨

FAIL 0건: 없음
```

A3의 간접 호출은 번들에 포함된 `python3`가 먼저 잡혀서 원본 검사가 생략됐다.
`env python3`로 실제 한글 파일을 기록하는 CLI 검사는 별도로 실행했다. A5는 실행 시 부하에 따라 달라지는 측정값이다.

## 변경과 회귀 검사

소스 경로는 `src/freehand/` 기준이다. 아래에서 별도 파일 표시가 없는 테스트는 `tests/test_windows_review.py`에 있다.

### 명령 실행과 데이터 보호

- **G1, H1·H2**  `windows_tools.py`, `mcp.py`, `hooks.py`, `tui.py`, `ui.py`.
  단순 전달용 배치 파일은 실제 실행 파일로 연결한다. 일반 배치 파일은 시스템 `cmd.exe`에 실행기와 각 인수를 따로 인용해 전달한다.
  안전하게 전달하기 어려운 따옴표·퍼센트·줄바꿈은 거부한다. 실행 오류에 전체 인수를 노출하지 않는다.
  G01에서 추가 명령으로 파일이 생기지 않았고 URL과 `%OS%`가 그대로 도착했다.
  처음 수정한 상태에서 H01과 H02의 괄호와 `R&D` 경로를 거부했다. 보완 후 두 스크립트 모두 OK였다.
  H03에서 끝 역슬래시가 다음 인수와 합쳐졌다. 닫는 인용부호 앞의 역슬래시만 두 배로 만든 뒤 H01~H03 모두 OK였다.
  실제 배치 실행과 전달한 경로까지 `test_batch_launcher_literal_arguments`와 `test_batch_launcher_and_editor_paths`로 검증했다.
- **G2**  `runtime/auth.py`, `runtime/filelock.py`, `runtime/agent.py`, `session.py`, `workbench_state.py`,
  `server.py`, `web/app.js`, `cli.py`. 홈과 파일의 쓰기 권한을 확인해 공유 설정의 훅·신뢰·MCP 서버를 제외한다.
  CLI와 웹·앱에 경고하고 기존 폴더의 권한은 유지한다. 새 폴더와 주요 데이터 파일에는 비공개 ACL을 적용한다.
  G02에서 Users 그룹이 수정할 수 있던 두 파일을 포함해 세 파일이 모두 보호됐다.
  `test_shared_home_blocks_hooks_and_trust`, `test_hardening.py`의
  `test_an_interrupted_save_leaves_the_previous_session_files`.
- **G3**  `runtime/shellenv.py`. 잘린 UTF-8 문자나 잘못된 바이트가 있어도 정상 한글이 유지됐다.
  G03의 네 경우 및 기존 OEM 출력 검사를 통과했다. `test_utf8_tail_recovery`.
- **G4**  `hooks.py`. 역슬래시 경로가 든 네이티브 훅은 Windows 인수로 처리한다.
  G04의 허용 훅이 정상 종료됐다. `test_native_python_hook`.
- **G5·G11**  `session.py`, `fileops.py`, `cli.py`, `workbench.py`, `runtime/agent.py`, `runtime/filelock.py`.
  잠금 후 같은 볼륨에 이름을 바꾸고 영구 삭제한다. 사용 중이면 원본을 유지하고 오류를 안내한다.
  조회는 잠금 폴더를 만들지 않는다. 영구 삭제와 gc가 남은 잠금 파일을 정리한다. G11의 locks 목록은 비었다.
  G05는 사용 중이므로 종료 코드 1을 유지하고 기존 파일 7개를 모두 보존했다. 스크립트의 임시 세션은
  메시지 목록과 완료된 턴이 없어 목록에서 제외된다. 메시지가 있는 경우도 `test_busy_purge_and_lock_lifetime`에서 확인했다.
  `test_acp.py` 및 `test_stop_under_lock.py`의 잠금 경합 검사에서는 쓰는 쪽이 폴더를 만든다.

### 스냅샷

- **G6**  `snapshots.py`. 전용 Git 저장소에서 작업 트리의 텍스트 변환을 끈다.
  G06의 LF 파일이 LF로 복원됐다. `test_raw_snapshot_and_merge`에서 autocrlf 두 설정과 CRLF 병합 결과를 바이트로 비교했다.
- **G7**  `snapshots.py`. 미리보기와 복원 명령을 UTF-16 길이로 나누고 경로 길이 오류와 Git 미설치를 구분한다.
  G07의 340개 미리보기와 2번 체크포인트가 성공했다. 스크립트가 2번 턴의 종료를 기록하지 않고
  `undo(require_end=True)`를 호출해 마지막에 종료 코드 1과 `SnapshotError`가 남는다.
  종료 기록이 없으면 이전 턴까지 보존하고, 종료 기록이 있으면 2번부터 되돌리는지 `test_long_preview_and_next_undo`로 확인했다.
- **G8**  `snapshots.py`. 초기 채우기는 새 객체가 생기면 제한 시간을 갱신한다.
  멈춘 경우 다음 체크포인트가 저장한 객체를 재사용하며 연속 시간 초과로 집계하지 않는다.
  G08의 LF·CRLF 객체 수는 각각 1개와 1,002개다. 원본 바이트 차이 때문에 CRLF 복사 비용은 남는다.
  `test_initial_add_stall_is_recoverable`, `test_initial_add_renews_timeout_on_progress`.
- **G9·G10**  `fileops.py`, `cli.py`, `workbench.py`, `snapshots.py`.
  읽기 전용 파일 삭제를 재시도하고 실패 시 실제 정리량을 집계한다. 작업 폴더 표지를 마지막에 삭제한다.
  G09는 첫 gc 후 파일 0개, G10은 첫 되돌리기에서 복원 성공이다. G10의 두 번째 호출은 빈 결과를 언패킹해 TypeError가 난다.
  `test_gc_readonly_objects_and_missing_marker`, `test_undo_readonly_and_busy_file`.

### 통신과 사용자 인터페이스

- **G12·G13**  `acp.py`. 파이프의 마지막 쓰기 성공 시점을 기준으로 중단을 판단하고 일반 파일과 NUL을 구분한다.
  4,567,040바이트에서 잘리던 G12는 줄바꿈 포함 12,000,012바이트가 도착했다. G13은 NUL과 파일 모두 종료 코드 0이다.
  `test_acp_pipe_progress_and_stall`, `test_acp_file_and_null`.
- **G14·G15**  `runtime/winprocess.py`, `acp.py`, `acp_mcp.py`, `local_socket.py`, `mcp.py`.
  실행 중인 명령에만 Job 종료 정책을 적용한다. G14에서 강제 종료 후 명령이 끝까지 실행되지 않았다.
  강제 종료 직후 소켓 폴더 1개는 남으며 다음 실행 때 전용 표지를 확인하고 사용 중이지 않은 것만 정리한다.
  긴 경로에서는 짧은 비공개 폴더를 찾는다. G15의 TEMP 47·130바이트 모두 성공했다. 실패한 새 세션은 삭제한다.
  `test_forced_exit_kills_child`, `test_long_temp_and_stale_socket`,
  `test_failed_socket_reports_reason_and_removes_new_session`.
  `test_mcp_socket_paths.py`는 실재하는 Windows 임시 폴더로 확인한다. `test_copilot.py`는 공통 실행 함수에서 모의 처리한다.
- **G16**  `runtime/auth.py`, `server.py`, `html_preview.py`. 웹·로그인·미리보기 서버의 중복 포트 바인딩을 차단했다.
  G16의 두 번째 서버가 WinError 10048로 거절됐다. `test_no_double_bind`로 중복 바인딩과 동시 연결을 확인했다.
- **G17·G25**  `cli.py`, `daemon.py`, `mcp.py`, `server.py`, `desktop/main.js`.
  숨은 프로세스는 중립 폴더에서 시작한다. G17에서 서버 실행 중 프로젝트 이름 변경이 성공했다.
  `freehand web --stop`과 앱의 **File → Stop Local Service and Quit**이 인증된 종료 요청을 보낸다.
  작업과 내장 터미널을 먼저 닫아야 한다. `test_web_stop_allows_rename`, `tests/desktop_service.js`에서
  경로 전달과 초안 저장, 종료 요청, 앱 종료 순서를 확인했다.
- **G18**  `ui.py`, `control.py`. Git Bash 누락 시 화면에 설치 안내를 표시하고 셸 상태를 해제한다.
  G18에서 터미널이 종료되지 않고 입력창으로 돌아왔다. `test_missing_bash_keeps_shell_available`.
- **G19**  `usercommands.py`, `session.py`. BOM을 제외하고 UTF-8 설정과 사용자 파일을 읽는다.
  G19에서 명령·스킬 설명을 읽었고 sessions 종료 코드는 0이다. `test_utf8_bom_config_and_frontmatter`.
- **G20**  `server.py`. 탐색기 선택 경로를 항상 인용한다. `test_reveal_quotes_commas`로 실제 호출 직전 명령줄을 검사했다.
  실제 탐색기 창에서 파일 선택 여부는 확인하지 않았다.

### 설치와 데스크톱

- **G21~G24**  `install.ps1`, `README.md`, `README.ko.md`, `docs/windows.ko.md`, `desktop/main.js`.
  PowerShell에서 uv 경로를 UTF-8로 읽고 원래 인코딩으로 복원한다. 표준 오류와 종료 코드를 분리한다.
  G21~G23은 이전 코드와 정책을 자체 재현해 수정 후에도 같은 현상이 나온다.
  `test_installer_native_steps_and_docs`로 실제 스크립트 함수를 분리 실행해 한글 경로·진행 메시지·종료 코드 7을 검사했다.
  전체 설치 스크립트를 다시 실행하거나 영구 실행 정책과 PATH를 변경하지 않았다.
- **G26**  `desktop/main.js`, `desktop/updates.js`, `tests/desktop_updates.js`.
  G26의 두 시작에서 반복되던 대화상자가 0회였다. 자동 조회를 중단하고 수동 확인은 소스 재빌드를 안내한다.
  `local Windows builds never contact upstream or offer an incompatible installer`.
- **G27**  `desktop/package.json`, `desktop/scripts/builder-config.js`, `desktop/main.js`.
  승인된 Windows 빌드의 이름은 Freehand Local, 게시자는 Freehand Local Build, ID는 `local.freehand.windows`다.
  서명 없는 로컬 빌드이며 macOS·Linux용 제품 정보는 유지했다. `test_local_build_identity`와
  `tests/desktop_attachments.js`, `tests/desktop_notifications.js`에서 ID와 기존 프로필 유지 여부를 확인한다.
  격리 프로필에서 Electron의 `appData` 조회가 실패해 시작 오류 창이 한 차례 표시됐다.
  검증은 임시 프로필을 우선하며 일반 실행은 `APPDATA`와 기존 초안 폴더를 확인한다.
  수정 후 같은 환경에서 실행 파일이 정상 기동했다. 관련 데스크톱 13건을 별도로 다시 실행해 모두 통과했다.

### 검사 자체의 보강

- **G28**  `tests/desktop_service.js`, `tests/test_desktop_workbench.py`.
  가짜 프로세스도 exit 뒤 close를 보내며 `test_desktop_service_recovery`가 표준 출력 ok를 확인한다.
- **G29·G30**  `tests/test_windows.py`. `test_private_home_acl`은 권한이 넓은 상위 폴더를 쓴다.
  `test_cancel_kills_background_descendants`는 실제 자손이 쓰기를 시작한 뒤 중단되는지 검사한다.
- **G31**  `tests/test_acp.py`의 `test_cancel_running_command_and_continue`도 취소 후 반복 기록이 멈춰야 한다.
- **G32**  `tests/platform_files.py`와 `tests/test_auth.py`, `tests/test_daemon.py`, `tests/test_workbench.py`,
  `tests/desktop_recovery.js`에서 인증·서버 상태·SQLite·복구 파일의 실제 ACL을 확인한다.
  `desktop/recovery.js`는 빈 임시 파일에 ACL을 설정한 다음 내용을 기록한다.
  `test_first_sign_in_registers_and_stores_credentials_privately`,
  `test_the_home_is_private_to_its_owner_even_if_an_older_version_left_it_open`,
  `test_a_background_server_is_started_reused_and_replaced_by_a_newer_build`,
  `test_state_survives_server_ports_and_merges_separate_drafts`.
- **G33**  `tests/test_terminal_theme.py`의 `test_notifications_preserve_a_draft_and_work_while_a_picker_is_open`에서
  질문 창 등록을 기다린다.
- **G34**  `tests/platform_files.py`의 링크 검사 대상은 `%SystemRoot%\win.ini`다.
  `test_invalid_missing_outside_and_symlink_paths_are_refused`와
  `test_preview_is_readonly_capped_authenticated_and_root_restricted`가 사용한다.
- 브라우저 검사 중 드러난 경합도 보강했다. `tests/test_web_timeline.py`는 페이지 상태가 정의된 뒤 시작한다.
  `tests/test_web_file_review.py`는 Chrome이 내려받은 파일을 읽을 수 있고 내용까지 일치할 때까지 기다린다.
  `tests/test_web_e2e.py`와 `tests/test_web_e2e_more.py`는 재시도 전에 완료 상태까지 기다린다.
  되돌리기를 시험할 때 테스트 자체의 홈도 작업 폴더에서 분리했다.

### 추가로 확인한 Windows 프로세스 문제

- **I1**  `runtime/winprocess.py`, `mcp.py`. MSYS가 일반 프로그램도 작업 그룹 밖에서 실행할 수 있던
  설정을 제거했다. 상주 MCP 데몬은 별도 하위 그룹으로 등록한다. 해당 데몬이 있을 때는 종료 대상이 실제로
  이번 명령에 속하고 데몬 쪽에 속하지 않는지 프로세스 핸들로 확인한다. 명령의 정상 종료 때는 기존처럼
  백그라운드 프로그램을 남긴다. I01에서 시간 초과 후 쓰던 `late.txt`가 없어지고 `early.txt`만 남았다.
  `test_cancel_exec_programs`는 로그인 설정 유무와 전경·배경을 조합한 네 경우에 실제 Python과 sleep을 실행한다.
  `test_timeout_cancels_native_writer`도 추가했다. `test_windows.py`의
  `test_daemon_start_survives_command_cancel`에서 별도 등록한 데몬이 계속 실행되는지도 검사한다.
- **I2**  `runtime/shellenv.py`. 일반 명령은 표준 입력을 NUL로 돌리고 훅에는 명령 뒤에 있는 JSON만 넘긴다.
  I02의 표준 입력 종류가 1에서 2로 바뀌고 `/dev/stdin`은 비었다. 경로 없는 `rg`도 `needle.txt`를 찾았다.
  `test_command_stdin_and_pathless_search`와 `test_windows.py`의 `test_hook_body_and_refusal_survive_login`.
- **I3**  `windows_tools.py`, `limits.py`, `mcp.py`, `tui.py`, `ui.py`.
  npm·Codex·MCP·편집기에서 쓰는 자식 환경에만 현재 폴더의 프로그램을 먼저 찾지 않도록 설정했다.
  사용량 조회는 실행기가 있는 폴더에서 시작한다. I03에서 두 경로가 작업 폴더의 프로그램을 사용하던 현상이 재현됐고,
  수정 후 세 경우 모두 PATH에 있는 프로그램을 사용했다. `test_npm_helpers_ignore_current_folder`.
- **I4**  `windows_terminal.py`, `runtime/winprocess.py`.
  종료 API가 성공한 뒤에도 셸이 5초 이상 실행되는 사례를 `tests/test_workbench.py`의
  `test_active_terminal_keeps_its_session_and_workspace`에서 확인했다. 시작 전에 셸을 작업 그룹에 넣고,
  터미널을 닫을 때 최대 1초 기다린 뒤 남은 하위 프로세스도 종료한다.
  `test_close_during_terminal_startup_releases_workspace`로 종료 후 폴더를 지울 수 있는지 확인했다.
  API 검사는 수정 후 별도 5회 모두 통과했다. I04가 도착했을 때 이미 첫 수정이 반영돼 있었다.
  첫 수정과 최종 수정에서 각각 6회씩 셸이 남지 않았다.
  이번 검사에서 남은 두 세트와 별도 재현 한 세트를 종료했다. 추가 승인한 이전 네 세트도 각 Git Bash의 작업 폴더가
  위 테스트의 임시 작업공간인지 확인하고 종료했다. 관련 콘솔 호스트와 셸 12개 모두 종료된 것을 확인했다.

## 전체 테스트와 빌드

저장소의 `.venv` Python 3.12에서 실행했다. 각 묶음은 아래 명령에서 `N`을 1~5로 바꿔 병렬 실행했다.
코어는 그룹마다 별도 사용자 홈과 임시 폴더를 사용했다. 브라우저는 실제 Chrome과 격리된 시험 프로필을 사용했다.

```powershell
$env:PYTHONUTF8 = '1'
$python = '.\.venv\Scripts\python.exe'
& $python -m pytest -q --tb=short -p no:cacheprovider -rfEs --suite=core --shard N/5
& $python -m pytest -q --tb=short -p no:cacheprovider -rfEs --suite=browser --shard N/5 --require-browser
uv run --no-sync pyflakes src tests .github/scripts
uv run --no-project --python 3.9 python -I -c "import sys; sys.path.insert(0, 'src/freehand/runtime'); import agent"
Push-Location desktop
..\.venv\Scripts\python.exe ..\.github\scripts\npm_audit.py
npm.cmd run test:build-deps
npm.cmd run test:updates
Pop-Location
npm.cmd --prefix desktop run dist -- --win --x64 --publish never
Push-Location desktop
.\node_modules\.bin\electron-builder.cmd --config scripts/builder-config.js --win --x64 --publish never
Pop-Location
```

| 전체 실행 | 파일 수 | 테스트 수 | 통과 | 실패 | 오류 | 생략 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 코어 최종 | 119 | 2,328 | 2,305 | 0 | 0 | 23 |
| 브라우저 4차 | 45 | 452 | 451 | 0 | 0 | 1 |
| 중복 파일 제외 | 153 | 2,780 | 2,756 | 0 | 0 | 24 |

저장소의 `test_*.py` 파일 155개를 모두 수집 대상으로 삼았다. 별도로 제외한 파일은 없다.
터미널 종료와 요청서 8을 반영한 뒤 코어 전체를 실행했다. 브라우저 전체는 해당 변경 전 마지막 실행 결과다.
변경 후 브라우저는 같은 명령에서 그룹을 나누지 않고 아래 필터를 붙여 12건 모두 재검증했다.
개별 재검증 건수는 표에 더하지 않았다.

```powershell
-k "terminal or usage_page or try_again_sends or failed_turn_is_tried_again"
```

데스크톱 시작 오류 수정 후에는 검증한 내장 CLI를 유지하고 마지막 명령으로 Electron 패키지를 다시 만들었다.
터미널과 추가 요청 8의 수정 뒤에는 내장 CLI까지 포함하는 전체 빌드를 다시 실행했다.
각 묶음에서 같은 파일의 다른 테스트를 실행할 수 있으므로 파일 수는 합산하지 않았다.
수집 단계의 POSIX 전용 모듈 두 개는 테스트 건수와 별도로 집계했다. 같은 모듈이 그룹마다 반복 보고된다.
`test_fullscreen.py`와 `test_terminal_startup_cleanup.py`는 POSIX 의사 터미널 전용이다.

코어에서 생략된 23건은 Unix 소켓 6, termios 4, shebang 스크립트 3, POSIX 실행기 3,
기존 백그라운드 훅 검사 2, Harbor 미설치·fsmonitor 표지 경로 오류·오프라인 Copilot 런타임 부재·
fcntl 미지원·파일 심볼릭 링크 권한 제한이 각 1건이다.
[9차 검토](windows-review-9.ko.md)에서 Git for Windows의 fsmonitor 실행을 확인하고 훅 검사 3건의 생략 원인을 수정했다.
브라우저에서는 다른 확장자로 연결하는 파일 심볼릭 링크 권한이 없어 `test_web_preview.py`의 1건을 생략했다.
Windows에서 새로 건너뛰게 한 기존 테스트는 없다. 기존 홈 복구 검사는 Windows에서도 ACL을 확인하도록 되살렸다.

### 중간 실행과 재검사

- 초기 코어 실행의 5개 그룹 중 하나는 110개 진행 후 중단했다. 새 Windows 프로세스 클래스가 이전 테스트의
  `subprocess.Popen` 대체 함수를 거치지 않아 Copilot 로그인 어댑터가 실행됐다.
  해당 그룹과 자식 프로세스를 종료했다. 로그인을 승인하지 않았다. 테스트를 공통 실행 함수에서 가로채도록 변경했다.
- 초기 코어의 완료된 4개 그룹은 1,827건 통과, 4건 실패, 20건 생략이었다.
  실패는 Copilot 모의 처리, Electron의 앱 ID 설정을 지원하지 않는 모의 객체 두 곳, 존재하지 않는 가짜 소켓 경로였다.
- 초기 브라우저 전체는 449건 통과, 1건 실패, 준비 오류 1건, 생략 1건이었다.
  `test_file_matrix_previews_menus_downloads_copy_and_finder`에서 잠긴 다운로드 파일을 읽으려 했고
  `test_composer_sends_explicit_intent_and_keeps_old_backend_steering`에서는 화면 상태가 만들어지기 전에 접근했다.
- 두 번째 브라우저 전체는 450건 통과, 1건 실패, 1건 생략이었다. 같은 실패의 종료 검사에서도 오류가 발생했다.
  `test_image_already_shown_at_block_end_does_not_revert_when_text_resumes`에서 `markdown`을 찾지 못했다.
  원인 전체는 확인하지 못했다. Windows에서 서버가 요청을 받기 전 연결을 12개 열면 기본 대기열 5에서 6번째가 시간 초과됐다.
  `runtime/auth.py`의 Windows 로컬 서버 대기열을 64로 늘려 12개가 모두 연결됨을 확인했다.
  이 조정은 코어 재실행이 시작된 뒤 반영했다. 변경 후 중복 포트·경로 인용·서비스 종료와 데몬 11건을 별도로 검증했다.
- 세 번째 브라우저 전체는 450건 통과, 1건 실패, 1건 생략이었다.
  `test_web_e2e_a_failed_turn_is_tried_again_with_the_same_message`에서 재전송한 뒤 응답이 오지 않았다.
  버튼이 표시돼도 서버가 작업 중이면 재시도가 거절된다. 당시 정확한 시점은 확인하지 못했다.
  위의 대기 조건과 격리 변경 뒤 이 테스트와 `test_try_again_sends_the_images_of_the_message_again`을
  `--keep-duplicates`로 각각 5회 반복해 총 10건이 통과했다.
- 터미널 수정을 추가한 뒤 코어 중간 실행은 2,297건 통과, 1건 실패, 23건 생략이었다.
  `test_gc_readonly_objects_and_missing_marker`에서 방금 만든 표지 없는 폴더를 삭제하지 못했다.
  Windows에서 수정 시각과 기준 시각이 같아도 보관 기간 0일인 오래된 스냅샷 정리 요청이 적용되도록 했다.
  이 검사와 I2·I3 개별 검사는 통과했다. 중간에 필터를 공백 기준으로 나눈 한 명령은 수집 전 인수 오류로
  테스트를 실행하지 못해 두 필터를 별도 실행했다.
- 개별 검사에서 잠금 폴더를 만드는 주체, 복구 초안의 ACL, 긴 TEMP와 긴 홈이 겹치는 경우를 추가 보완했다.
  G33은 같은 파일을 20번 지정하고 `--keep-duplicates`와 `-k`로 해당 검사만 반복해 20건 모두 통과했다.
  전체 결과에 개별 재시도나 중간 결과를 합산하지 않았다.
- pyflakes, Python 3.9 단독 런타임 import 및 데스크톱 의존성·업데이트 검사를 실행했다.
  단독 import는 `agent`와 `providers`, `auth`, `shellenv`, `wsclient`, `calltrace`를 확인했다.
  업데이트 테스트 19건과 빌드 의존성 검사도 통과했다.
  npm 감사에서 저장소의 기존 허용 항목 1개 외에 새 미검토 항목은 없었다.
  PyInstaller는 선택 기능인 `aiohttp`와 `asyncssh`를 찾지 못했다는 경고를 냈다.

## 설치와 남은 범위

현재 사용자에게 무인 설치 옵션 `/S /currentuser`로 설치했다. 새 앱의 실행 파일과 내장 CLI를 검증한 후
기존 Freehand 0.1.5의 사용자별 제거 프로그램을 실행했다. 기존 앱의 등록과 프로그램 폴더가 사라졌고
사용자 데이터 삭제 옵션은 사용하지 않았다. 기존 홈과 앱 프로필의 최상위 항목 중 사라진 항목은 없었다.
작업 중 추가된 수정은 같은 Freehand Local 설치에 다시 반영했다.

시작 메뉴의 바로가기는 `%LOCALAPPDATA%\Programs\Freehand Local\Freehand Local.exe`로 연결됐다.
등록된 게시자는 Freehand Local Build다. 최종 설치 폴더의 파일 3,564개가 패키지와 SHA-256 기준으로 일치했다.
추가 파일은 제거 프로그램 하나였다. 세 종류의 CLI 검사도 각각 2건씩 통과했다.
설치본에서 별도 프로필과 한글 `FREEHAND_HOME`으로 실행한 결과는 종료 코드 0,
`page=true`, `ready=true`, `bridge=function`이다. 기본 홈을 만들지 않았다.
내장 CLI의 로컬 서버에서도 터미널 종료 후 작업 폴더 이름을 변경하고 서버를 정상 종료했다.
평소 사용하는 계정으로 로그인해 실제 대화를 보내거나 기존 초안을 직접 열어 보지는 않았다.

사용자 CLI와 압축 전 내장 CLI, 설치 후 내장 CLI는 각각 아래 명령으로 ConPTY와 JSON 재개·내보내기를 확인했다.
검사할 실행 파일의 절대 경로를 해당 프로세스에서만 `FREEHAND_TEST_CLI`로 지정했다.

```powershell
.\.venv\Scripts\python.exe -m pytest -q --tb=short tests/test_windows.py `
  -k "native_cli_through_conpty or cli_json_resume_and_export"
```

사용자 CLI는 `uv`가 이 체크아웃에 연결한 편집 가능 설치다. 소스가 바뀌면 CLI도 바뀌며 설치된 의존성은
`uv.lock`과 다를 수 있다. 제거 명령은 `uv tool uninstall freehand-ai`다. 데스크톱은 별도 내장 CLI를 쓴다.
이번에 사용자 PATH와 영구 PowerShell 실행 정책은 바꾸지 않았다.

Windows 네이티브 프로그램에서 직접 `python3`를 호출하면 Microsoft Store 별칭이 선택될 수 있다.
실제 사용자 클립보드를 덮어쓰거나 외부 계정을 인증하지 않았다. macOS·Linux 실행 검증과 코드 서명은 수행하지 않았다.
새 정책은 기존 공유 폴더의 모든 과거 파일 권한을 일괄 수정하지 않는다. 비공개 홈 사용을 권한다.

### 보관한 산출물과 정리 내역

- `desktop/dist/Freehand-Local-0.1.5-windows-x64.exe` 149.99 MiB
  SHA-256 `0e7f152bd46f1ad1b4713c2ea28e978d9615bb273a89cb67507ab95b06fe86f3`
- `desktop/dist/Freehand-Local-0.1.5-windows-x64.zip` 185.56 MiB
  SHA-256 `8d1f99e7408ae087597013cbd2a4327b7b76fd69c5bff4cea4cdc73d862d6307`
- `desktop/dist/SHA256SUMS.txt` 208바이트. ZIP 내 파일 3,563개의 무결성 검사를 통과했다.
- 최종 설치 폴더 448.78 MiB, 배포 폴더 335.54 MiB.
- 기존 `build/`의 이전 기록과 테스트 파일 목록 등은 합계 65.80 MiB다.
  기존 실행 환경 `.venv/` 83.82 MiB, `desktop/node_modules/` 439.70 MiB, `.pytest_cache/` 0.05 MiB도 유지했다.
- 작업 전부터 있던 사용자 TEMP의 `freehand-smoke-*` 4개 114.46 MiB와
  `freehand-cdp-*` 495개 4,780.77 MiB는 승인된 이번 작업의 임시 파일에 포함하지 않았다.
  기존 도구의 공용 캐시와 다른 검토자가 만든 임시 파일도 정리 대상에서 제외했다.
- 영구 삭제 명령은 자동 승인 검토에서 차단됐다. 재생성 가능한 `desktop/.pyinstaller`, `desktop/runtime`,
  `desktop/dist/win-unpacked`, 구 배포 파일과 이번 검사에서 만든 브라우저 프로필 450개, 임시 작업 폴더,
  시험용 로그와 임시 스크립트는 경로와 링크 여부를 확인한 뒤 휴지통으로 옮겼다.
  중간 빌드를 포함해 약 5.02 GiB다. 휴지통은 비우지 않았다.

요청서 9는 작업 도중 추가로 발견했다. 이번 범위는 요청서 5·6, 같은 수정의 회귀 H3, 별도 승인한 8과 앱 시작 오류다.
9의 17개 항목을 별도 검증하거나 전부 해결한 것으로 간주하지 않았다.
