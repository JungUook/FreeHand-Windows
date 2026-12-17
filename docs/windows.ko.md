# Freehand 0.1.5 Windows 사용 안내

이 브랜치는 Windows 11 x64에서 빌드하고 검증한 로컬 포트입니다. 이 빌드는 Microsoft의 공식 배포판이 아닙니다.
CLI, 브라우저, 데스크톱은 Windows에서 직접 실행됩니다. WSL 없이 사용할 수 있으며 명령 실행에는 Git for Windows의 Bash가 필요합니다.

> Freehand는 명령마다 승인을 받지 않고 현재 계정 권한으로 파일과 네트워크에 접근합니다.
> 신뢰할 수 있는 작업 폴더에서 일반 사용자로 실행하세요. 출처가 불확실한 프로젝트는 별도의 VM에서 여세요.
> [보안 모델](security.md)에서 세션 기록과 환경 변수 처리 방식을 확인할 수 있습니다.

## 데스크톱으로 시작하기

Git for Windows가 설치된 PC에서 다음 중 한 가지 방법으로 시작하세요.

- 빌드 직후에는 `desktop\dist\win-unpacked\Freehand Local.exe`를 바로 실행합니다. 같은 폴더의 파일도 모두 필요합니다.
- 설치하려면 `desktop\dist\Freehand-Local-0.1.5-windows-x64.exe`를 실행합니다. 로컬 빌드라서 게시자 서명이 없습니다.
- 다른 폴더로 옮길 때는 `desktop\dist\Freehand-Local-0.1.5-windows-x64.zip`을 모두 풀고 `Freehand Local.exe`를 실행합니다.

앱에는 전용 Python 런타임과 CLI가 들어 있습니다. 처음 열면 사용할 서비스에 로그인하고 작업 폴더를 선택하세요.
모델이 호출하는 Python, Node.js 등 개발 도구는 프로젝트에 맞게 별도로 설치해야 합니다.

## PowerShell에서 시작하기

CLI를 설치한 뒤 새 PowerShell에서 원하는 프로젝트 폴더로 이동하세요.

```powershell
freehand login
freehand
```

기본 로그인은 ChatGPT 계정을 사용합니다. API 키를 쓰려면 `freehand login openai` 또는
`freehand login anthropic`을 실행합니다. Anthropic으로 시작하려면 `freehand --provider anthropic`을 사용하세요.
키는 로그인 프롬프트에 입력하세요.

| 명령 | 용도 |
| --- | --- |
| `freehand -c` | 현재 폴더의 마지막 대화 이어가기 |
| `freehand web` | 브라우저에서 작업 공간 열기. PowerShell에서 Ctrl+C로 종료 |
| `freehand doctor` | 설정과 도구 확인. 로그인 전에는 자격 증명 누락이 표시됨 |
| `freehand --help` | 지원되는 명령과 옵션 보기 |

세 인터페이스가 기본적으로 `%USERPROFILE%\.freehand`의 설정, 인증 정보, 세션을 공유합니다.
별도 프로필을 사용하려면 앱을 완전히 종료하고 `$env:FREEHAND_HOME`을 다른 절대 경로로 지정한 뒤 같은 셸에서 실행하세요.
인증 파일이나 웹 서버가 출력하는 접속 주소는 공유하지 마세요.
다른 사용자와 공유하는 폴더를 홈으로 지정하면 세션 기록 등에 접근할 수 있으므로 개인 폴더를 사용하세요.
`freehand doctor`로 홈과 인증 파일의 권한을 확인할 수 있습니다. 기존 폴더의 공유 설정은 자동으로 바뀌지 않습니다.

## GPT 추론 설정

**Settings → Models → 연결 선택 → Thinking**에서 새 대화의 기본값을 정합니다.
대화창에서는 입력란 옆 모델 이름을 눌러 모델과 추론 강도를 고릅니다.
지원 모델에서는 **Extra high**(`xhigh`)와 **Max**(`max`)를 선택할 수 있습니다.

