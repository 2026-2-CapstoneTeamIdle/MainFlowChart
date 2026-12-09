# Local Web Manager

버전: **1.7.0**

`CI/CD/LocalWeb`은 MainFlowChart를 `http://127.0.0.1:8000`에서 설정하고 실행하는 로컬
전용 웹 서비스다. 메인 LangGraph의 Edge는 바꾸지 않으며, 웹 계층이 Feature 승인 단계를
관리하고 승인된 `logic_analysis.json`을 기존 Flow에 전달한다.

## 제공 기능

- 실제 프로젝트 역할별 AI Provider/Model 선택
- Docker 내부 Codex CLI, Claude Code, Gemini CLI 설치와 웹 로그인/로그아웃
- `codex-auth`, `claude-auth`, `gemini-auth` 전용 볼륨을 통한 서비스별 로그인 격리
- Docker 내부 Unity `6000.0.71f1` Editor, WebGL Build Support 및 가상 디스플레이
- 웹에서 Unity 계정 로그인 및 Personal/구독 라이선스 활성화
- Docker `unity-license` 전용 볼륨을 통한 Unity 라이선스 유지
- AI 모델 설정 영역 기본 접힘 및 토글 표시
- LocalAI 등록 모델 목록 선택
- OpenAI, Gemini, Vast.ai, ElevenLabs API 키의 서버 전용 저장
- 실제 게임 이미지 에셋 백엔드(Placeholder/LocalAI/OpenAI)와 사운드 백엔드
  (Procedural/ElevenLabs) 선택
- 단일 **Generate** 버튼과 독립적인 이미지·사운드·기능·시각 검증 옵션
- Condition → Feature 분석 결과 확인
- Confirm 시 표시된 Feature를 고정하고 카드 기반 작업 화면으로 생성 계속
- Confirm 직후 각 Feature의 30항목 Checklist를 먼저 작성·저장한 후 게임 구현 시작.
  완료된 Feature부터 카드에 표시한다. Codex CLI 제작 모드는 로그인된 Codex와 선택한
  제작 모델을 사용하고, 나머지는 Feature Checklist 역할의 Provider/Model 설정을 사용한다.
  작성 실패 시 게임 구현을 시작하지 않는다. Unity 검증에서는 저장된 Checklist로 테스트
  코드만 생성하여 승인 이후의 검증 기준을 유지한다. 실행 중인 기존 작업에는 소급 적용되지 않는다.
- Reject 시 사용자가 입력한 한마디를 누적 반영해 Condition → Feature 분석 재실행
- Feature별 현재 작업, 30항목 Checklist, Unity 검증 결과와 재시도 횟수 표시
- Checklist 성공/실패 카드 색상과 재검증 회전 표시
- Feature 검증 완료 후 카드 결합 애니메이션과 간단한 게임 조립 단계 표시
- 분석, 생성, 컴파일, 기능 검증, 시각 검증의 진행 로그 표시
- 개발 로그 버튼 복사 및 로그 포커스 상태의 `Ctrl+C` 전체 복사
- 종료 시 `프로젝트 ID / 실패 단계 / 실패 Feature / 오류 요약`만 화면에 표시하고 전체
  Workflow JSON은 작업 파일로 별도 보존
- 게임 생성 성공 후 Unity WebGL Preview 자동 빌드
- Preview 준비 후 `Preview 플레이` 버튼으로 새 브라우저 탭에서 게임 실행
- Preview 빌드 실패/중단 상태를 게임 생성 결과와 분리하고 화면에서 재시도
- 검증 실패 작업도 Unity 프로젝트가 생성되었다면 진단용 WebGL Preview 수동 빌드·실행

## Generate 옵션

Generate 옆 톱니바퀴에서 네 옵션을 독립적으로 설정한다. 기본값은 모두 켜짐이다.

| 옵션 | 켜짐 | 꺼짐 |
|---|---|---|
| 이미지 | 생성·검증·Unity 적용 | 이미지 생성·검증·적용 생략 |
| 사운드 | 생성·검증·Unity 적용 | 사운드 생성·검증·적용 생략 |
| 기능 검증 | Unity Test Framework 동적 Checklist 검증·수정 | 기능 검증 생략, Unity 컴파일은 확인 |
| 시각 검증 | Unity 캡처를 체크리스트로 VLM 평가·수정 | 화면 캡처·VLM 평가 생략 |

