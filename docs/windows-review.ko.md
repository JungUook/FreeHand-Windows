# Windows 포트 재검증 기록

2026년 12월 13일 · Windows 11 x64 · Python 3.12 · Git for Windows · 기준 커밋 `0d81831`

검토 자료는 `REQUEST.ko.md`와 추가 검토 2·3·4, `full-suite-failures.txt`, `repro_checks.py`다.
재현 프로그램은 변경하지 않았다. 원래 9건이 실패했고 수정 후에는 8건 성공, 1건 조건부 생략, 1건 정보 출력으로 실패가 없었다.
조건부 생략된 A3의 동작은 별도 회귀 검사와 배포본 검사에서 확인했다.

## 실행 결과

| 묶음 | 테스트가 수집된 파일 | 수집 | 통과 | 실패·오류 | 생략 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 코어 | 118 | 2,295 | 2,271 | 0 | 24 |
| 실제 Chrome | 45 | 452 | 451 | 0 | 1 |
| **합계** | **152** | **2,747** | **2,722** | **0** | **25** |

코어 묶음별 통과 수는 456, 481, 463, 426, 445건이다. 생략 수는 2, 8, 3, 4, 7건이다.
브라우저 묶음별 통과 수는 91, 91, 78, 96, 95건이다. 네 번째 묶음에서 한 건을 생략했다.
원본 실행 로그는 이 PC의 `build/release-core/0.log`부터 `4.log`, `build/release-web-0.log`부터
`release-web-4.log`까지다.

집계 단위는 pytest가 수집한 고유한 테스트 ID다. 양쪽에 테스트가 있는 파일이 11개다.
`tests/test_fullscreen.py`와 `tests/test_terminal_startup_cleanup.py`는 POSIX 의사 터미널 전용이어서
수집 시 모듈 전체가 생략됐다. 이 두 파일까지 154개를 대상으로 했다. 분할 실행 때마다 중복 출력되는 두 줄은 합산하지 않았다.

최초 전체 실행 중에는 수정 전 모듈을 불러온 프로세스도 있었다. 처음 브라우저 실행은 425건 통과, 12건 실패,
14건 준비 오류, 1건 생략이었다. Chrome 포트 파일의 일시적인 읽기 잠금과 경로·개행 문제를 수정한 뒤 전체를 재실행해 451건 통과, 1건 생략을 확인했다.
파일 경로 검사를 보강한 뒤 관련 6개 파일을 다시 실행한 결과는 48건 통과, 1건 생략이었다.
추가 검토 4 반영 중에는 450건 통과, 프로젝트 메뉴 1건 실패, 1건 생략이 나왔다. 초기 목록과 글꼴이 준비된 뒤
실제 마우스로 클릭하게 조정했다. 최종 결과는 5개 묶음 전체를 새로 실행해 집계했다.
코어 중간 실행에서는 연속 Esc 입력 후 방향키를 누르는 검사 1건이 실패했다.
프롬프트가 비운 입력을 기록에서 다시 읽을 때까지 기다리도록 하고, HTML 미리보기 테스트에서 서버를 종료한 뒤 소켓을 닫도록 했다.
추가 검토 4를 반영한 코어 중간 실행에서는 2,269건 통과, 2건 실패, 24건 생략이 나왔다.
한 건은 CLI 자식 프로세스가 12초 한도를 넘었다. 프로세스 12초 제한은 유지했고 요청 시간을 재는 기준은
모의 서버가 처음 요청을 받은 시점으로 바꿨다. 기존 4~10초 기준에 더해 요청이 딱 한 번 왔는지도 확인한다.
다른 한 건은 터미널에 Ctrl+C를 보낸 뒤 프롬프트를 기다리다 시간 초과됐다. 명령 시작을 출력으로 확인하고
중단 신호를 보내는 경우도 별도로 검증했다. 두 시간 초과의 직접 원인은 확인하지 못했다.
이전 보고의 617건은 여러 실행을 더한 값이었다. 이번 합계에는 선별 실행과 단독 재시도를 더하지 않았다.

- 새로 생략한 검사는 `test_web_preview.py::test_image_symlink_with_document_name_uses_server_type` 1건이다.
  이 계정은 파일 심볼릭 링크를 만들 수 없다(WinError 1314). 다른 확장자의 별칭이 같은 파일로 해석되는 조건은
  디렉터리 정션으로 대체할 수 없다. 루트 경계 검사는 실제 정션으로 계속 실행했다.