**ChatGPT 로그인**을 사용하면 지원 모델에서 다음 두 모드 중 하나를 선택할 수 있습니다.
자동 인증이 ChatGPT 로그인을 선택한 경우에도 같습니다. FreeHand는 요청 전에 계정의 모델 목록을 확인합니다.

- **Persistent**는 GPT-6.3 Astra에서 긴 작업을 이어 갑니다. FreeHand가 현재 UTC 시각과 대기 도구를 제공합니다.
  현재 작업 기한은 24시간이며, 12시간이 지난 뒤 첫 요청에서 갱신됩니다. 작업 중에는 FreeHand를 계속 실행하세요.
- **Ultra**는 모델이 필요할 때 최대 3개의 하위 에이전트에 작업을 나눠 맡깁니다. 추론 강도는 모델 목록을 따릅니다.
  각 에이전트는 별도 대화 기록을 사용하며 같은 작업 폴더의 파일을 수정할 수 있습니다. 프로젝트 지침과 셸 훅,
  환경 변수 정책을 공유합니다. 하위 에이전트는 다시 위임할 수 없으며 부모 작업이 끝나거나 취소되면 함께 중단됩니다.

두 모드 모두 사용량이 늘 수 있습니다. 하위 에이전트의 사용량도 합산하며 이미 시작된 요청은 비용 한도에
도달한 뒤 완료될 수 있습니다. 대화 중에는 `/effort persistent`, `/effort ultra`로 전환할 수 있습니다.

```powershell
freehand --model gpt-6.3-astra --effort persistent
freehand --model gpt-6.3-astra --effort ultra
```

