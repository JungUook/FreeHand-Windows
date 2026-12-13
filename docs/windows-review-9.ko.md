# Windows 9차 검토와 추가 K1 검증 결과

2026년 12월 14일 Windows 11 x64에서 `windows-native` 브랜치의 `378bcf4`을 기준으로 J1~J17과 추가 승인된 K1을 확인했다.
사용자가 승인한 Windows 로컬 배포판 이름과 버전 0.1.5를 유지했다. 테스트에서 모델 응답은 로컬에서 모의했다.

## 재현 절차

제품 코드 수정 전 원본 17개와 `repro_checks.py`를 실행했다. 각 스크립트의 프로필과 임시 폴더를 분리했다.
수정 후 같은 스크립트로 다시 검사했다. 종료 코드만으로 결함을 판정할 수 없어 실제 출력과 파일 상태를 비교했다.
J16만 요청대로 `tests`에 원본 그대로 복사하고 검증 후 사본을 지웠다. 호출부나 검사 내용을 변경한 스크립트는 없다.

```powershell
$env:PYTHONUTF8 = '1'
.\.venv\Scripts\python.exe -u ..\freehand-fix-request\repro_checks.py
.\.venv\Scripts\python.exe -u ..\freehand-fix-request\repro-9\<J01~J15 파일>
.\.venv\Scripts\python.exe -m pytest -q -s -rs -p no:cacheprovider tests\J16_zz_fsmonitor_skip.py
.\.venv\Scripts\python.exe -I ..\freehand-fix-request\repro-9\J17_posix_context_test_location.py .
```

J07~J09는 기본 인수 `.\src`를 썼다. J08은 앱에서의 파일 접근을 가로채며 별도로 OS의 경로 해석을 확인한다.
이때 원본 스크립트가 로컬 `win.ini`와 루프백 주소의 존재하지 않는 공유를 직접 조회한다.

### repro_checks.py 전체 출력

수정 전 실패 0건, A5는 191 ms와 54 ms였다. 수정 후 전체 출력은 다음과 같다.

```text
[OK  ] A1 긴 명령: 8,000~31,000자 명령이 모두 온전히 실행됨
[OK  ] A2 역슬래시: 모든 명령이 스크립트 파일로 실행한 결과와 같음
[SKIP] A3 python3 간접 호출: python3이 Store 스텁이 아님: <repo>/src/freehand/runtime/bin/python3
[OK  ] A4 환경 설명: bash에서 그대로 쓸 수 있는 정보
[INFO] A5 명령당 시작 비용: 포트 경로(bash -lc) 203ms, bash -c 63ms
[OK  ] A6 터미널 한글: '가' 60,001개 출력 중 깨짐 문자(U+FFFD) 0개
[OK  ] B1 소켓 accept: recv -> b'hello\n'
[OK  ] B2 파일 잠금: POSIX flock과 같은 동작
[OK  ] B3 저장 재시도: 2.0초 뒤 저장됨
[OK  ] B4 inherit: core: Windows 기본 변수가 유지됨

FAIL 0건: 없음
```

A3는 Store 별칭보다 Freehand의 `python3` 스크립트가 먼저 검색되어 원본이 자체 생략했다.
별도 회귀 검사 `test_indirect_python3_even_when_a_store_alias_is_first`가 이 조건을 다룬다.
A5의 `bash -lc`는 원본 출력에 있는 고정 문구다. 실제 로그인 여부는 J1과 J2에서 따로 검사했다.

## 항목별 결과와 회귀 검사

소스 경로는 `src/freehand/` 기준이다. 별도로 표시하지 않은 테스트는 `tests/test_windows.py`에 있다.

### J1~J6 명령과 훅

- **J1** `runtime/shellenv.py`가 로그인 셸에서 내보낸 환경을 프로세스 메모리에 최대 8개까지 보관한다.
  셸, 홈, 작업 폴더, 전달 환경, 프로필 파일의 식별자·크기·수정 시각이 같을 때만 같은 환경을 쓴다.
  `test_login_exports_cached_for_hooks_and_reloaded`에서 명령과 훅의 로그인 횟수 및 프로필 변경 후 갱신을 확인했다.