- 기존 생략 사유에는 POSIX 전용 파일 권한·터미널·소켓·셸 실행기, 별도 Copilot 런타임과 Harbor 부재,
  심볼릭 링크 권한, fsmonitor 검사 경로 오류가 있다. [9차 검토](windows-review-9.ko.md)에서 당시의 생략 사유를 정정했다.
  실제 Windows ACL, ConPTY 입출력과 종료, 소켓 대기,
  파일 잠금은 Windows 회귀 검사에서 다뤘다. macOS·Linux 실기기와 실제 유료 모델 호출은 검증 범위 밖이다.

## 수정 사항과 회귀 검사

아래 이름은 별도 표시가 없으면 `tests/test_windows.py`의 테스트다. 제품 경로는 `src/freehand` 기준이다.

### A1·A2, E1·E2 — Git Bash 명령 전달

`runtime/shellenv.py`가 명령을 UTF-8과 LF로 기록해 닫을 때 삭제되는 임시 파일 핸들로 전달한다.
명령 내용은 Windows 명령줄을 거치지 않는다. 로그인 전에 전용 파일 설명자를 확보해 개인 프로필이 표준 입력을 읽어도
명령을 잃지 않는다. 실행 시 표준 입력은 비어 있고 `$0`은 `bash`다. 줄 번호는 원문과 일치한다.
명시적으로 지정한 Bash와 `usr/bin/bash.exe`에서는 로그인 환경을 사용한다.

- `test_command_survives_msys_argument_limits` — 8,150부터 40,000자까지 여섯 길이의 출력 일치
- `test_heredoc_and_concurrent_shells` — 한글 12,000자, 공백·한글 경로, 동시 실행 세 개와 임시 파일 정리
- `test_script_and_command_have_identical_quoting` — sed, grep, Python, JSON, awk 등을 스크립트 결과와 대조
- `test_git_bash_context_login_and_diagnostics` — 입력을 읽는 프로필, 환경 변수, 한글 15만 자, 오류 줄 번호
- `test_explicit_usr_bin_bash_gets_standard_tools` — 프로필 없이 지정한 셸에서 ls, grep, head 찾기

### A3·A4·A5 — Python, 환경 설명과 시작 시간

`runtime/bin/python3`와 `pyproject.toml`에 Git Bash용 실행 스크립트를 포함했다.
`python3`가 없거나 WindowsApps 별칭이면 이 명령과 자식의 PATH 앞에 스크립트 폴더를 넣는다.
별도로 설치한 `python`이 필요하다. Windows 사용자 PATH는 바꾸지 않았다.
`session.py`는 승인받은 Windows 첫 메시지에 Git Bash, 슬래시 경로, `python` 사용법을 표시한다.
기본 Git Bash에 개인 프로필이 없을 때만 로그인 초기화를 줄인다. 프로필은 매번 확인한다.
검색 순서와 범위는 [사용 안내](windows.ko.md)에 정리했다.

- `test_indirect_python3_even_when_a_store_alias_is_first` — 직접 실행, env, xargs, 자식 Bash, shebang
- `test_cli_json_resume_and_export` — 로컬 모의 API를 통해 긴 한글 명령과 역슬래시를 보존하고
  `env python3` 실행, 이어가기와 HTML 내보내기까지 확인
- 시작 비용은 재현 프로그램에서 686ms에서 273ms로 줄었다. 같은 실행의 단순 `bash -c`는 각각 85ms, 61ms였다.
  실행 부하가 달라 참고치다. 재현 프로그램의 `bash -lc` 표시는 고정된 문구다.

### A6 — 내장 터미널

`windows_terminal.py`에서 ConPTY 바이트 스트림을 직접 받아 증분 UTF-8 디코더를 적용했다.
터미널 화면 다시 그리기로 같은 행이 여러 번 출력될 수 있어 전체 출력 글자 수와 순수 디코딩 검사를 분리했다.
처음에는 한글 60,000자 입력에 대체 문자 9개가 나왔고 수정 후 0개였다. 기존 라이브러리 내부 손실 지점은 특정하지 않았다.

