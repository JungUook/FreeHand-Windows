# Windows에서 Ctrl+C로 중단한 명령의 종료 확인

`windows-native`의 `6dff796`을 기준으로 [11차 검토](windows-review-11.ko.md)의 첫 코어 실행에서
실패한 `tests/test_interactive.py::test_ctrl_c_during_a_command_kills_its_process_group`을 조사했다.
Windows 11 x64, Python 3.12, Git for Windows와 실제 Chrome을 사용했다.

최종 코드에서 코어와 Chrome을 동시에 돌렸을 때 Ctrl+C 관련 검사 세 건은 모두 통과했다.
그 밖의 세 건이 실패했고 같은 소스로 코어 전체를 다시 실행했을 때는 실패가 없었다.

## 원인과 재현

Windows에서 에이전트는 Bash와 자식 프로세스를 Windows 작업 개체(Job Object)로 관리한다.
첫 실패의 판정은 Ctrl+C를 처리하고도 Git Bash의 `ps -p`가 셸을 찾았다는 것이었다.
당시 로그에는 그 순간의 호출 위치와 작업 개체의 구성원이 없다. 이번에 같은 증상이 생기는 경로를
실제 프로세스로 재현했지만, 과거 실패가 정확히 어느 줄에서 시작됐는지는 소급해서 확정할 수 없다.

1. 기존 코드는 실행 중인 프로세스를 `self._proc`에 등록하고 취소 여부를 확인한 **뒤에**
   `KeyboardInterrupt`를 처리하기 시작했다. 등록 직후 중단되면 그룹 종료와 `self._proc` 해제를 모두 놓쳤다.
2. 그보다 이른 Windows 실행 단계에서도 자식 프로세스를 재개한 뒤에야 작업 개체를 닫는 처리를 연결했다.
   이 연결 도중 중단시키자 실제로 생성된 시험 프로세스가 계속 실행됐다.
3. 원래 테스트의 1.5초 타이머는 셸이 시작했는지 확인하지 않았다. 부하가 높은 환경에서는 셸이 PID 파일을
   열기 전이나, 파일을 열고 아직 번호를 쓰지 못한 시점에 중단시킬 수 있었다.

### 수정 전 병렬 실행

- 격리된 홈과 임시 폴더를 사용해 실제 테스트를 여러 pytest 프로세스에서 병렬 실행했다.
  최초 5회와 추가 5개 프로세스 × 24회는 각각 5회, 120회 모두 통과했다.
- 이때 부하를 주기 위한 Chrome 보조 검사의 첫 실행은 Windows 사용자 프로필과 AppData까지 임시 경로로
  바꿨다. Chrome이 `DevToolsActivePort`를 만들지 않아 47건 중 1건 실패, 46건 준비 오류가 났다.
  이후 Chrome에는 별도 브라우저 데이터 폴더와 TEMP를 지정하고 Windows 사용자 프로필 변수는 유지했다.
- 두 번째 부하 시험은 Ctrl+C 검사 2개 프로세스 × 45회, 런타임·Windows 관련 코어 검사 3개 조각,
  Chrome 검사 5개 조각을 동시에 실행했다. Ctrl+C 검사 90건 중 86건이 통과했고 PID 파일이 없던 3건과
  비어 있던 1건이 실패했다. 이 90회는 모두 종료 직후 작업 개체가 비었다.
  함께 실행한 코어 부분 검사는 142건 통과, 1건 생략이었고 Chrome 부분 검사는 59건이 통과했다.
- 이어서 대기 단계 직전의 짧은 구간을 분리했다. 실행 추적기로 `Agent.tool_bash`가 실제 프로세스를
  `self._proc`에 저장한 직후 메인 스레드만 1.6초 지연시켰다. 기존 테스트의 타이머, 실행 명령,
  `ps` 조회와 성공 조건은 그대로 뒀다. 5개 프로세스에서 두 번씩 돌리자 **10회 모두**
  원래와 같은 `assert not alive`에서 실패했다.
- 매번 `ps`에 나온 Bash의 실제 Windows PID가 원래 작업 개체의 구성원 목록에 있었다. 예를 들어 한 번은
  MSYS PID 4357, Windows PID 26320이었고 해당 그룹에 4개 프로세스가 남았다.
  이 10회 모두 검사가 끝난 직후 시험용 작업 개체만 종료하고 구성원이 0개임을 확인했다.
- 등록 시점에 중단하는 새 회귀 검사도 수정 전 `agent._proc`에 실행 중인 프로세스가 남아 실패했다.
  별도 실행 시험에서는 종료 처리 연결 시점에 중단했을 때도 프로세스 1개가 남는 것을 확인하고 정리했다.

## 수정과 회귀 검사