- **J2** 같은 파일에서 `HOME`, 존재하는 `HOMEDRIVE`와 `HOMEPATH`의 조합, `USERPROFILE` 순서로 찾는다.
  `profile=[]`에서 `profile=[netHome]`으로 바뀌었다. 실제 명령은 비로그인 셸에서 실행된다.
  `test_login_home_drive_and_private_environment`는 호출자별 환경 분리도 확인한다.
- **J3** `runtime/shellenv.py`에서 명령과 훅 입력을 분리했다. 이전 I2 수정 상태에서는 `/dev/stdin`을
  다시 열 수 없었다. 이제 JSON 한 줄만 읽힌다. 일반 명령은 NUL을 받는다. I02도 파일 형식 2, 빈 입력,
  경로 없는 `rg` 검색 성공으로 확인했다. `test_hook_dev_stdin_and_exe_argument`는 한글과 긴 이모지 입력을 확인한다.
  `tests/test_hardening.py`의 1 MB 검사도 실행했다.
- **J4** 프로필 처리와 명령 전달을 분리해 fd 9 충돌을 없앴다. 불완전한 명령은 125로 실패한다.
  수정 전에는 실행 표시 파일 없이 0이었고 수정 후에는 표시 파일이 생기고 원래 종료 코드 3이 전달됐다.
  회귀 검사는 J1의 프로필에 `exec 9>`를 넣어 함께 수행한다.
- **J5** `runtime/shellenv.py`에 Git 설치 경로 기본값과 최종 `git` 대체 경로를 뒀다.
  최소 환경에서 `KeyError`로 중단되던 세션 조회가 0으로 끝났다. `test_sessions_without_programfiles`로 확인했다.
- **J6** `hooks.py`가 첫 실행 파일과 인수를 구분한다. 뒤의 도구 인수에 `.exe`가 들어간 셸 스크립트도
  WinError 193 없이 실행됐다. J3의 `test_hook_dev_stdin_and_exe_argument`가 이 조합을 검증한다.

J01 중앙값은 명령 1회의 시간과 전후 훅 2회의 합산 시간을 각각 나타낸다. 같은 PC에서 측정했지만 실행 시점의 부하는 다르다.
아래는 수정 전 첫 측정과 수정 후 마지막 측정이다. 빌드가 진행 중이던 별도 측정에서는 프로필 없음 343/718 ms,
프로필 있음 247/540 ms였다. 로그인 횟수는 시간 비교와 별도로 테스트에서 확인했다.

| 조건 | 수정 전 명령 | 수정 전 훅 | 수정 후 명령 | 수정 후 훅 |
| --- | ---: | ---: | ---: | ---: |
| 프로필 없음 | 208 ms | 488 ms | 183 ms | 472 ms |
| 프로필 있음 | 558 ms | 1,220 ms | 204 ms | 486 ms |

### J7~J11 폴더, 미리보기, 터미널

- **J7** `session.py`가 정확한 신뢰 키를 먼저 찾고, 대소문자가 다를 때는 실제 폴더가 같은지도 확인한다.
  서로 다른 디렉터리 `Repo`와 `repo` 중 전자만 신뢰하면 후자는 True에서 미결정으로 바뀌었다.
  `test_distinct_case_sensitive_projects_do_not_share_trust`에서 실제 대소문자 구분 폴더로 검증했다.
- **J8** `windows_tools.py`, `session.py`, `server.py`에서 NT 접두사, UNC, 드라이브 없는 루트,
  드라이브 상대 경로를 파일 조회 전에 걸러 낸다. 폴더 선택은 거절하고 키 계산은 원문만 반환한다.
  `test_nt_namespace_refused_before_lookup`의 6가지 입력 모두 파일 시스템에 접근하지 않았다.
- **J9** `html_preview.py`가 Windows 짧은 이름을 펼치고 해석된 루트 경계를 검사한다. 숨김 파일 우회는 계속 막고
  프로젝트 안의 일반 패키지 링크가 `node_modules/.pnpm/…/node_modules`를 거치는 경우를 허용했다.
  `lib.js`는 404에서 200으로 바뀌었다. 이 공통 경로 수정으로 POSIX에서도 pnpm 패키지 링크를 다시 허용한다.
  `tests/test_html_preview.py`의 `test_package_link_through_pnpm_store_stays_inside_root`로 검증했다.
- **J10** `windows_terminal.py`에서 번들 ConPTY를 우선 사용한다. Git Bash로 보낸 🍊가 깨진 `edbd8a`에서
  정확한 `f09f8d8a`로 바뀌었다. `test_terminal_non_bmp_roundtrip_and_bundled_host`에서 입출력과 대체 경로를 확인했다.
