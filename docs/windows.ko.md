# Freehand 0.1.5 Windows 사용 안내

이 브랜치는 Windows 11 x64에서 빌드하고 검증한 로컬 포트입니다. 이 빌드는 Microsoft의 공식 배포판이 아닙니다.
CLI, 브라우저, 데스크톱은 Windows에서 직접 실행됩니다. WSL 없이 사용할 수 있으며 명령 실행에는 Git for Windows의 Bash가 필요합니다.

> Freehand는 명령마다 승인을 받지 않고 현재 계정 권한으로 파일과 네트워크에 접근합니다.
> 신뢰할 수 있는 작업 폴더에서 일반 사용자로 실행하세요. 출처가 불확실한 프로젝트는 별도의 VM에서 여세요.
> [보안 모델](security.md)에서 세션 기록과 환경 변수 처리 방식을 확인할 수 있습니다.

## 데스크톱으로 시작하기

Git for Windows가 설치된 PC에서 다음 중 한 가지 방법으로 시작하세요.

- 빌드한 PC에서는 `desktop\dist\win-unpacked\Freehand.exe`를 바로 실행합니다. 같은 폴더의 파일도 모두 필요합니다.
- 설치하려면 `desktop\dist\Freehand-0.1.5-windows-x64.exe`를 실행합니다. 로컬 빌드라서 게시자 서명이 없습니다.
- 다른 폴더로 옮길 때는 `desktop\dist\Freehand-0.1.5-windows-x64.zip`을 모두 풀고 `Freehand.exe`를 실행합니다.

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

## 셸과 경로

- 모델의 명령과 `!` 명령은 Git Bash에서 수행됩니다. Bash에서는 `E:\내 작업`을 `'/e/내 작업'`으로 쓸 수 있습니다.
- Bash를 자동으로 찾지 못하면 PowerShell에서 `$env:FREEHAND_BASH = 'C:\Program Files\Git\bin\bash.exe'`로 지정하세요.
- 웹과 앱의 내장 터미널은 Windows ConPTY를 사용합니다. 직접 입력하는 터미널을 PowerShell로 바꾸려면
  `$env:FREEHAND_TERMINAL = 'powershell.exe'`를 설정하세요. PowerShell 7이 설치되어 있다면 `pwsh.exe`도 가능합니다.
  이미 실행 중인 백그라운드 서버가 있으면 작업을 마치고 서버도 종료한 뒤 새 설정으로 시작하세요.
- Git Bash에 없는 Linux 전용 실행 파일과 Linux 컨테이너 벤치마크에는 해당 도구나 컨테이너 환경이 별도로 필요합니다.

## 소스에서 설치하고 다시 빌드하기

Git for Windows와 uv를 준비하세요. 데스크톱을 빌드할 때는 Node.js 22.12 이상과 npm도 필요합니다.
이 브랜치의 저장소 루트에서 PowerShell로 실행합니다.

```powershell
.\install.ps1
```

스크립트는 Python 3.12 환경과 선택 의존성을 준비하고 이 소스 폴더를 사용자 CLI에 연결합니다.
사용자 PATH도 갱신합니다. 새 PowerShell에서 `Get-Command freehand`로 위치를 확인하세요.
소스 폴더를 옮기거나 삭제하면 CLI 연결이 끊어집니다. 이전 연결은 `uv tool uninstall freehand`로 해제할 수 있습니다.

설치 파일과 ZIP까지 필요하면 `.\install.ps1 -Desktop`을 실행합니다.
앱과 해당 백그라운드 서버가 종료되어 있어야 이전 빌드 파일을 덮어쓸 수 있습니다.
Windows 버전은 수동으로 업데이트합니다. 포팅 변경을 유지한 채 소스를 갱신한 후 다시 빌드하세요.

## 개발자 검증

저장소 루트에서 다음 명령으로 한글 경로, 긴 명령, 하위 프로세스 정리, 대화 재개, HTML 내보내기,
ConPTY와 로컬 서버를 검사할 수 있습니다. 테스트는 로컬 모의 응답을 사용합니다.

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