- `src/freehand/runtime/agent.py`의 `Agent.tool_bash`가 셸 시작, 실행 중인 명령 등록, 취소 확인과
  대기까지 하나의 예외 처리 범위로 묶는다. 중단 시 이미 받아 둔 그룹을 종료하고 루트 프로세스의 종료를
  기다린 후 예외를 다시 전달한다. 등록한 프로세스는 `finally`에서 해제한다.
  시간 초과 시에는 기존 시간 초과 결과를 반환한다.
- `src/freehand/runtime/winprocess.py`는 일시 정지 상태에서 작업 개체 두 개의 정리 절차를 등록한 뒤
  명령을 재개한다. 등록이나 재개 중 예외가 발생하면 핸들을 닫고 프로세스 종료를 확인한다.
  `ExitStack`을 사용해 예외 처리와 최종 정리가 같은 핸들을 두 번 닫지 않게 했다.
- `tests/test_windows_review.py`에 회귀 검사 두 개를 추가했다.
  - `test_ctrl_c_at_command_registration_stops_the_whole_job`은 실제 자식이 시작된 후 등록 중
    중단시켜 에이전트 참조, 프로세스 종료와 작업 개체가 비었는지를 확인한다.
  - `test_ctrl_c_while_attaching_job_cleanup_leaves_no_command`는 정리 콜백을 연결할 때
    중단이 발생해도 생성된 프로세스가 종료됐는지 확인한다.
- `tests/test_interactive.py`의 기존 Ctrl+C 검사는 Windows에서만 자식의 시작 신호를 기다려
  메인 스레드를 중단하도록 바꿨다. 기존 0.2초 후 Bash 종료 확인을 유지하고, 자식 PID와 전체 작업 개체,
  종료 코드와 에이전트의 등록 해제도 확인한다. POSIX 검사의 명령과 SIGINT 타이머는 그대로다.

등록 구간 수정 직후 **기존 테스트를 편집하기 전**에 같은 지연 조건으로 재실행했다.
10건이 모두 통과했고 매번 작업 개체가 비었으며 `ps`가 Bash를 찾지 못했다.
실행 단계에서 정리 콜백 연결을 중단한 별도 시험에서도 수정 후 남은 프로세스가 없었다.

최종 코드에서는 `git show`로 꺼낸 `6dff796`의 `tests/test_interactive.py`와 `tests/conftest.py`를
임시 폴더에 두고 원본과 바이트 단위로 일치하는지 검사했다. 같은 시점에 지연을 넣은 원본은
5개 프로세스 × 2회 모두 통과했다. 각 회차마다 종료 직전 4개였던 Windows 작업 개체 구성원이
종료 후 0개가 됐다. 보강한 테스트는 지연 없이 5개 프로세스 × 24회 실행해 120건 모두 통과했다.
종료 직전 구성원 수는 4개 또는 5개였고 전부 종료됐다. 이 두 묶음의 수치는 전체 통과 수에 더하지 않았다.

아래 명령으로 관련 검사 세 건도 따로 실행해 모두 통과했다. 등록 시점의 중단은 새 회귀 검사 안에서 발생시킨다.

```powershell
.\.venv\Scripts\python.exe -m pytest -q --tb=short -p no:cacheprovider `
  tests/test_interactive.py::test_ctrl_c_during_a_command_kills_its_process_group `
  tests/test_windows_review.py::test_ctrl_c_at_command_registration_stops_the_whole_job `
  tests/test_windows_review.py::test_ctrl_c_while_attaching_job_cleanup_leaves_no_command
```

## 원본 재현 스크립트

Ctrl+C 전용 외부 재현 스크립트는 없어 기존 실패 테스트와 위의 동시 실행 조건으로 재현했다.
저장소 루트에서 격리한 임시 홈을 사용해 아래 원본을 수정 전후에 그대로 실행했다.

```powershell
$env:PYTHONUTF8 = '1'
.\.venv\Scripts\python.exe -u ..\freehand-fix-request\repro_checks.py
```

수정 전 실패 0건, A5는 144 ms와 51 ms였다. 다음은 최종 코드의 전체 출력이다.

```text
[OK  ] A1 긴 명령: 8,000~31,000자 명령이 모두 온전히 실행됨
[OK  ] A2 역슬래시: 모든 명령이 스크립트 파일로 실행한 결과와 같음
[SKIP] A3 python3 간접 호출: python3이 Store 스텁이 아님: <repo>/src/freehand/runtime/bin/python3
[OK  ] A4 환경 설명: bash에서 그대로 쓸 수 있는 정보
[INFO] A5 명령당 시작 비용: 포트 경로(bash -lc) 176ms, bash -c 53ms
[OK  ] A6 터미널 한글: '가' 60,001개 출력 중 깨짐 문자(U+FFFD) 0개
[OK  ] B1 소켓 accept: recv -> b'hello\n'
[OK  ] B2 파일 잠금: POSIX flock과 같은 동작
[OK  ] B3 저장 재시도: 2.0초 뒤 저장됨
[OK  ] B4 inherit: core: Windows 기본 변수가 유지됨