- **J11** J10에 필요한 `pywinpty`를 런타임 의존성과 번들에 유지했다. 제품 코드가 이제 패키지를 찾아 사용한다.
  J10 검사와 앱의 `resources/freehand/_internal/winpty/` 아래 `conpty.dll` 및 `OpenConsole.exe` 확인을 함께 했다.

### J12~J15 파일과 세션

- **J12** `session.py`, `hooks.py`에서 설정 읽기와 일시적인 권한 확인 실패를 재시도한다.
  Windows에서 설정을 계속 읽을 수 없으면 명령을 차단한다. 정책 훅 누락은 10,791회 중 676회에서
  3,804회 중 0회로 바뀌었다. 별도 반복에서도 8,467회 중 0회였다.
- **J13** `session.py`가 모델 목록을 다시 읽고 계속 실패하면 빈 캐시를 돌려준다. 상태 조회 오류는 1,623회 중
  101회에서 1,088회 중 0회로 바뀌었다. 별도 반복도 1,406회 중 0회였다.
  `runtime/auth.py`, `runtime/agent.py`, `daemon.py`, `control.py`, `acp_mcp.py`, `workbench.py`,
  `server.py`, `suggestions.py`도 원자적으로 교체되는 파일에 공통 읽기 함수를 사용한다.
  `test_settings_and_models_retry_reader_sharing_errors`는 J12와 J13의 일시 오류와 지속 오류를 모두 확인한다.
- **J14** `server.py`, `suggestions.py`, `session.py`에서 삭제 전 제안 작업을 취소하고 분리한다.
  늦게 온 저장 요청은 사라진 세션 폴더를 만들 수 없다. 삭제 후 폴더가 부활해 복원이 409로 실패하던 사례에서
  복원에 성공했다. `tests/test_next_question.py`의 `test_delete_detaches_pending_suggestion_and_restore_succeeds`로 확인했다.
- **J15** `session.py`, `server.py`가 새 세션의 경로와 웹 목록, 현재 프로젝트, 숨김, 고정, 보관 목록에
  같은 폴더 키를 쓴다. 웹의 1개씩 두 그룹이 한 그룹 2개가 되었고 열린 프로젝트와 CLI에서도 2개로 일치했다.
  `test_sidebar_unifies_existing_spellings_and_hidden_entries`로 확인했다.

### J16~J17 테스트 보완

- **J16** 원본 J16은 수정 전후 각각 3개가 통과했다. 역슬래시 경로는 다른 이름의 파일을 만들었고 슬래시로
  인용한 경로는 정상 표시 파일을 만들었다. Freehand의 네 작업은 훅을 실행하지 않았다.
  `tests/test_trust.py`의 `test_looking_at_a_repository_does_not_run_its_fsmonitor`에서 경로 인용을 고치고
  `docs/windows-review.ko.md`, `docs/windows-review-5.ko.md`의 원인 설명을 바로잡았다.
  `tests/test_hardening.py`에서 아래 두 검사도 Git Bash로 실행하고 중단 파일과 완료 표시를 확인한다.
  - `test_a_pre_bash_hook_that_starts_a_background_process_returns_at_once`
  - `test_an_observational_hook_that_starts_a_background_process_returns_at_once`
- **J17** `test_context_editor_preserves_posix_arguments`를 Windows 전용 모듈에서 공통 모듈
  `tests/test_tui_details.py`로 옮겼다. J17로 위치를 확인하고 Windows에서 실행했다.

### 추가 승인된 REQUEST-10 K1

```powershell
.\.venv\Scripts\python.exe -u ..\freehand-fix-request\repro-10\K01_cancel_after_daemon_start.py
```

J1~J17을 수정한 뒤 K1 수정에 앞서 원본으로 재현했다. 시간 초과 한 번과 취소 다섯 번 모두
`PermissionError [WinError 5]`가 났다. 수정 후 시간 초과는 `started`와 `[killed after 4s timeout]`을 반환했고
다섯 번 모두 `kill_group -> stopped`로 끝났다.

