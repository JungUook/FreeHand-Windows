# Windows 11차 검토 결과

기준은 `windows-native` 브랜치의 `402629a`이다. Windows 11 x64, Python 3.12, Git for Windows에서
REQUEST-11의 L1과 L2를 재현한 뒤 수정했다. 사용자가 별도 승인한 관리자 권한 시험과 새 파일 잠김 방지,
전체 검사에서 발견한 Git Bash 훅 경로 수정도 포함했다.
실제 사용자 설정과 기존 파일의 접근 권한은 변경하지 않았다.

## 재현 방법

수정 전후에 저장소 루트에서 다음 원본 스크립트를 그대로 실행했다. 두 L 스크립트의 SHA-256도 전후 동일했다.
L1·L2는 스크립트가 직접 만든 소유자 전용 임시 폴더에서 실행했다. 두 스크립트 모두 결함이 있어도 종료 코드가 0이므로
실제 표지 파일, 훅의 반환값, 경고와 진단 출력을 비교했다. `repro_checks.py`에는 별도의 비공개 임시 홈을 지정했다.

```powershell
$env:PYTHONUTF8 = '1'
.\.venv\Scripts\python.exe ..\freehand-fix-request\repro-11\L01_hook_runs_project_node.py
.\.venv\Scripts\python.exe ..\freehand-fix-request\repro-11\L02_shared_config_drops_policy_silently.py
.\.venv\Scripts\python.exe -u ..\freehand-fix-request\repro_checks.py
```

| 확인 항목 | 수정 전 | 수정 후 |
| --- | --- | --- |
| L1 프로젝트의 `node.cmd` 실행 | True | False |
| L2 `pre_bash` 거부 | `None` | `could not load pre_bash hooks. Check config.json and its permissions.` |
| L2 CLI 표준 오류 | 경고 없음 | `config.json` 공유 쓰기 경고와 차단 안내 |
| L2 `doctor` | 홈만 비공개로 표시 | 홈은 비공개, `config.json`은 공유 ACL로 각각 표시 |
| 관리자 실행 후 같은 계정의 일반 권한 읽기 | 두 파일 모두 접근 거부 | 두 파일 모두 원문과 일치 |

### repro_checks.py 전체 출력

수정 전 실패는 0건이었고 A5 측정값은 203 ms와 51 ms였다. 수정 후 전체 검사와 병행했을 때는
실패 0건, A5는 601 ms와 287 ms였다. 다른 검사가 끝난 뒤 최종 코드로 실행한 전체 출력은 아래와 같다.

```text
[OK  ] A1 긴 명령: 8,000~31,000자 명령이 모두 온전히 실행됨
[OK  ] A2 역슬래시: 모든 명령이 스크립트 파일로 실행한 결과와 같음
[SKIP] A3 python3 간접 호출: python3이 Store 스텁이 아님: <repo>/src/freehand/runtime/bin/python3
[OK  ] A4 환경 설명: bash에서 그대로 쓸 수 있는 정보
[INFO] A5 명령당 시작 비용: 포트 경로(bash -lc) 148ms, bash -c 46ms
[OK  ] A6 터미널 한글: '가' 60,001개 출력 중 깨짐 문자(U+FFFD) 0개
[OK  ] B1 소켓 accept: recv -> b'hello\n'
[OK  ] B2 파일 잠금: POSIX flock과 같은 동작
[OK  ] B3 저장 재시도: 2.0초 뒤 저장됨
[OK  ] B4 inherit: core: Windows 기본 변수가 유지됨

FAIL 0건: 없음
```

A3은 Freehand의 `python3` 대체 스크립트가 Store 별칭보다 먼저 탐색돼 원본이 자체 생략했다.
기존 회귀 검사 `test_indirect_python3_even_when_a_store_alias_is_first`에서 Store 별칭 우선 조건도 다룬다.
A5의 로그인 셸 표기는 원본 출력 문구다.