기능 검증 수정 횟수는 0~10회, 시각 검증 수정 횟수는 1~3회로 설정한다. 수정 횟수는 최초
검사를 제외한다. 모든 조합에서 Feature 승인 직후 저장한 Checklist를 최초 게임 구현 입력으로
전달한다. 모두 켜면 이전 Generate, 이미지·사운드를 끄면 이전 test-Generate, 기능·시각 검증을
끄면 이전 Fast Track에 해당한다. 기능 검증을 끈 결과는 검증된 게임으로 표시하지 않는다.
기존 CLI의 `--game-test`, `--fast-track`은 이전 실행과의 호환을 위해 유지한다.

모든 옵션에서 먼저 `user_input → parse_input → analysis → logic_analysis`를 실행한다. 화면에
Feature가 표시된 뒤 Confirm하면 Checklist를 작성하고 게임 구현을 시작한다. 이미지·사운드 중
하나만 끄는 조합도 지원한다. 선택하지 않은 단계의 JSON 결과에는 생략 표시를 남긴다.
새 Generate는 Checklist를 최초 코드 구현 입력으로 읽는 Codex CLI 또는 Claude Code 제작기를
사용한다. 기존 `pipeline` 제작기는 이전 CLI/API 실행 경로에서 유지한다.

## API 키 보안 경계

웹에서 입력한 키는 다음 무시된 로컬 파일에만 저장된다.

```text
workspace/.localweb/secrets.env
```

- API 응답은 키 값 대신 `configured: true/false`만 반환한다.
- 키를 Workflow State, 요청 JSON, 모델 프롬프트, 로그, Artifact에 기록하지 않는다.
- 실행 시 서버가 키를 자식 Python 프로세스 환경변수로만 전달한다.
- 역할/모델처럼 비밀이 아닌 설정은 `workspace/.localweb/settings.json`에 저장한다.
- 이 방식은 로컬 비밀의 Git 커밋을 막지만, PC 관리자나 같은 사용자 계정의 파일 접근까지
  막는 비밀 저장소는 아니다. 운영 서비스에서는 OS Secret Store 또는 Vault로 교체해야 한다.
- 로컬 HTTP이므로 포트는 반드시 `127.0.0.1`에만 바인딩한다.

기존 PowerShell 환경변수의 `OPENAI_API_KEY`, `GEMINI_API_KEY`,
`VASTAI_INFERENCE_API_KEY`, `ELEVENLABS_API_KEY`도 사용할 수 있다. 화면에서 새 키를
저장하지 않으면 기존 키를 덮어쓰지 않는다.

## 호스트와 클라이언트 PC 분리 실행

두 PC에 이 코드가 있어야 합니다. 기존 단일 PC 실행에는 아래 SSH 설정이 필요 없습니다.