`runtime/winprocess.py`가 명령과 상주 서비스의 소속을 핸들로 재확인한다. 종료 중인 구성원에 잠시 대기하고
한 구성원의 접근 오류가 있어도 다음 구성원을 계속 처리한다. 최대 2초 동안 다시 조회한 뒤 확인되지 않으면
셸 핸들로 종료를 재시도하고 경고를 남긴다. 서비스 목록을 확인할 수 없을 때 전체 작업 그룹을 종료하지 않는다.

- `test_command_cleanup_preserves_responsive_service`에서 실제 Bash로 `mcp.start_daemon`을 호출했다.
  시간 초과와 취소 시 명령 그룹에서 서비스 외 구성원이 사라지고 남은 테스트 서비스가 응답하는 것을 확인했다.
- `test_command_cleanup_rechecks_after_inaccessible_member`가 첫 구성원 권한 오류 후 나머지 처리와 재시도를 검증한다.
- 세 검사를 별도로 두 번 반복해 각각 3개가 통과했다. 실서비스 인증 없이 로컬 응답과 테스트용 작업자를 썼다.

## 전체 검사

저장소 루트에서 Python 3.12로 실행했다. 각 묶음은 서로 겹치지 않는 다섯 조각으로 나눴다.
아래 `$i`는 1~5다. 코어는 서로 다른 임시 홈과 TEMP를 사용했다.
브라우저는 실제 Chrome의 헤드리스 모드로 실행했다. 브라우저 프로필은 검사용 하위 폴더에,
가짜 프로젝트는 상위 Git 저장소가 없는 별도 임시 폴더에 뒀다.

```powershell
$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = (Resolve-Path src).Path
$env:NO_COLOR = $null
.\.venv\Scripts\python.exe -m pytest -q --tb=short -p no:cacheprovider -rfEs --suite=core --shard $i/5
.\.venv\Scripts\python.exe -m pytest -q --tb=short -p no:cacheprovider -rfEs `
  --basetemp $case --suite=browser --shard $i/5 --require-browser
uv run --no-sync pyflakes src tests .github/scripts
uv run --no-project --python 3.9 python -I -c `
  "import sys;sys.path[:0]=['src/freehand/runtime'];import agent,providers,auth,shellenv,wsclient,calltrace,winprocess"
```

| 최종 전체 실행 | 파일 수 | 검사 수 | 통과 | 실패 | 생략 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 코어 | 119 | 2,347 | 2,327 | 0 | 20 |
| 실제 브라우저 | 45 | 452 | 451 | 0 | 1 |
| 합계 | 153 | 2,799 | 2,778 | 0 | 21 |

실행한 파일의 합집합은 153개다. 전체 155개 중 `test_fullscreen.py`, `test_terminal_startup_cleanup.py`는
POSIX 의사 터미널이 필요해 Windows에서 모듈 단위로 생략됐다. 각 조각에 반복 표시된 이 두 건은 표에 포함하지 않았다.
새로 생략한 검사는 0건이다. 기존 생략 사유는 다음과 같다.

- 코어 20건은 Unix 소켓 6건, termios 4건, shebang 실행 대역 3건, POSIX 실행기 3건,
  fcntl 1건, harbor 미설치 1건, 별도 Copilot 런타임 미지정 1건, 심볼릭 링크 권한 1건이다.
- 브라우저 1건은 다른 확장자를 가진 파일 심볼릭 링크를 만들 권한이 필요하다.
- 변경 전보다 fsmonitor 검사와 백그라운드 훅 2개를 더 실행했다. 재실행한 성공은 합산하지 않았다.

### 중간 실행과 변경 사항

- 첫 코어 검사 2,344건 중 2,320건 통과, 4건 실패, 20건 생략이었다.
  훅 입력 1 MB를 Bash에서 한 바이트씩 읽어 시간 초과가 났다. 별도 검사에서도 4.63초가 걸렸다.
  `/usr/bin/cat`으로 한 번에 읽도록 바꾸고 기존 3초 제한을 유지해 별도 검사에서 0.31초로 통과했다.
  `tests/test_gitflow.py`에서 Windows의 `/`는 로컬 경로 검사에서 403으로 거부됨을 확인하고
  목록에 없는 실제 로컬 폴더로 404 검사를 유지했다. 나머지는 모델 목록 모의 응답 대기 시간 초과와
  잘못된 Origin을 보내는 검사 중 WinError 10053이었다. 전자는 부하가 높을 때 개별 실행에서도 한 번 더 실패했다.