## 수정 내용과 회귀 검사

### L1 네이티브 훅의 npm 실행기

`src/freehand/hooks.py`에서 Windows 네이티브 훅에 기존 `windows_tools.helper_env()`를 전달한다.
작업 폴더와 원래 환경을 유지하면서 `cmd.exe`가 실행 파일을 현재 폴더에서 자동으로 찾지 않도록 한다.
일반 Bash 명령과 부모의 환경은 그대로 둔다. 사용자가 명시적으로 설정한 PATH를 변경하지 않는다.

`tests/test_windows_review.py`의 `test_native_hook_uses_path_node_and_keeps_project_cwd`를
`pre_bash`와 `on_session_start` 두 경우에 실행했다. 프로젝트의 대역이 호출되지 않으면서 PATH에 둔 대역이
프로젝트 안에 파일을 작성하고 전달받은 환경값도 보존하는지 검사한다.

### L2 공유 설정 파일 경고와 명령 차단

- `src/freehand/runtime/auth.py`에 홈과 설정 파일의 쓰기 권한 확인을 모았다. ACL 조회가 일시적으로
  실패하면 재시도한다. 처음부터 없는 설정 파일은 문제가 없고, 이미 읽은 설정의 권한을 확인할 수 없으면
  신뢰하지 않는다. CLI는 시작할 때 표준 오류로 경고한다. 웹과 앱은 기존 `/api/settings`의
  `home_warning`과 공통 시작 화면을 통해 같은 경고를 표시한다.
- `src/freehand/session.py`는 다른 일반 계정이 쓸 수 있는 홈 또는 설정의 훅, 신뢰 기록, MCP 서버를
  제외한다. 이때 `pre_bash` 정책이 있으면 해당 훅을 실행하지 않고 명령을 거부한다.
  관찰용 훅만 있는 경우에는 공유 쓰기 권한만으로 무관한 명령을 막지 않는다.
  설정 파일에서 이미 삭제된 정책은 감지할 수 없으므로, 경고가 뜨면 파일 내용과 쓰기 권한을 함께 확인해야 한다.
- `src/freehand/cli.py`의 `doctor`가 홈과 `config.json`의 권한을 구분해 보여 준다.
  진단의 비공개 여부는 읽기 권한도 고려한다. 정책 설정을 제외할 때는 다른 일반 계정의 쓰기 가능 여부를 본다.
- `docs/windows.ko.md`에 경고의 의미와 권한 확인 방법을 추가했다.

`tests/test_windows_review.py`에서 다음을 검사했다.

- `test_shared_config_warns_and_blocks_policy_without_running_it`에서 훅 미실행, 정책 차단, CLI와
  설정 API 경고, 진단 및 비공개 설정 교체 후 정책 재개를 확인한다.
- `test_shared_config_without_policy_does_not_block_unrelated_commands`에서 관찰용 훅과 파일 부재를 확인한다.
- `test_shared_config_is_visible_at_web_startup`은 실제 Chrome에서 표시된 경고를 읽는다.
- 기존 `test_shared_home_blocks_hooks_and_trust`는 공유 홈의 정책이 있을 때 명령도 거절하는지 확인하도록 강화했다.

추가로 `repro-9/J12_settings_read_race.py` 원본을 실행했다. 설정 교체와 겹친 정책 조회 5,157회 중 누락은 0회였다.

### 관리자 실행 후 잠김

사용자 승인 후 별도 비공개 폴더에서 관리자 권한으로 예제 `config.json`과 세션 폴더 안의 `session.json`을 만들었다.
실제 앱이나 실제 사용자 홈을 관리자 권한으로 열지 않았다. 일반 권한에서 두 파일의 접근 거부가 확인되어
사용자에게 수정과 재시험 승인을 추가로 받았다.