- `test_console_decodes_split_characters`, `test_console_decodes_at_every_byte_boundary`
- `test_native_cli_through_conpty`, `test_workbench.py::test_terminal_interaction_interrupt_and_owner_isolation`
  에서 실제 셸 중단, 크기 변경, 종료도 확인했다.

### B1~B4, C2 — 소켓, 저장과 세션 조회

- `local_socket.py`에서 accept 직후 소켓 블로킹 상태와 Python의 시간 제한을 동기화했다.
  `test_accepted_socket_waits_for_delayed_data`가 지연 전송을 검사한다.
- `runtime/filelock.py`에서 같은 파일의 반복 잠금·해제, 공유와 배타 모드 전환을 처리한다.
  `test_flock_repetition_conversion_and_contention`이 다른 핸들과 경합하는 경우도 검사한다.
- 파일 교체는 최대 약 5초 동안 재시도한다. 계속 막히면 이전 파일을 유지하고 임시 파일 삭제를 시도한 뒤
  예외를 전달한다. 임시 파일도 잠겼다면 남을 수 있다. 대화 본문 저장 실패 시 해당 턴은 오류로 끝나고 다시 입력할 수 있다.
  여러 JSON 파일이 하나의 트랜잭션으로 저장되는 것은 아니므로 마지막 변경의 영속성은 보장되지 않는다.
  `test_session_replacement_while_another_window_reads`, `test_failed_save_keeps_original_and_removes_staging`,
  `test_failed_turn_save_returns_to_idle`에서 확인했다.
- `runtime/shellenv.py`의 core 정책에 Windows 기본 폴더 변수를 추가하고 호출자의 환경 사전을 복사한다.
  전용 작업 그룹이 없는 프로세스도 종료한다. `test_shell_policy_preserves_windows_roots_and_does_not_mutate`가 검사한다.
- 세션 조회 실패는 `session.info`가 교체 중인 `messages.json`을 읽다가 `PermissionError`로 500을 반환해
  응답에 `state`가 없던 문제였다. `session.py`와 `control.py`에서 일시적 읽기 실패를 짧게 재시도한다.
  두 세션에 네 클라이언트로 부하를 줬을 때 수정 전 16턴, 3,329회 조회 중 실패가 발생했다.
  수정 후 60턴, 8,125회 조회에서 오류가 없었다. `test_session_query_retries_a_sharing_violation`은
  세 종류의 파일 읽기가 각각 한 차례 거절되는 상황을 재현한다.

### D1·D2 — 신뢰 확인 전 프로그램 실행과 파일 경로

- 도구 검색은 `runtime/shellenv.py`로 모았다. Windows에서 현재 폴더와 상대 경로를 검색 대상에서 빼고
  Git과 기본 도구는 절대 경로로 실행한다. 적용 지점은 `session.py`, `snapshots.py`, `cli.py`, `tui.py`,
  `gitflow.py`, `limits.py`, `workbench.py`, `mcp.py`, `windows_tools.py`, `windows_terminal.py`,
  `server.py`와 `desktop/main.js`다. 사용자 명령과 배치 파일의 검색 동작을 유지하려고
  `NoDefaultCurrentDirectoryInExePath`는 새로 설정하지 않았다.
- `test_tool_lookup_skips_current_directory`는 위 변수를 제거하고 현재 폴더에 무해한 동명 실행 파일을 놓는다.
  신뢰 판정, 프로젝트 키, 파일 색인, doctor, 스냅샷, Bash와 편집기 선택을 검사했다.
  클립보드 호출은 실행 경로를 기록하고 실제 복사는 막아 사용자의 클립보드를 보존했다.
- `windows_tools.py`, `server.py`, `control.py`, `inputs.py`, `workbench.py`와 `web/md.js`에서
  경로를 확인한다. 링크·이미지의 URL 인코딩과 두 종류의 구분자를 고려해 UNC·장치 경로를 파일 접근 전에 거부한다.
  네트워크 공유를 앱 작업 폴더로 선택하거나 원격 폴더를 기준으로 미리보는 동작은 허용하지 않는다.
  사용자가 셸에서 직접 실행하는 명령의 네트워크 접근을 막지는 않는다.