- 첫 브라우저 검사 452건 중 445건 통과, 6건 실패, 1건 생략이었다.
  저장소의 `build` 아래에 가짜 프로젝트를 둬 브랜치 선택 검사 4건에서 신뢰 루트가 바뀌었고
  프로젝트 없는 대화의 파일 자동 완성 1건도 시간 초과가 났다. 나머지 1건은 Windows에서
  `/no/such/folder`를 거절하는 메시지가 달라졌다. `tests/test_web_e2e_more.py`에서 임시 폴더 아래의
  없는 절대 경로로 같은 메시지를 검사한다. Chrome 설정까지 임시 홈으로 덮어쓴 시도는 다섯 조각 모두
  DevTools 포트를 열지 못해 초기 10건에서 중단했다. 당시 오류 9건과 실패 1건은 전체 실행에 합산하지 않았다.
- 제안 취소 검사 파일은 첫 개별 실행에서 21건 통과, 1건 실패였다. 저장에 100 ms 이상이 걸리면
  요청 시작 전에 만료되던 검사를 수정했다. 모의 요청 시작 후 만료를 발생시켜 취소와 지연 결과 폐기를
  모두 확인한다. 두 가지 조건 모두 재검사에서 통과했다.
- 두 번째 코어 검사 2,344건 중 2,323건 통과, 1건 실패, 20건 생략이었다. 이 실행은 K1 회귀 검사 추가 전
  시작했다. 다른 모의 모델 목록 검사 한 건이 12초 제한을 초과했다. 모델 조회 제한은 그대로 유지했다.
  최종 표는 K1 회귀 검사 세 건도 포함해 처음부터 다시 실행한 별도 결과다.
- 브라우저 전체 재검사는 K1 수정 전 시작했다. 브라우저 검사 목록 452건에는 추가나 변경이 없었다.
  K1은 이후 코어 전체와 내장 CLI에서 별도로 검사했다.

정적 검사와 Python 3.9 격리 import가 통과했다. `desktop/`에서 `python ../.github/scripts/npm_audit.py`,
`npm.cmd run test:build-deps`, `npm.cmd run test:updates`도 통과했다. 기존 허용 항목
`GHSA-c6wh-w8c3-cv3g` 외 미검토 권고는 없었고 업데이트 검사는 19건 모두 통과했다.

## 배포 및 설치 검증

Windows x64용으로 빌드했다. J3의 대용량 입력 보완과 K1을 반영해 내장 CLI를 새로 만들었다.
최종 패키징 직전 번들 안의 `shellenv.py`, `winprocess.py`와 소스의 SHA-256이 같은지 확인했다.

```powershell
npm.cmd --prefix desktop run bundle:cli
Push-Location desktop
.\node_modules\.bin\electron-builder.cmd --config scripts/builder-config.js --win --x64 --publish never
Pop-Location
```

압축 해제본과 설치본에서 `FREEHAND_TEST_CLI`를 각각 내장 CLI 경로로 지정했다.
`uv`로 이미 설치돼 있던 CLI도 같은 조건에서 검사했다.

```powershell
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp $case --tb=short tests/test_windows.py `
  -k "native_cli_through_conpty or cli_json_resume_and_export"