**OpenAI API 키**로 GPT-6.3 Astra의 [Persistent](https://developers.openai.com/api/docs/guides/persistent-reasoning)를
사용하면 서버의 `clock` 도구와 고정된 24시간 기한이 적용됩니다. API 사용료는 ChatGPT 구독과 별도로 청구됩니다.
Ultra는 ChatGPT 로그인에서만 사용할 수 있습니다. 모드가 거부되면 다른 인증이나 추론 강도로 자동 전환하지 않습니다.

터미널에서 `/effort max`를 입력하면 고정 강도로 돌아갑니다.

## ChatGPT 로그인에서 Fast 사용하기

대화 입력창의 모델 이름을 누른 뒤 **Speed → Fast**를 선택하세요. 모델 목록이 아직 없으면 **Check Fast**로
현재 로그인 계정의 지원 여부를 확인할 수 있습니다. **Standard**로 끄거나 **Reset**으로 모델과 연결에 저장된
기본값을 복원할 수 있습니다. Persistent나 Ultra와 함께 사용할 수 있습니다.

브라우저와 터미널에서 `/fast`를 입력해도 전환됩니다. `/fast status`로 현재 설정과 지원 여부를 확인하세요.
선택한 속도는 이 대화에만 저장됩니다. 브라우저에서 응답 도중 변경하면 다음 턴부터 적용됩니다.
새 대화 전체의 기본값은 **Settings → Models**의 연결 고급 설정에서 **Processing tier**로 지정합니다.

Fast를 요청해도 서버가 일반 처리(`default`)를 적용할 수 있습니다. 이 경우 해당 턴에 한 번 안내가 표시됩니다.
최근 Fast 요청의 실제 처리 등급은 모델 선택창에서 확인할 수 있으며 대화 로그의 `model_call` 항목에도 기록됩니다.

## ChatGPT로 Windows 창 제어하기

1. 이 PC의 Codex CLI에서 `codex login`으로 ChatGPT 계정에 로그인하세요. 창 제어는 Codex CLI의 로그인과
   이미지 입력을 지원하는 모델을 사용합니다. FreeHand의 일반 채팅 설정은 그대로 유지됩니다.
2. 변경된 소스로 `uv run freehand web`을 실행하거나 이 소스로 다시 빌드한 데스크톱 앱을 여세요.
   대화 화면 오른쪽 위의 모니터 아이콘 **창 제어**(Window control)를 누릅니다.
3. 최소화하지 않은 창 하나를 선택하고 목표를 적은 뒤 **창 공유 및 시작**을 누르세요.
   목표와 선택한 창의 내부 화면이 ChatGPT에 전송되며 계정 사용량이 발생합니다.
   화면에서 민감한 정보를 치우고, 필요한 경우 대상 창을 직접 앞으로 가져오세요.
4. 기본 입력칸 선택이나 확인된 페이지 이동 등은 자동으로 실행할 수 있습니다.
   텍스트 입력, Enter, 대상이 불분명한 클릭 등은 FreeHand로 돌아와 미리보기와 동작을 확인하고
   **한 번 허용**을 누르세요. 대상 창으로 돌아오면 승인 당시의 화면과 조작 대상을 다시 검사합니다.
5. **F8**을 누르거나 창 제어 패널에서 **중지**를 누르면 작업을 중단합니다. 패널을 닫아도 중지됩니다.

창 제어는 한 번에 한 작업만 실행하며 최대 3분 또는 도구 호출 20회까지 진행합니다.
동작 목록이 비면 직전 동작을 반복하지 않고 화면을 새로 보냅니다. 연속 3회까지 재시도합니다.
승인이나 초기 창 전환 외에 포커스를 잃거나 창 크기가 바뀌면 중지합니다.
일부 하드웨어 가속 화면, 캡처가 제한된 창, 관리자 권한 창에서는 캡처나 입력이 실패할 수 있습니다.
전체 모니터를 대신 캡처하거나 자동으로 권한을 높이지 않습니다.

## 스냅샷과 중지

응답이 끝난 뒤 파일 변경 확인이 계속되는 동안에도 브라우저에서는 Esc, 터미널에서는 Ctrl+C로 중지할 수 있습니다.
중지한 대화의 스냅샷 작업만 취소하며, 아직 보내지 않은 후속 메시지는 입력창으로 돌아옵니다.
시작 또는 종료 시점의 파일 상태를 저장하지 못한 경우 해당 턴의 파일 실행 취소가 제한될 수 있습니다.

## 긴 대화 읽기

대화를 열면 최근 메시지부터 표시됩니다. 위로 스크롤하면 읽던 위치를 유지하면서 앞부분을 불러옵니다.
접힌 작업 때문에 스크롤할 공간이 없을 때는 위쪽의 **Load earlier messages** 버튼을 사용할 수 있습니다.
Ctrl+F로 검색하면 아직 표시하지 않은 기록도 차례로 불러와 검색합니다.

## 셸과 경로

- 모델의 명령과 `!` 명령은 Git Bash에서 수행됩니다. Bash에서는 `E:\내 작업`을 `'/e/내 작업'`으로 쓸 수 있습니다.
- Bash를 자동으로 찾지 못하면 PowerShell에서 `$env:FREEHAND_BASH = 'C:\Program Files\Git\bin\bash.exe'`로 지정하세요.
- 자동으로 찾은 Git for Windows의 `bin/bash.exe`는 개인 프로필이 없으면 로그인 초기화를 생략합니다.
  이때 앞쪽 검색 순서는 보통 `/mingw64/bin`, `/usr/bin`, `~/bin`입니다.
  `.bash_profile`, `.bash_login`, `.profile`, `.bashrc` 중 하나라도 있거나 `FREEHAND_BASH`로 직접 지정하면
  처음에 로그인 셸을 열어 내보낸 환경 변수를 읽습니다. 같은 프로세스 안에서 작업 폴더와 환경이 같은 명령과 훅이
  이 값을 다시 씁니다. 위 프로필 파일의 변경을 감지하면 다시 읽습니다. 홈은 `HOME`, 존재하는
  `HOMEDRIVE`와 `HOMEPATH`의 조합, `USERPROFILE` 순서로 찾습니다.
  `HOME`, `TEMP`, `TMP`는 로그인 셸에서 Windows 절대 경로로 변환해 보관합니다.
  홈이 임시 폴더 아래에 있어도 다음 셸에서 `~/check.sh`가 같은 파일을 가리키도록 하기 위해서입니다.
  `.bashrc`를 읽을지는 로그인 프로필의 설정을 따릅니다. 셸 전용 별칭과 내보내지 않은 변수는 유지되지 않습니다.
  프로필에서 불러오는 다른 파일만 변경했다면 CLI나 로컬 서비스를 다시 시작하세요.
- Python을 쓸 때는 `python`을 권장합니다. `python3`가 없거나 Microsoft Store 실행 별칭만 발견되면
  명령을 실행하는 Git Bash와 그 자식 프로세스의 `PATH` 앞에 `python`을 호출하는 작은 스크립트를 둡니다.
  `python3`, `env python3`, `xargs python3`, 자식 Bash, `#!/usr/bin/env python3`에서 동작합니다.
  Windows 사용자 `PATH`는 변경하지 않습니다. 실제 `python`은 설치되어 있어야 합니다.
- 작업 폴더와 파일 미리보기에는 로컬 드라이브 경로를 사용하세요. Windows 네트워크 공유와 장치 경로는
  앱에서 링크를 열거나 이미지를 불러오는 과정에서 거부합니다. 직접 실행하는 명령은 계정 권한을 그대로 사용합니다.
- 웹과 앱의 내장 터미널은 이모지 입력을 위해 `pywinpty`의 `conpty.dll`과 `OpenConsole.exe`를 사용합니다.
  이 파일들이 없는 설치에서는 Windows 기본 ConPTY를 사용하며 일부 이모지 입력이 깨질 수 있습니다.
  직접 입력하는 터미널을 PowerShell로 바꾸려면
  `$env:FREEHAND_TERMINAL = 'powershell.exe'`를 설정하세요. PowerShell 7이 설치되어 있다면 `pwsh.exe`도 가능합니다.
  이미 실행 중인 백그라운드 서버가 있으면 작업을 마치고 서버도 종료한 뒤 새 설정으로 시작하세요.
- 셸 훅은 Git Bash 문법으로 작성하세요. 예를 들어 `~/.freehand/hooks/check.sh`를 `pre_bash`에 등록하면
  표준 입력으로 JSON 이벤트를 받고, 0이 아닌 종료 코드와 오류 메시지로 실행을 거절할 수 있습니다.
  기존에 `cmd.exe` 내장 명령을 쓰는 훅은 `cmd.exe //c '명령'`으로 셸을 명시하세요.
  Windows 실행 파일을 드라이브 절대 경로로 직접 지정하는 방식도 지원합니다.
  네이티브 훅의 npm 실행기는 프로젝트를 작업 폴더로 유지하되 `node`를 현재 폴더에서 자동 검색하지 않습니다.
- 한글 출력은 UTF-8을 우선하고, 해석되지 않는 줄은 Windows OEM 코드 페이지로 읽습니다.
  한 줄에 여러 인코딩이 섞이는 도구는 도구 자체의 UTF-8 출력 옵션을 권장합니다.
- 동시 저장 중에는 설정을 다시 읽습니다. 계속 읽을 수 없을 때는 `pre_bash` 훅을 확인할 수 없어 명령을 차단합니다.
- Git Bash를 통하지 않고 Windows 프로그램에서 `python3`를 부르면 Microsoft Store 별칭으로 연결될 수 있습니다.
  이때는 설치된 `python.exe`의 전체 경로를 사용하세요.
- 다른 일반 계정이 Freehand 홈이나 `config.json`을 수정할 수 있으면 CLI, 웹과 앱이 시작할 때 경고합니다.
  이 경우 설정 파일의 훅, 프로젝트 신뢰 기록과 MCP 서버를 사용하지 않습니다. 설정된 `pre_bash` 정책을
  권한 문제로 확인할 수 없으면 모델이 요청한 셸 명령을 차단합니다. `freehand doctor`로 홈과 설정 파일의
  권한을 각각 확인하세요. 신뢰할 수 있는 설정인지 먼저 검토한 뒤 Windows 보안 탭에서 공유 쓰기 권한을 정리하세요.
- 관리자 권한으로 실행해도 새 비공개 폴더와 파일에 현재 사용자의 권한을 부여합니다.
  기존 데이터의 권한은 소급 변경하지 않습니다. 평소에는 일반 권한으로 실행하세요.
- 복잡한 배치 실행기에 특수문자를 넘길 수 없다는 안내가 나오면 실행 파일과 인수를 직접 지정하세요.
- Git Bash에 없는 Linux 전용 실행 파일과 Linux 컨테이너 벤치마크에는 해당 도구나 컨테이너 환경이 별도로 필요합니다.

## 소스에서 설치하고 다시 빌드하기

Git for Windows와 uv를 준비하세요. 데스크톱을 빌드할 때는 Node.js 22.12 이상과 npm도 필요합니다.
이 브랜치의 저장소 루트에서 PowerShell로 실행합니다.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
```

실행 정책 예외는 이 PowerShell 프로세스에만 적용됩니다.
스크립트는 Python 3.12 환경과 선택 의존성을 준비하고 이 소스 폴더를 사용자 CLI에 연결합니다.
사용자 PATH도 갱신합니다. 새 PowerShell에서 `Get-Command freehand`로 위치를 확인하세요.
소스 폴더를 옮기거나 삭제하면 CLI 연결이 끊어집니다.
이전 연결은 `uv tool uninstall freehand-ai`로 해제할 수 있습니다.

설치 파일과 ZIP까지 필요하면 `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -Desktop`을 실행합니다.
앱과 해당 백그라운드 서버가 종료되어 있어야 이전 빌드 파일을 덮어쓸 수 있습니다.
작업을 마치고 내장 터미널을 닫은 뒤 앱에서 **File → Stop Local Service and Quit**을 선택하세요.
앱을 이미 닫았다면 같은 Freehand 홈을 사용하는 PowerShell에서 `freehand web --stop`을 실행합니다.
전경에서 직접 띄운 웹 서버는 해당 콘솔에서 Ctrl+C로 종료합니다.

Windows 앱은 **Freehand Local**로 등록됩니다. 게시자는 **Freehand Local Build**, 앱 ID는 `local.freehand.windows`입니다.
기존 로컬 포트를 사용했다면 새 앱을 확인한 뒤 Windows 설정의 설치된 앱에서 기존 Freehand 항목만 제거하세요.
세션과 인증 정보를 보존하려면 Freehand 홈과 앱 데이터는 그대로 두세요.
설치한 앱은 시작 메뉴에서 **Freehand Local**을 검색해 실행하세요.
Windows 버전은 수동으로 업데이트합니다. 포팅 변경을 유지한 채 소스를 갱신한 후 다시 빌드하세요.

## 개발자 검증

[기존 검증 기록](windows-review.ko.md), [추가 검토 결과](windows-review-5.ko.md),
[9차 검토 결과](windows-review-9.ko.md), [11차 검토 결과](windows-review-11.ko.md),
[Ctrl+C 중단과 병렬 검증 결과](windows-ctrl-c.ko.md)에서 수정 항목과 검사 범위를 확인하세요.

저장소 루트에서 다음 명령으로 한글 경로, 긴 명령, 하위 프로세스 정리, 대화 재개, HTML 내보내기,
ConPTY와 로컬 서버를 검사할 수 있습니다. 한글 스크립트 검사에는 PATH에서 실행 가능한 `python`이 필요합니다.
테스트는 로컬 모의 응답을 사용합니다.

```powershell
$env:PYTHONUTF8 = '1'
.\.venv\Scripts\python.exe -m pytest -q tests/test_windows.py tests/test_server.py
```

데스크톱에 포함된 CLI로도 검사하려면 다음을 실행하세요.

```powershell
$env:FREEHAND_TEST_CLI = (Resolve-Path '.\desktop\dist\win-unpacked\resources\freehand\freehand.exe').Path
.\.venv\Scripts\python.exe -m pytest -q tests/test_windows.py
Remove-Item Env:FREEHAND_TEST_CLI
```