- `test_remote_paths_rejected_before_filesystem_access`가 경로 해석, 파일 조회와 상태 확인을 가로챈다.
  실제 외부 SMB 서버에는 연결하지 않았다.

### C1·C3·C4 — 기존 실패 74건 대조

첨부 목록 24개 파일의 74개 ID를 수집 목록과 대조했다. 74건 모두 최종 코어 실행에서 통과했다. 아래 파일명은 `tests/test_`와 `.py`를 생략했다.

| 파일 | 건수 | 확인하거나 수정한 내용 |
| --- | ---: | --- |
| `file_index_paths`, `inputs` | 28 | Windows에서 허용하는 유니코드 파일명, 드라이브, 공백 이스케이프, WSL 경로 모의 처리 |
| `worktree_files`, `web_files`, `html_preview`, `web_ui` | 13 | 정션을 통한 경계 검사, 실행 파일 확장자, 플랫폼별 편집기와 미리보기 |
| `anthropic_images`, `calltrace` | 5 | 명령 인용, JSON 역슬래시 보존, 셸용 경로 인용 |
| `ci`, `packaging`, `brand_assets`, `release_workflows` | 8 | 링크 권한에 맞춘 리소스 검사, Git Bash, SVG의 LF 고정, 포트 안내 |
| `vertex`, `connections`, `setup`, `terminal` | 9 | `CLOUDSDK_CONFIG` 우선 적용, 실제 ACL 확인, 줄바꿈과 화면 갱신 |
| `trust`, `usercommands` | 5 | Windows 경로 JSON 인용과 경로 구분자 |
| `tui`, `tui_details`, `tui_fixes` | 3 | 플랫폼 분기, 네이티브 편집기 호출, 과거 CRLF 기록 읽기 |
| `web_syntax` | 1 | 긴 JavaScript 검증 코드를 Node 표준 입력으로 전달 |
| `server`, `model_discovery` | 2 | Ctrl+C 실제 종료 확인, 모의 서버 측에서 시간과 요청 횟수 측정 |

중단됐던 `test_interactive.py`도 전체 실행했다. Windows에서 자기 프로세스에 SIGINT를 전달하던 검사는
Python 주 스레드 인터럽트로 변경했다. 실제 프로세스 종료는 ConPTY와 서버 종료 검사로 따로 확인했다.
`ui.py`의 출력 추적 스레드는 세션이 끝날 때 중지한다. `tests/repl_driver.py`와 `tests/conftest.py`에서
실패해도 테스트 입력 파이프를 닫는다. 이번 실행은 결과 출력 뒤 모든 pytest 프로세스가 종료됐다.

### 추가 검토 4 — 실행 환경, 저장, 화면과 권한

최종 검토 문서에 실린 13개 항목을 기준으로 정리했다.

- F1·F2. `runtime/shellenv.py`, `runtime/agent.py`, `inputs.py`, `hooks.py`, `ui.py`에서
  기본 UTF-8 해석이 실패한 줄은 Windows OEM 코드 페이지로 읽는다. 동일한 한 줄에서 여러 인코딩을 섞으면
  자동 판별에는 한계가 있다. 셸 훅은 명령 뒤에 NUL 구분자를 두고 그 뒤의 JSON만 표준 입력으로 받는다.
  명시한 드라이브 절대 경로의 exe도 지원한다. `test_oem_and_bash_output_for_commands_and_hooks`,
  `test_hook_body_and_refusal_survive_login`에서 검사했다.
- F3. `runtime/winprocess.py`, `runtime/shellenv.py`, `windows_terminal.py`에서 Windows가 전달한
  변수 이름 철자를 복원하고 정책에 따른 덮어쓰기는 대소문자를 구분하지 않는다.
  `test_native_variable_spelling_and_override_policy`에서 확인했다.
- F4. `session.py`에서 같은 볼륨의 이름 변경으로만 휴지통에 옮긴다. 사용 중인 파일 때문에 실패하면
  이동 시각을 지우고 `server.py`가 HTTP 409를 반환한다. 다른 창의 삭제 알림은 성공한 뒤에만 전송한다.
  `test_busy_trash_never_copies_or_reports_deletion`에서 실제 열린 파일로 확인했다.