1. 호스트에서 Docker Desktop을 켜고 저장소 루트에서 `docker compose -f "CI/CD/LocalWeb/compose.yaml" up --build -d`를 실행합니다. `.env`를 사용하는 경우 `compose` 뒤에 `--env-file .env`를 추가합니다. 호스트에서 `http://127.0.0.1:8000/`을 열어 Unity 라이선스와 사용하는 AI 계정 또는 API 키를 설정합니다.
2. 호스트 Windows에서 OpenSSH Server를 설치하고 `sshd`를 시작합니다. 사설망 또는 VPN에서 호스트의 SSH 포트에 클라이언트 IP만 접속할 수 있도록 방화벽을 설정합니다. LocalWeb의 8000번 포트는 호스트 루프백 설정을 그대로 사용합니다. [Windows OpenSSH Server 설치 안내](https://learn.microsoft.com/en-us/windows-server/administration/openssh/openssh_install_firstuse)
3. 클라이언트 PowerShell에서 호스트 계정과 사설 IP로 바꿔 아래 명령을 실행하고 창을 유지합니다.

   ```powershell
   ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18000:127.0.0.1:8000 HOST_USER@HOST_IP
   ```

4. 클라이언트의 다른 PowerShell에서 저장소 루트로 이동한 뒤 Python 3.11로 실행합니다. 클라이언트에 Docker나 Python 패키지 설치는 필요 없습니다. 로컬 8000번 포트는 비어 있어야 합니다.

   ```powershell
   python CI/CD/LocalWeb/remote_client.py
   ```

5. 클라이언트에서 `http://127.0.0.1:8000/`을 엽니다. 작업 결과를 표시하면 Unity 소스와 완성된 WebGL을 `workspace/client-results/` 아래에 받습니다. **Editor 열기**와 **Preview 플레이**도 다운로드를 재시도할 수 있습니다. Editor는 클라이언트에 프로젝트와 동일한 버전이 필요합니다. 별도 경로에 설치했다면 클라이언트 Python 실행 전에 `$env:UNITY_EDITOR_PATH = "C:\Unity\6000.0.71f1\Editor\Unity.exe"`처럼 지정합니다.

전송이 끝나면 SSH 연결이 끊겨도 클라이언트 Python 서버가 실행 중인 동안 `http://127.0.0.1:8000/client-results/`에서 저장된 WebGL을 열 수 있습니다. Unity 프로젝트는 결과 폴더의 `unity` 하위에서 Unity Hub로 열 수 있습니다. 각 전송 결과는 버전별로 보관됩니다. WebUI의 추가 수정은 호스트 원본에 적용됩니다. 클라이언트에서 변경한 Unity 폴더를 파이프라인에 넣으려면 폴더를 호스트로 복사하고 호스트 LocalWeb에서 가져오기를 실행합니다.

## Docker 실행

LocalWeb의 기본 실행 방식이다. 저장소 최상위에서 실행한다.

```powershell
docker compose -f "CI/CD/LocalWeb/compose.yaml" up --build -d
```

첫 빌드에서는 Unity Editor와 WebGL 모듈을 내려받으므로 약 7.5GB 이상의 네트워크 다운로드와
20GB 이상의 Docker 저장공간이 필요할 수 있다. 이후 실행은 Docker 레이어 캐시를 재사용한다.

브라우저:

```text
http://127.0.0.1:8000
```

`완료 알림`을 켜면 Feature 분석 종료와 게임 생성 종료 시 소리와 Chrome 시스템 알림을
보낸다. 처음 켤 때 Chrome의 알림 권한 요청을 허용해야 하며, 체크박스 옆에 현재 권한
상태가 표시된다. Windows 알림이 보이지 않으면 Windows 설정에서 Chrome 알림과
방해 금지 상태를 확인한다. 진행 상태를 감지하려면 Web UI 탭을 열어 둔다.

이미지 생성 백엔드에서 만든 검증된 이미지는 기본적으로 Unity 프로젝트에 적용된다.
적용 없이 파일만 생성하려면 서버 시작 전에 `MAINFLOW_APPLY_IMAGE_ASSETS=off`로 설정한다.

Docker의 Unity 검증은 Linux Editor에서 실행되지만, Windows에서 생성 프로젝트를 열면
기본 빌드 타깃을 Windows 64-bit로 선택한다. Web UI의 Editor 열기 버튼과 Unity Hub에서
직접 여는 경우 모두 적용되며, Editor를 연 뒤 사용자가 선택한 플랫폼은 해당 세션 동안 유지한다.
WebGL Preview 빌드는 별도로 WebGL 타깃을 사용한다.

종료:

```powershell
docker compose -f "CI/CD/LocalWeb/compose.yaml" down
```

Docker Desktop이 `unable to start` 상태이고 진단에 `wslUpdateRequired: true`가 표시되면
관리자 PowerShell에서 WSL을 업데이트한 뒤 Windows와 Docker Desktop을 다시 시작한다.

```powershell
wsl --update
wsl --shutdown
```

이 작업은 Windows 시스템 구성 변경이므로 프로젝트 명령과 분리해서 사용자가 직접 승인하고
실행한다.

Docker의 LocalWeb 컨테이너는 호스트 LocalAI를 기본적으로
`http://host.docker.internal:8080/v1`에서 찾는다. 다른 주소를 쓰면 실행 전에 지정한다.

```powershell
$env:LOCAL_LLM_BASE_URL = "http://host.docker.internal:8080/v1"
$env:LOCAL_IMAGE_BASE_URL = "http://host.docker.internal:8080/v1"
docker compose -f "CI/CD/LocalWeb/compose.yaml" up --build
```

LocalAI Compose와 함께 같은 Docker 네트워크에서 실행할 때는 서비스 주소에 맞춰
`http://Local-AIModel:8080/v1`을 사용할 수 있다.

### Docker AI CLI 로그인

LocalWeb 이미지는 `@openai/codex`를 포함한다. 웹을 처음 열면 상단 `Codex 연결` 영역에서
설치와 로그인 상태를 확인한다.

1. `Device Code로 로그인`을 누른다.
2. 화면에 표시된 `로그인 페이지 열기`를 누른다.
3. ChatGPT 계정으로 로그인하고 일회용 코드를 입력한다.
4. LocalWeb의 상태가 `로그인 완료`로 바뀐 뒤 Codex CLI 구현 방식을 사용한다.

공용 PC에서 사용을 마치거나 계정을 바꾸려면 `Codex 로그아웃`을 누른다. 확인 후
`codex logout`이 실행되어 전용 Volume의 인증 정보만 제거되며 프로젝트 파일과 설정은
유지된다.

로그인 캐시는 다음 Docker Volume에 저장된다.

```text
main-flow-chart-codex-auth
└─ /home/mainflow/.codex/auth.json
```

- 캐시는 컨테이너 이미지, Git, Workspace, Workflow 로그에 포함되지 않는다.
- Device Code와 로그인 프로세스 출력은 LocalWeb 서버 메모리에만 보관한다.
- `docker compose ... down`은 로그인 Volume을 보존한다.
- `docker compose ... down -v` 또는 해당 Volume 삭제 후에는 다시 로그인해야 한다.
- `auth.json`에는 접근 토큰이 있으므로 복사, 공유, 커밋하지 않는다.

CLI 상태만 직접 확인할 때는 다음 명령을 사용한다.

```powershell
docker compose -f "CI/CD/LocalWeb/compose.yaml" exec local-web codex --version
docker compose -f "CI/CD/LocalWeb/compose.yaml" exec local-web codex login status
docker compose -f "CI/CD/LocalWeb/compose.yaml" exec local-web codex logout
```

Claude Code는 상단 `Claude Code` 카드의 `브라우저로 로그인`을 누른다. 필요하면
인증 페이지가 반환한 코드를 카드의 입력칸에 넣는다. 인증 정보는
`main-flow-chart-claude-auth` Volume의 `/home/mainflow/.claude` 아래에만 유지된다.

Gemini CLI는 Docker의 동적 localhost callback을 호스트 브라우저에 노출하지 않는다.
대신 공식 `NO_BROWSER=true` 수동 OAuth 방식을 사용한다.

1. `Google로 로그인`을 누른다.
2. `로그인 페이지 열기`에서 Google 인증을 완료한다.
3. Google이 표시한 인증 코드를 LocalWeb 입력칸에 넣고 `코드 전송`을 누른다.
4. 인증 캐시는 `main-flow-chart-gemini-auth` Volume의 `/home/mainflow/.gemini`에 저장된다.

`로그인 캐시 있음`은 OAuth 파일이 저장되었다는 뜻이며, 계정 인증이 현재도 유효하다는
판정은 아니다. 인증이 취소되었거나 CLI 실행 시 만료 오류가 나오면 웹에서 로그아웃한 뒤
다시 로그인한다.

Gemini API Key를 저장하는 기존 `API 인증 정보`와 Google 계정 로그인은 다른
인증 경로다. CLI 로그인 프로세스에는 주변 `GEMINI_API_KEY`를 전달하지 않아
선택한 인증 방식이 암묵적으로 바뀌지 않게 한다.

### Unity 로그인과 라이선스 활성화

LocalWeb Docker는 Unity Editor를 포함하지만 계정 로그인과 Editor 라이선스는 별도다.
`Generate`를 누르기 전에 웹의 `Unity Editor 라이선스 준비`에서
다음 순서로 진행한다.

1. `Unity 로그인`을 누르고 표시된 Unity 인증 페이지를 연다.
2. Unity ID로 인증을 완료해 상태를 `활성화 필요`로 바꾼다.
3. 유료/조직 entitlement가 있으면 `구독/조직 라이선스 활성화`를 누른다.
4. Personal을 쓰면 약관과 자격 조건을 직접 확인하고 동의 체크 후 `Personal 활성화`를 누른다.
5. `활성화 완료`가 표시된 뒤에만 게임 생성을 시작한다.

Unity 로그인과 라이선스 활성화가 모두 완료되면 메인 화면의 준비 카드가 사라진다.
이후에는 왼쪽 아래 `설정`을 열어 같은 Unity 카드에서 로그인 및 라이선스 상태를
확인한다. 로그인 세션 또는 라이선스가 없어지면 준비 카드가 메인 화면에 다시 표시된다.

Unity 설정 파일은 `unity-config`, 라이선스는 `unity-license` Volume에 저장된다.
Unity CLI 로그인은 컨테이너의 Linux 키링을 사용하므로 컨테이너를 다시 만든 뒤에는
웹에서 로그인 상태를 확인하고, 세션이 사라졌다면 다시 로그인한다.
`docker compose down -v`는 설정과 라이선스 Volume까지 삭제한다.

> Unity 계정 `로그아웃`은 현재 활성화된 라이선스 석을 자동으로 반환하지 않는다.
> 석 반환은 Unity 라이선스 관리 절차로 별도 처리해야 한다.

Device Code 기능을 사용할 수 없는 계정에서는 컨테이너 터미널에서 로그인 절차를 실행할 수
있지만, 인증 결과는 동일한 `codex-auth` Volume에 저장해야 한다.

## Python으로 직접 실행

Docker 문제를 진단할 때만 사용하는 보조 방식이다. Codex CLI 기능을 사용하려면 Windows
호스트에도 Codex CLI 설치와 로그인이 별도로 필요하다.

저장소 최상위에서 기존 잠금 환경을 설치한 뒤 LocalWeb 의존성을 추가한다.

```powershell
uv sync --locked
uv pip install --python .venv\Scripts\python.exe -r "CI/CD/LocalWeb/requirements.txt"
uv run --locked python -m uvicorn --app-dir "CI/CD/LocalWeb" app:app `
  --host 127.0.0.1 --port 8000 --reload
```

실행을 끝낼 때는 터미널에서 `Ctrl+C`를 누른다.

### Docker Unity 라이선스

이미지에는 프로젝트와 같은 버전인 Unity `6000.0.71f1` Editor, WebGL Build Support,
Unity CLI와 Xvfb 가상 디스플레이가 포함된다. Unity 라이선스는 이미지나 Git에 포함하지 않고
다음 Volume에만 저장한다.

```text
main-flow-chart-unity-license
└─ /home/mainflow/.local/share/unity3d/Unity/Unity_lic.ulf
```

Unity Personal을 사용하는 개인 개발 환경에서는 컨테이너를 시작한 다음 로그인과 라이선스
활성화를 한 번 수행한다. `unity auth login`이 출력한 주소를 호스트 브라우저에서 열어
로그인을 완료한다. 컨테이너에는 OS Secret Service가 없으므로 파일 기반 저장 옵션이
필요하다. 인증 파일은 `unity-config` 전용 Volume에만 보존된다. Unity CLI의 인증
중개 프로세스가 쓰는 `/home/mainflow/.unity/run`은 컨테이너의 `mainflow` 사용자에게
소유권을 부여한다. 이 디렉터리가 root 소유이면 로그인 완료 뒤 인증 정보 저장이 실패한다.
Docker 기본 seccomp 정책은 Linux 키링 호출을 차단하므로 `unity-keyring-seccomp.json`을
LocalWeb 컨테이너에 적용한다. 이 파일은 [Docker 29.8.0 기본 정책](https://github.com/moby/moby/blob/docker-v29.8.0/vendor/github.com/moby/profiles/seccomp/default.json)에
`add_key`, `keyctl`, `request_key`만 허용한 것이다. Docker Engine 버전을 올릴 때는
해당 버전의 기본 정책을 기준으로 다시 생성해야 한다. Linux 키링은 컨테이너별로
격리되지 않으므로 이 설정은 신뢰할 수 있는 로컬 개발 환경에서만 사용한다.
브라우저에서 `Allow`를 누른 뒤
웹의 상태가 `로그인 완료`로 바뀌는지 확인한다. 라이선스만 활성 상태이고 계정 세션이
로그아웃 상태라면 로그인은 완료된 것이 아니다. 실패 시 오류 문구가 웹에 표시된다.

```powershell
docker compose -f "CI/CD/LocalWeb/compose.yaml" exec local-web `
  unity auth login --insecure-storage
docker compose -f "CI/CD/LocalWeb/compose.yaml" exec local-web `
  unity license activate --personal --accept-eula
docker compose -f "CI/CD/LocalWeb/compose.yaml" exec local-web `
  unity license status --format json
```

### Docker에서 Unity Editor 열기

Docker LocalWeb의 Unity는 컴파일·Play Mode·WebGL 검증을 위한 Linux Editor이며 Xvfb 가상
화면에서 실행된다. Windows 데스크톱 창으로 직접 표시할 수 없으므로, 완료 화면의
`Unity Editor 열기` 버튼은 호스트 프로젝트 경로가 포함된 `.cmd` 런처를 다운로드한다.
다운로드된 파일을 실행하면 프로젝트의 `ProjectVersion.txt`와 같은 버전의 Windows Unity
Editor를 찾아 프로젝트를 연다. 해당 버전이 설치되지 않았다면 Unity Hub에서 먼저 설치한다.

Docker Desktop bind mount의 호스트 경로를 자동 판별할 수 없는 환경에서는 Compose 실행 전
다음 값을 Windows Workspace 절대 경로로 설정한다.

```powershell
$env:MAINFLOW_HOST_WORKSPACE = "C:\path\to\MainFlowChart\workspace"
docker compose -f "CI/CD/LocalWeb/compose.yaml" up --build -d
```

Docker Compose는 외부 격리 경계이므로 컨테이너 안의 Codex CLI는 중첩 `bubblewrap`
샌드박스를 사용하지 않는다. 이 우회는 Compose의
`MAINFLOW_CODEX_DOCKER_BYPASS_SANDBOX=1`에만 적용되며, Windows에서 직접 실행하는 Codex
Harness는 계속 `workspace-write` 샌드박스를 사용한다.

조직에서 발급받은 `.ulf` 파일이 있다면 값이나 파일 내용을 로그에 출력하지 말고 제공된
스크립트로 가져온다.

```powershell
& "CI/CD/LocalWeb/ImportUnityLicense.ps1" `
  -LicensePath "C:\secure\Unity_lic.ulf"
```

`docker compose ... down`은 Unity 로그인과 라이선스 Volume을 보존한다. `down -v`는 Codex
인증과 Unity 인증·라이선스 Volume을 모두 삭제하므로 다시 활성화해야 한다. 라이선스 파일은
계정 자격 증명처럼 취급하며 Git에 추가하거나 팀 채팅에 첨부하지 않는다.

### WebGL Preview 사전 조건

Preview는 생성된 Unity 프로젝트를 실제 WebGL 플레이어로 빌드한다. Docker 실행에서는
이미지에 다음 항목이 포함된다.

1. Unity Editor
2. 같은 Editor 버전의 **WebGL Build Support** 모듈
3. 해당 컴퓨터에서 활성화된 Unity 라이선스

Docker Compose는 `UNITY_EDITOR_PATH=/opt/unity/Editor/Unity`를 자동 설정한다. 직접 Python
실행 방식을 사용할 때 Editor를 자동으로 찾지 못하면 LocalWeb 서버를 시작한 PowerShell에서
경로를 지정한다. 프로젝트 버전의 Editor에 WebGL 모듈이 없고 다른 설치 Editor에 모듈이
있으면, 명시적인 `UNITY_EDITOR_PATH`가 없는 경우 WebGL 모듈이 있는 최신 Editor를 자동으로
사용한다.

```powershell
$env:UNITY_EDITOR_PATH = "C:\Program Files\Unity\Hub\Editor\6000.3.20f1\Editor\Unity.exe"
$env:MAINFLOW_WEBGL_BUILD_TIMEOUT_SECONDS = "1200"
uv run --locked python -m uvicorn --app-dir "CI/CD/LocalWeb" app:app `
  --host 127.0.0.1 --port 8000 --reload
```

Editor와 WebGL 모듈은 이미지에 포함되지만 라이선스 자체는 사용자 또는 조직마다 다르므로
포함하지 않는다. 위의 라이선스 활성화가 끝난 뒤에 컴파일, Play Mode 테스트, 화면 캡처와
WebGL Preview가 Docker 안에서 실행된다.

## 사용 순서

1. Docker로 LocalWeb을 시작한다.
2. 최초 한 번 Unity 로그인과 라이선스 활성화를 완료한다.
3. `Codex 연결`에서 로그인 상태를 확인하고 `Device Code로 로그인`을 완료한다.
4. `기능별 AI 설정`의 `설정 펼치기`를 누르고 각 역할의 Provider와 Model을 고른다.
5. API Provider를 선택했다면 `API 인증 정보`에 해당 키를 입력한다.
6. `설정 저장`을 누른다.
7. 이미지 스타일, 분위기, 장르, 시점, Condition을 입력한다.
8. 필요하면 Generate 옆 톱니바퀴에서 옵션을 조정하고 `Generate`를 누른다.
9. 로그에서 Condition 분석 진행을 확인한다.
10. `조합 예정 Feature`에서 출처를 확인한다.
   - `사용자 요청`: Condition에서 직접 추출
   - `요청 의존`: 요청 기능이 동작하기 위한 선행 기능
   - `장르 필수`: 선택한 장르의 기본 플레이에 필요한 기능
11. 목록이 맞으면 Confirm을 누른다. 수정하려면 `Reject 재분석 요청 한마디`에 변경 방향을
    입력하고 Reject를 누른다. 입력한 요청은 원본 Condition을 바꾸지 않고 다음 Feature
    분석에 추가 조건으로 누적 적용된다.
12. Confirm 후에도 Feature 카드는 유지된다. 카드를 누르면 Feature별 30개 Checklist와
    Unity Test 결과를 펼쳐볼 수 있다. 작업 중·재시도·성공·실패 상태는 카드의 문구와 색으로
    표시된다.
13. 모든 Feature 검증이 끝나면 카드가 중앙으로 합쳐지고 같은 위치에 게임 결합, 에셋 구성,
    최종 검증, Preview 단계를 간단히 표시한다. 상세 내용은 하단 개발 로그에서 확인한다.
14. 생성 성공 후 WebGL 빌드가 끝나면 `Preview 플레이`를 눌러 새 탭에서 게임을 실행한다.
    빌드가 실패하거나 중단되면 같은 버튼으로 다시 빌드할 수 있다.
15. 게임 검증이 실패했더라도 프로젝트 ID와 Unity 프로젝트가 남아 있으면
    `Preview 다시 빌드`를 눌러 현재 실패 상태의 게임을 직접 확인할 수 있다. 이 Preview는
    디버깅 편의 기능이며 실패한 검증 결과를 성공으로 바꾸지는 않는다.

Codex CLI 또는 Claude Code로 게임을 구현해도 `Condition → Feature`와
`장르·의존 기능 보강`에는 기능별 AI 설정에서 선택한 Provider와 Model을 사용한다.
두 역할에서 `Codex CLI`를 고르고 Model을 `builder`로 두면 게임 생성 요청에서 선택한
Codex 모델과 추론 수준으로 읽기 전용 JSON 분석을 수행한다. 이 두 역할에는 LocalAI가
필요하지 않다. 긴 Condition과 Feature 목록은 여러 항목씩 묶어서 요청한다.
`local`을 선택했다면 LocalAI 서버가 실행 중이어야 하며, API Provider를 선택했다면
해당 API 키가 필요하다. 두 분석 단계의 결과와 실패 요청 수는 프로젝트의
`data/condition_feature_analysis.json`과 `data/genre_feature_enrichment.json`에 기록된다.

### 일반 Generate에서 시각 검증 실행

일반 `Generate`는 네 옵션이 모두 켜져 있으며 시각 검증도 실행한다. 기본 VLM은
Unity 실제 화면을 체크리스트와 사용자 입력으로 평가하므로 목표 이미지 설정이 필요 없다. 초기 캡처와
1·2·3회차 캡처를 모두 남기는 실험에는 `MAINFLOW_VISUAL_VALIDATION_FORCE_ROUNDS=1`도
설정한다. 이 값은 합격 판정이 일찍 나와도 나머지 화면을 다시 캡처하며, 수정할 문제가
없을 때는 파일을 강제로 변경하지 않는다.

웹 설정에서 `게임 이미지 에셋`을 OpenAI의 `gpt-image-2.5-sunburst`,
`플레이 화면 평가(VLM)`를 `Codex CLI`의 `builder`로 선택할 수 있다.
새 설정의 VLM 판독 기본값은 `Codex CLI`/`builder`다. 기존에 저장한 사용자 모델 선택은 유지한다.
Codex CLI의 ChatGPT 로그인은 게임 제작과 VLM 판독에 사용한다. 게임 이미지 에셋을
OpenAI Images API로 생성할 때만 별도 `OPENAI_API_KEY`가 필요하다.

캡처는 `workspace/{project_id}/validation/visual/initial.png`,
`vlm_round_01.png`부터 `vlm_round_03.png`까지 저장된다. 체크리스트 평가와 재검증 결과는
같은 프로젝트의 `validation/visual_validation_result.json`에서 확인한다.
기존 목표 이미지 비교는 `MAINFLOW_VISUAL_REVIEW_MODE=legacy`에서만 사용한다.

## 생성 파일

```text
workspace/
├─ .localweb/
│  ├─ settings.json
│  ├─ secrets.env
│  └─ jobs/{job_id}/
│     ├─ request.json
│     ├─ feature_revision_feedback.json  # Reject 피드백 누적 기록
│     ├─ feature_request_{revision}.json # 피드백을 합친 재분석 전용 요청
│     ├─ feature_preview.json
│     ├─ workflow_result.json
│     └─ workflow.log
├─ {preview_project_id}/       # Feature 분석 Artifact
└─ {generated_project_id}/     # Confirm 이후 실제 생성 프로젝트
   ├─ game/
   │  ├─ unity_project/
   │  └─ webgl/                # LocalWeb이 제공하는 WebGL Preview
   └─ validation/
      └─ webgl_preview_build.json
```

Reject할 때마다 피드백 기록과 분석 근거를 보존하기 위해 새로운 Preview 프로젝트가 생긴다.
`request.json`의 원본 Condition은 변경하지 않고 재분석 전용 요청 파일만 새로 만든다. Confirm 이후
실제 생성 프로젝트는 승인된 Preview의 Feature 목록을 검증해서 복사하므로 두 번째 분석에서
목록이 임의로 바뀌지 않는다.

`workflow_result.json`에는 CLI 호환을 위한 전체 `final_state`와 세부 검증 결과가 남는다.
브라우저 로그에는 이 큰 JSON을 출력하지 않고 종료 요약만 표시한다. 세부 ArtifactReference가
필요할 때만 해당 파일을 직접 확인한다.

## API 요약

| Method | Path | 설명 |
|---|---|---|
| GET | `/api/health` | 서버/Workflow 연결 상태 |
| GET | `/api/codex/auth` | Docker 내부 Codex CLI 설치·로그인 상태 |
| POST | `/api/codex/auth/device` | 메모리에서 Device Code 로그인 시작 |
| POST | `/api/codex/auth/logout` | Docker 인증 Volume에서 Codex 자격 증명 제거 |
| GET/POST | `/api/claude/auth[...]` | Claude Code 상태, 로그인, 코드 전송, 로그아웃 |
| GET/POST | `/api/gemini/auth[...]` | Gemini CLI 상태, 수동 OAuth, 코드 전송, 로그아웃 |
| GET/POST | `/api/unity/auth[...]` | Unity 인증 상태, 브라우저 로그인, 로그아웃 |
| POST | `/api/unity/license/activate` | Personal 또는 entitlement 라이선스 활성화 |
| GET | `/api/config/models` | 역할/모델과 키 등록 여부 조회 |
| PUT | `/api/config/models` | 역할/모델과 새 키 저장 |
| POST | `/api/jobs` | Feature 분석 작업 시작 |
| GET | `/api/jobs/{job_id}` | 상태, Feature, 로그 조회 |
| POST | `/api/jobs/{job_id}/confirm` | 승인된 Feature로 생성 계속 |
| POST | `/api/jobs/{job_id}/reject` | `{ "feedback": "..." }`을 반영해 Feature 분석 재실행 |
| POST | `/api/jobs/{job_id}/build-webgl` | 완료된 프로젝트의 Preview 빌드/재시도 |
| GET | `/preview/{project_id}/` | 빌드된 WebGL 게임 실행 |

OpenAPI 문서는 `http://127.0.0.1:8000/docs`에서 확인한다.

## 제한 사항

- 작업 상태는 서버 메모리에 있으므로 서버 재시작 후 기존 작업을 화면에서 재개하지 않는다.
  파일과 로그는 Workspace에 남는다.
- 동시에 여러 생성 작업을 실행할 수 있지만 LocalAI가 모델을 교체 서빙한다면 GPU 메모리와
  응답 시간이 크게 증가할 수 있다.
- 이미지·사운드를 끄고 시각 검증을 켠 경우에도 Visual Checklist는 Unity 화면 캡처를 사용하므로 그래픽 렌더링 가능한
  Unity 실행 환경이 필요하다. Docker 구성은 이를 위해 Xvfb 가상 디스플레이를 자동 실행한다.
- WebGL Preview 빌드 중에는 같은 Unity 프로젝트를 Editor로 열 수 없다. LocalWeb은 자동
  Editor 실행을 끄고 Preview가 끝난 뒤 `Unity Editor 열기` 버튼을 활성화한다.