같은 계정인지 SID로 검사하고, `402629a`과 수정판의 파일 생성 함수를 같은 관리자 프로세스에서 각각 실행했다.
일반 권한에서 구버전의 두 파일은 읽기가 거부됐다. 수정판의 두 파일은 소유자가 여전히 Administrators였지만
내용 `{}`를 그대로 읽었다. 시험 파일은 제거했다.

- `src/freehand/runtime/filelock.py`가 새 비공개 파일과 폴더의 보호된 ACL에 프로세스 사용자 SID를
  직접 추가한다. 기존 소유자 권한, SYSTEM과 로컬 관리자 권한도 유지한다.
- `desktop/recovery.js`도 새 초안 복구 파일에 같은 계정의 접근 권한을 부여한다.
- `tests/test_windows_review.py`의 `test_private_output_grants_the_signed_in_user_explicitly`를 추가했다.
  `tests/test_windows.py`의 `test_private_home_acl`과 `tests/desktop_recovery.js`도 현재 사용자 SID를
  명시적으로 확인한다. 초안 복구 파일은 일반 권한에서 ACL을 검사했다.

### Git Bash 로그인 환경을 재사용할 때의 훅 경로

첫 전체 검사에서 `tests/test_windows.py::test_hook_body_and_refusal_survive_login`이 실패했다.
임시 폴더 안의 홈이 로그인 셸에서는 `/tmp/…`로 표시되지만, 새 셸에서는 `/tmp`가 다른 Windows 폴더로
연결될 수 있었다. 같은 검사를 추가로 5번 실행해 3번 실패했다. 사용자 승인 후 이 문제도 수정했다.

- `src/freehand/runtime/shellenv.py`에서 로그인 시 내보낸 `HOME`, `TEMP`, `TMP`를
  해당 셸의 `cygpath`로 Windows 절대 경로로 변환한 뒤 보관한다. 로그인 프로필의 경로 변경도 반영한다.
- `tests/test_windows_review.py::test_cached_login_retains_native_temp_for_home_relative_hooks`는
  공백이 든 임시 폴더 아래에 홈을 지정하고 `~/check.sh`를 두 번 실행한다. 로그인 한 번, 표준 입력 JSON
  두 건과 두 번의 거부 사유를 확인한다. 기존 검사와 함께 다섯 차례 반복해 매번 둘 다 통과했다.
- 네 개의 다른 임시 홈을 사용한 별도 시험에서도 네 번 모두 올바른 훅이 실행됐다.
  `repro-9`의 J01~J04 원본으로 로그인 시간, 홈 선택, `/dev/stdin`과 파일 디스크립터 9번을 다시 확인했다.
  J02는 `netHome` 프로필을 읽었고 J03은 JSON만 받았다. J04는 본문 출력과 파일 생성, 종료 코드 3을 보존했다.

## 전체 테스트

```powershell
$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = (Resolve-Path src).Path
$env:NO_COLOR = $null
.\.venv\Scripts\python.exe -m pytest -q --tb=short -p no:cacheprovider -rfEs --suite=core --shard $i/5
.\.venv\Scripts\python.exe -m pytest -q --tb=short -p no:cacheprovider -rfEs `
  --basetemp $case --suite=browser --shard $i/5 --require-browser