- F5. `runtime/winprocess.py`에서 독립 실행을 명시한 프로세스에 한해 작업 그룹에서 벗어날 수 있게 했다.
  `mcp.py`의 상주 데몬만 독립 시작을 요청한다. 바깥 작업 그룹이 거부하면 일반 시작으로 돌아가며 이 경우에는
  명령이 취소될 때 함께 끝날 수 있다. `test_daemon_start_survives_command_cancel`은 실제 시작 함수를 사용한다.
  `test_daemon_retries_when_outer_job_denies_breakaway`는 권한 거절을 모의한다.
- F6·F7. `ui.py`의 POSIX `/context`는 원본의 vi 기본값과 인수를 유지한다. `workbench.py`가 Windows의
  MCP 명령과 환경 변수 양쪽에서 역슬래시를 보존한다. `test_context_editor_preserves_posix_arguments`와
  `test_native_mcp_arguments_and_pairs`에서 확인했다.
- F8. `tui.py`와 `windows_tools.py`가 UTF-16LE 널 종료 문자열을 CF_UNICODETEXT로 내보낸다.
  OSC 52 대체 경로를 유지했다. `test_unicode_clipboard_memory_and_fallback`에서 실제 메모리 내용을 확인하고
  시스템 클립보드 호출만 모의했다. 사용자의 클립보드는 덮어쓰지 않았다.
- F9. `html_preview.py`에서 최종 경로의 각 요소도 다시 확인한다. `test_html_preview.py`의
  `test_assets_are_relative_bounded_and_do_not_serve_other_files`에 숨김 폴더로 향하는 정션과
  Windows 짧은 경로 검사를 추가했다. 8.3 별칭 생성 여부는 볼륨 설정에 달려 있다.
- F10~F12. `session.py`와 `cli.py`에서 폴더 경로를 정규화해 기존 기록을 검색한다. 신뢰 기록의 철자도
  비교한다. NUL 출력에서도 표준 스트림에 UTF-8을 사용한다. `inputs.py`, `server.py`에서 역슬래시 입력을
  슬래시로 바꿔 자동 완성한다. `test_session_spelling_and_both_file_pickers`와
  `test_doctor_to_null_without_utf8_mode`에서 확인했다.
- F13. `runtime/filelock.py`, `runtime/auth.py`, `daemon.py`에서 새 인증 파일과 서버 상태 파일은
  처음 생성할 때부터 소유자·SYSTEM·관리자만 접근하도록 보호된 ACL을 지정한다.
  기존 홈 전체의 공유 설정은 사용자 파일에도 적용될 수 있어 일괄 변경하지 않았다.
  `cli.py`와 `windows_tools.py`의 doctor가 홈과 기존 파일의 넓은 권한을 확인해 경고한다.
  `test_private_writes_in_an_existing_folder`에서 Users 읽기 권한을 가진 임시 폴더에 빈 인증 저장소를 만들고
  파일 권한과 경고를 확인했다. 실제 사용자 자격 증명은 사용하지 않았다.

## 재현 명령

저장소 루트에서 실행했다. 코어는 프로세스마다 별도 임시 HOME, USERPROFILE, APPDATA, TEMP, TMP,
FREEHAND_HOME과 빈 Git 설정을 사용했다. 브라우저는 실제 Chrome을 사용하고 테스트별 Freehand 홈을 격리했다.
아래 반복문은 각 묶음의 명령을 나타낸다. 실제 실행에서는 묶음 안의 다섯 프로세스를 병렬로 실행했다.

```powershell
$env:PYTHONUTF8 = '1'
Remove-Item Env:NO_COLOR -ErrorAction SilentlyContinue
$python = '.\.venv\Scripts\python.exe'
foreach ($i in 1..5) {
  & $python -m pytest -q --tb=short -p no:cacheprovider -rfEs --suite=core --shard "$i/5"
  & $python -m pytest -q --tb=short -p no:cacheprovider -rfEs --suite=browser --shard "$i/5" --require-browser
}
uv run --no-sync pyflakes src tests .github/scripts
uv run --no-project --python 3.9 python -I -c "import sys; sys.path.insert(0, 'src/freehand/runtime');
import agent, providers, auth, shellenv, wsclient, calltrace"
Push-Location desktop
..\.venv\Scripts\python.exe ../.github/scripts/npm_audit.py
npm.cmd run test:build-deps
npm.cmd run test:updates
npm.cmd run dist -- --win --x64 --publish never
Pop-Location
```