FAIL 0건: 없음
```

A3은 Freehand의 대체 스크립트가 먼저 탐색돼 원본이 자체 생략했다.
기존 `test_indirect_python3_even_when_a_store_alias_is_first`에서 Store 별칭 우선 조건을 검사했다.

## 최종 코드 전체 검사

```powershell
$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = (Resolve-Path src).Path
$env:NO_COLOR = $null
.\.venv\Scripts\python.exe -m pytest -q --tb=short -p no:cacheprovider -rfEs --suite=core --shard $i/5
.\.venv\Scripts\python.exe -m pytest -q --tb=short -p no:cacheprovider -rfEs `
  --basetemp $case --suite=browser --shard $i/5 --require-browser
```

두 묶음 모두 `$i`는 1~5다. Chrome 다섯 조각을 시작하고 약 44초 뒤 코어 다섯 조각을 시작해 겹쳐 돌렸다.
코어는 프로세스마다 독립된 홈과 TEMP를 사용했다. Chrome은 조각별 TEMP와 전용 임시 폴더 `$case`,
검사별 브라우저 프로필을 사용했다. 위의 진단과 반복 실행 결과는 여기 더하지 않았다.

| 최종 소스 기준 | 파일 수 | 검사 수 | 통과 | 실패 | 생략 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 동시 실행 중 코어 | 119 | 2,355 | 2,332 | 3 | 20 |
| 동시 실행 중 Chrome | 46 | 453 | 452 | 0 | 1 |
| 동시 실행 합계 | 153 | 2,808 | 2,784 | 3 | 21 |
| Chrome 종료 후 코어 전체 재실행 | 119 | 2,355 | 2,335 | 0 | 20 |

코어와 Chrome에 모두 포함된 파일은 합계에서 한 번만 셌다. 전체 155개 중 `test_fullscreen.py`와
`test_terminal_startup_cleanup.py`는 POSIX 의사 터미널이 필요해 모듈 단위로 실행되지 않았다.
각 조각에서 중복 보고된 두 모듈은 개별 검사 생략 수에 더하지 않았다.

### 동시 실행에서 실패한 세 검사

1. `tests/test_model_discovery.py`의
   `test_api_and_cli_use_settings_safe_errors[404-unsupported-manually-anthropic]`
2. 같은 파일의 `test_cli_times_out_without_retrying_a_silent_service[anthropic]`
3. `tests/test_tui_fixes.py`의 `test_a_picker_open_during_a_turn_is_drawn_again_as_the_log_grows`

앞의 두 건에서 별도로 실행한 `python -m freehand models`가 테스트의 12초 제한을 넘었다.
세 번째는 테마 선택창의 다시 그리기 호출을 기록한 목록이 비어 있었다. 검사는 선택창이 목록에 등록될
때까지 기다린다. 등록과 실행 시작 사이에 시간차가 있을 수 있고, 다시 그리기는 실행 중인 창에만 요청한다.
실패 순간의 실행 상태는 기록되지 않아 이 시간차가 직접 원인이었는지는 확정할 수 없다.

세 건 모두 Chrome을 종료한 뒤 동일한 소스와 명령으로 코어 전체를 다시 실행했을 때 통과했다.
동시 실행과 단독 실행의 부하 차이는 있었지만 두 CLI 지연의 세부 원인까지 확인하지는 못했다. 세 검사의 코드와 제한 시간은 바꾸지 않았다.

새로 생략한 검사는 0건이다. 생략 사유는 다음과 같다.

- 코어 20건은 Unix 소켓 6건, termios 4건, shebang 대역 실행 3건, POSIX 실행기 3건, fcntl 1건,
  선택 패키지 harbor 미설치 1건, 별도 Copilot 런타임 미지정 1건, 심볼릭 링크 권한 1건이다.
- 브라우저 1건은 확장자가 다른 파일 심볼릭 링크를 만드는 Windows 권한이 필요하다.

```powershell
uv run --no-sync pyflakes src tests .github/scripts
uv run --no-project --python 3.9 python -I -c `
  "import sys;sys.path[:0]=['src/freehand/runtime'];import agent,providers,auth,shellenv,wsclient,calltrace,winprocess"
```

두 명령 모두 종료 코드 0이었다.

## 범위와 한계

- 사용자 요청에 따라 소스와 검사만 변경했다. 데스크톱 패키지를 다시 만들거나 설치본을 교체하지 않았다.
  기존 앱은 이전 내장 CLI를 계속 사용한다. 이 체크아웃을 참조하는 편집 가능 설치의 CLI에는 변경이 반영된다.
- 실제 외부 모델이나 사용자 계정 인증을 사용하지 않았다. Windows에서 검증했고 macOS와 Linux에서는 실행하지 않았다.
- 이번 작업에서 만든 보조 스크립트, 검사 로그, 임시 홈과 Chrome 프로필만 정리했다.