```

두 묶음 모두 `$i`는 1~5다. 각 코어 조각은 별도 임시 홈과 설정, TEMP를 썼다.
브라우저는 분리한 Chrome 프로필로 실행했고 `$case`는 저장소 밖의 전용 임시 폴더다.

첫 실행은 L1·L2와 관리자 권한 수정을 반영한 상태였다. 코어 2,352건 중 2,330건이 통과했고 2건이 실패했다.
나머지 20건은 생략했다. 같은 시점에 Chrome 전체 453건을 실행했다. 아래 표는 추가 훅 경로 수정과 회귀 검사
추가 후 다시 실행한 **코어 전체**와 **앞서 실행한 Chrome 전체**를 구분해 집계했다.
최종 코드로는 실제 Chrome 시작 경고 검사를 포함한 관련 검사 15건도 별도로 모두 통과했다.
해당 15건과 단독 재실행, 설치본 검사는 표에 더하지 않았다.

첫 코어 실패 중 훅 경로 문제는 위와 같이 수정했다. 다른 한 건은
`tests/test_interactive.py::test_ctrl_c_during_a_command_kills_its_process_group`이었다.
중단 0.2초 뒤 Git Bash의 `ps`가 해당 PID를 찾았다. 단독 실행 3회는 모두 통과했다.
코어 전체 재실행에서도 통과했으나 첫 실패 원인은 확인하지 못했다. 기존 검사와 프로세스 종료 코드는 변경하지 않았다.

| Windows 검사 | 파일 수 | 검사 수 | 통과 | 실패 | 생략 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 코어 | 119 | 2,353 | 2,333 | 0 | 20 |
| Chrome | 46 | 453 | 452 | 0 | 1 |
| 합계 | 153 | 2,806 | 2,785 | 0 | 21 |

파일 합계는 중복을 제외했다. 155개 파일 중 `test_fullscreen.py`와 `test_terminal_startup_cleanup.py`는
POSIX 의사 터미널이 필요해 모듈 단위로 실행되지 않았다. 조각마다 중복 출력된 이 두 모듈은 표에 더하지 않았다.

새로 생략한 검사는 0건이다. 생략 사유는 다음과 같다.

- 코어 20건은 Unix 소켓 6건, termios 4건, shebang 대역 실행 3건, POSIX 실행기 3건, fcntl 1건,
  선택 패키지 harbor 미설치 1건, 별도 Copilot 런타임 미지정 1건, 심볼릭 링크 권한 1건이다.
- 브라우저 1건은 확장자가 다른 파일 심볼릭 링크를 만드는 Windows 권한이 필요하다.

### 별도 검사

```powershell
uv run --no-sync pyflakes src tests .github/scripts
uv run --no-project --python 3.9 python -I -c `
  "import sys;sys.path[:0]=['src/freehand/runtime'];import agent,providers,auth,shellenv,wsclient,calltrace,winprocess"
Push-Location desktop
..\.venv\Scripts\python.exe ..\.github\scripts\npm_audit.py
npm.cmd run test:build-deps
npm.cmd run test:updates
Pop-Location
```

정적 검사와 Python 3.9 표준 라이브러리 격리 import가 통과했다. npm 감사에서 기존 허용 항목
`GHSA-c6wh-w8c3-cv3g` 외에 미검토 권고는 없었다. 빌드 의존성 검사와 업데이트 검사 19건도 통과했다.
회귀 검사 위주로 먼저 돌린 13건은 전체 통과 수에 더하지 않았다.

## 빌드와 설치

```powershell
npm.cmd --prefix desktop run dist -- --win --x64 --publish never
```

- 빌드한 앱의 내장 CLI에 들어간 `cli.py`, `hooks.py`, `session.py`, `runtime/auth.py`,
  `runtime/filelock.py`, `runtime/shellenv.py`가 작업 소스와 바이트 단위로 일치했다. `app.asar`의 `recovery.js`도 일치했다.
- 기존 사용자 CLI, 압축 해제본 CLI와 설치된 CLI에서 로컬 모의 응답으로 L1·L2와 훅 경로를 확인했다.
  정상 설정에서 PATH의 실행기, 로그인 프로필을 읽는 `~/check.sh`와 본문 명령이 실행됐다.
  설정 파일에만 Users 그룹의 수정 권한을 추가하자 CLI 경고와 정책 거부 사유가 전달됐고
  명령이 만들려던 파일은 생기지 않았다.
  `doctor`는 `config.json`의 공유 권한을 표시하고 1로 끝났다.
- 압축 해제본과 사용자 설치본에서 각각 `FREEHAND_DESKTOP_SMOKE=1`로 앱을 시작했다.
  한글 이름의 `FREEHAND_HOME`을 사용했으며 격리한 일반 프로필에 기본 `.freehand`가 생기지 않았다.
  두 화면에서 입력창 위의 경고를 확인했다. 매번 `page=true`, `ready=true`, `bridge=function`이었다.