정적 검사, Python 3.9 독립 불러오기, 데스크톱 빌드 의존성 검사와 업데이트 검사 두 묶음(23건, 19건)이 통과했다.
npm 감사는 저장소에서 이미 허용한 `GHSA-c6wh-w8c3-cv3g` 외에 새로 검토할 항목이 없었다.
PyInstaller는 선택 의존성 aiohttp·asyncssh와 winpty에 딸린 OpenConsole의 UI Automation DLL 두 개를 경고했다.
이 경로는 별도로 검증하지 않았다. 현재 내장 터미널은 Windows ConPTY API를 직접 호출한다.

## 재현 프로그램의 최종 출력 전문

긴 임시 경로에 따른 소켓 이름 제한을 피하려고 이 프로그램에 대해서만 TEMP와 TMP를 `build/r`에 지정했다.
수정 전과 후에 같은 조건으로 `.venv\Scripts\python.exe ..\freehand-fix-request\repro_checks.py`를 실행했다.
원본 출력은 이 PC의 `build/repro-before.log`와 `build/repro-release.log`에 있다.

```text
[OK  ] A1 긴 명령: 8,000~31,000자 명령이 모두 온전히 실행됨
[OK  ] A2 역슬래시: 모든 명령이 스크립트 파일로 실행한 결과와 같음
[SKIP] A3 python3 간접 호출: python3이 Store 스텁이 아님: <repo>/src/freehand/runtime/bin/python3
[OK  ] A4 환경 설명: bash에서 그대로 쓸 수 있는 정보
[INFO] A5 명령당 시작 비용: 포트 경로(bash -lc) 273ms, bash -c 61ms
[OK  ] A6 터미널 한글: '가' 61,179개 출력 중 깨짐 문자(U+FFFD) 0개
[OK  ] B1 소켓 accept: recv -> b'hello\n'
[OK  ] B2 파일 잠금: POSIX flock과 같은 동작
[OK  ] B3 저장 재시도: 2.0초 뒤 저장됨
[OK  ] B4 inherit: core: Windows 기본 변수가 유지됨

FAIL 0건: 없음
```

## 설치와 사용자 폴더

`runtime/auth.py`가 `FREEHAND_HOME`을 먼저 사용한다. 소스의 `test_overridden_home_does_not_create_default`와
별도 임시 사용자 프로필에서 앱을 실행한 검사 모두 지정된 경로만 사용했다.
과거 기본 홈에 빈 폴더가 생긴 원인은 확인하지 못했다. 기존 사용자 폴더와 인증 정보는 삭제하지 않았다.

현재 사용자용 NSIS 설치 프로그램이 종료 코드 0으로 완료됐다. 버전은 0.1.5다. 로컬 빌드에 게시자 서명은 없다.
설치 경로는 `%LOCALAPPDATA%\Programs\Freehand`다. 사용자 CLI는 기존 소스 연결을 유지했다.

- 설치한 앱을 격리된 프로필에서 시작해 페이지와 준비 상태가 true, 데스크톱 브리지가 function인지 확인했다.
  설치된 파일 중 `win-unpacked`에 대응하는 3,563개의 SHA-256이 전부 일치했다.
- `FREEHAND_TEST_CLI`를 설치된 내장 CLI의 절대 경로로 지정한 뒤 `tests/test_windows.py`의 55건이 통과했다.
  이 중 실제 바이너리를 실행한 것은 ConPTY와 JSON 대화·재개·내보내기 두 건이다. 나머지는 소스 검사다.
  기존 사용자 CLI로도 두 통합 검사를 실행했다. 모두 전체 결과와 별도로 확인했다.
- 휴대용 ZIP은 7-Zip 무결성 검사를 통과했다. 3,562개 파일을 포함한다.
  설치 프로그램 전용 `resources/elevate.exe`만 ZIP에 없다.

### 배포 파일 SHA-256

```text
83e39f40c69644c35bd866e353b91d23fe2218ccc1d7d5d539f6fd6925f114ed  Freehand-0.1.5-windows-x64.exe
ff383d8ddaf5595d302d6926e0cb019e59be693dfee9b1fc7f04fa5fc3d030b0  Freehand-0.1.5-windows-x64.zip
```