```

- 세 경로에서 각각 2건이 통과했다. 한글 작업 폴더, 실제 ConPTY 대화, 긴 명령, JSON 응답, 재개와
  HTML 내보내기를 확인했다. 세 CLI 모두 로컬 모의 응답으로 J3, J4, K1도 함께 검사했다.
  훅의 `/dev/stdin`으로 받은 JSON이 명령과 일치했고 fd 9를 쓰는 프로필 아래에서 7초 시간 초과가 전달됐다.
  시간 초과 후에도 상주 테스트 서비스가 응답했다.
- 앱 두 곳에서 시작 검사 결과 `page=true`, `ready=true`, `bridge=function`을 확인했다.
  한글 이름의 `FREEHAND_HOME`만 사용했고 격리한 프로필의 기본 `.freehand`는 생기지 않았다.
- 두 곳에서 내장 터미널을 시작하자마자 4회씩 닫고, 정상 기동 후 `in:A🍊B`와 줄바꿈의 바이트
  `696e3a41f09f8d8a420a`를 확인했다. `exit 7`은 종료 코드 7로 전달됐다. 백그라운드 셸의 지연 쓰기가
  실행되지 않았고 작업 폴더 이름을 바꿀 수 있었다.
- 검증한 설치 파일의 해시를 다시 대조하고 `/S /currentuser`로 기존 사용자 설치를 갱신했다.
  설치 종료 코드는 0이었다. 등록된 제품은 Freehand Local 0.1.5 하나이고 게시자는 Freehand Local Build,
  앱 ID는 `local.freehand.windows`다. 시작 메뉴와 바탕 화면의 바로 가기는 모두
  `%LOCALAPPDATA%\Programs\Freehand Local\Freehand Local.exe`를 가리킨다.
  사용자 데이터 경로와 그 바로 아래 항목 중 사라진 것은 0개였다. 사용자 데이터에 대한 일괄 삭제나 초기화는 하지 않았다.
- 압축 해제본과 설치 폴더의 3,564개 파일은 SHA-256이 모두 같았다. 설치본에만 제거 프로그램이 있었다.

사용자 CLI는 기존 `uv` 편집 가능 설치를 유지했다. 이 체크아웃의 변경을 바로 사용한다.
제거 명령은 `uv tool uninstall freehand-ai`다. 현재 셸에서 `freehand`를 이름으로 찾지 못해
`%USERPROFILE%\.local\bin\freehand.exe`를 직접 실행했다. 사용자 PATH와 영구 실행 정책은 바꾸지 않았다.

### 설치 파일과 정리

- 설치 파일 `desktop/dist/Freehand-Local-0.1.5-windows-x64.exe` 149.99 MiB
  SHA-256 `55e12734b1eaadd81c7e6d53e783c3c4c26da46b1d2a80f43f7b71c8bc7a3556`
- ZIP `desktop/dist/Freehand-Local-0.1.5-windows-x64.zip` 185.56 MiB
  SHA-256 `0a851352769ba91b734d4d8bd011c17a889470ae054ee1f092249a0a8a7c45e6`
- 두 해시는 `desktop/dist/SHA256SUMS.txt`에도 기록했다. ZIP 안의 3,563개 파일은 7-Zip 무결성 검사를 통과했다.
- 설치 폴더 448.79 MiB와 배포 폴더 335.56 MiB가 남았다. 이번 작업에서 만든 검증 폴더와 빌드 중간 파일
  약 3.34 GiB를 휴지통으로 보냈다. 휴지통은 비우지 않았다.
- 기존 `build/` 65.80 MiB, `.venv/` 83.82 MiB, `desktop/node_modules/` 439.70 MiB,
  `.pytest_cache/` 0.05 MiB는 유지했다. 이전부터 있던 TEMP의 앱 시험 폴더 4개 114.46 MiB,
  브라우저 프로필 495개 4,780.77 MiB, 공유 도구 캐시와 다른 검토자의 임시 파일은 정리하지 않았다.

## 확인 범위와 한계

- J1~J17과 추가 승인된 K1에 보류한 항목은 없다. 변경된 Windows 사용법은 `windows.ko.md`에 적었다.
  로그인 환경은 내보낸 변수만 보관한다. 셸 별칭은 이어지지 않는다. 프로필이 간접적으로 불러오는 파일만 바뀌면
  CLI 또는 로컬 서비스를 다시 시작해야 한다. 로그인 환경을 가져오는 제한은 15초다.
- Windows 기본 ConPTY로 대체되는 환경에서는 일부 이모지 입력에 같은 제한이 있을 수 있다.
  사용자 화면의 `0x800700e8`은 Windows 오류 232로 파이프가 닫히는 중이라는 뜻이다.
  명령에 표시된 `Temp\claude\…\review-terminal\runs\e3_new_exit`는 이번 실행 경로와 다르다.
  해당 외부 실험의 실패 원인을 확정하지 않았으며 해당 창이나 프로세스는 조작하지 않았다.
- 빌드 도중 선택 의존성 `aiohttp`, `asyncssh`와 OpenConsole의 두 `ext-ms-win-uiacore` DLL에 대한
  PyInstaller 경고가 있었다. 이 PC의 번들 터미널은 정상 동작했다. 다른 Windows 버전의 동작은 확인하지 않았다.
  로컬 빌드에 코드 서명을 하지 않았다. macOS와 Linux의 실제 실행, 실계정 인증, 유료 모델 사용과
  실제 사용자 클립보드 교체는 검사하지 않았다.