- 다음 명령은 두 곳에서 각각 해당 내장 CLI를 `FREEHAND_TEST_CLI`로 지정해 실행했다.
  두 곳 모두 실제 ConPTY 대화, JSON 출력, 한글 경로, 재개와 HTML 내보내기 검사 2건이 통과했다.

```powershell
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp $case --tb=short tests/test_windows.py `
  -k "native_cli_through_conpty or cli_json_resume_and_export"
```

- 사용자 승인 후 설치 파일의 SHA-256을 다시 확인하고 `/S /currentuser`로 설치했다.
  설치 종료 코드는 0이고 기존 사용자 데이터 경로와 바로 아래 항목 중 사라진 것은 없었다.
  제품은 Freehand Local 0.1.5, 게시자는 Freehand Local Build, 앱 ID는 `local.freehand.windows`다.
  시작 메뉴와 바탕 화면의 바로 가기는 모두 같은 설치본을 가리킨다.
  압축 해제본과 설치본의 3,564개 파일이 SHA-256으로 일치했다. 설치본에만 제거 프로그램이 있었다.
- PyInstaller는 선택 의존성 `aiohttp`와 `asyncssh`, OpenConsole의 두 `ext-ms-win-uiacore` DLL에 대해 경고했다.
  이 PC에서 앱과 내장 CLI가 정상 실행됐으며 다른 Windows 버전에서는 확인하지 않았다.

### 배포 파일

- `desktop/dist/Freehand-Local-0.1.5-windows-x64.exe` 150.00 MiB
  SHA-256 `6e29e302ff7d276c3cd9d9e1f6b5d599e495e620cd138758f035396c5ba53103`
- `desktop/dist/Freehand-Local-0.1.5-windows-x64.zip` 185.56 MiB
  SHA-256 `1a85d93a29232911bc5c1de7e891880a45e684737ac30941000d0173dfc15ced`
- `desktop/dist/SHA256SUMS.txt`에 해시를 기록했다. ZIP 무결성 검사와 내부 파일 3,563개의 SHA-256 대조에
  모두 통과했다. 압축 해제본에만 설치용 `resources/elevate.exe`가 있었다.

### 정리

이번 검사에서 만든 임시 폴더, Chrome 프로필과 재생성 가능한 빌드 중간 파일
약 1.58 GiB를 휴지통으로 보냈다. 첫 관리자 시험의 2바이트 준비 표지는 휴지통 이동이 거절돼
해당 임시 파일만 직접 삭제했다. 기존 사용자 데이터, 다른 작업의 임시 폴더, 공용 도구 캐시는 유지했다.

## 범위와 한계

- L1·L2와 추가 승인된 새 파일 권한 및 Git Bash 훅 경로 수정이 이번 범위다. 이전에 만든 파일과 폴더의 권한은 일괄 변경하지 않았다.
  이미 읽을 수 없게 된 과거 파일은 이 변경만으로 복구되지 않는다.
- 요청서에서 참고로만 구분한 편집기 환경 변수와 공유 홈의 다른 설정값은 변경하지 않았다.
  모든 설정이 신뢰할 수 있는지까지 검증한 것은 아니다.
- 사용자 PATH, 영구 실행 정책, 실계정 설정과 클립보드는 변경하지 않았다.
  실제 외부 계정 인증과 유료 모델 호출, macOS·Linux 실행 검증, Windows 코드 서명은 하지 않았다.
- 기존 사용자 CLI는 이 체크아웃을 참조하는 `uv` 편집 가능 설치다. `%USERPROFILE%\.local\bin\freehand.exe`로
  직접 확인했다. 제거 명령은 `uv tool uninstall freehand-ai`다. 앱은 자체 CLI를 쓴다.
