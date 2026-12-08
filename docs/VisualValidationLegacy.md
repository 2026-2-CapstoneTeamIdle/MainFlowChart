# Visual Validation Legacy (목표 이미지 비교 방식)

이 문서는 기존의 `목표 이미지 생성 → Unity 캡처와 비교 → 수정` 동작을 보존한
Legacy 기록이다. 현재 기본 VLM 방식은 [VisualValidationManager.md](VisualValidationManager.md)를
참조한다. Legacy 실행에는 `MAINFLOW_VISUAL_REVIEW_MODE=legacy`를 설정한다.

버전: 1.2.0

## 목적과 순서

시각 검증 모드는 운영 그래프에서는 에셋이 Unity 프로젝트에 적용된 뒤 실행된다. 별도
`--game-test` 그래프에서는 이미지·사운드 생성 및 적용 Node를 전혀 등록하지 않고 게임 모듈과
임시 에셋만으로 실행한다.

1. 기존 Unity 검증과 기능 체크리스트를 통과시킨다.
2. 검증 전용 `run_node_llm(output="image")` 호출로 16:9 목표 게임 화면을 만든다.
3. 그래픽이 활성화된 Unity Play Mode에서 실제 게임 화면을 캡처한다.
4. Qwen3-VL-4B-Instruct Q4_K_M이 두 이미지와 `Visual Checklist.md`, 프로젝트 파일 목록을 비교한다.
5. 타일맵·반복 이미지의 늘어짐/이음새, 오브젝트 이미지의 배치 크기/종횡비, 텍스트의
   렌더링·내용 품질을 포함해 판정한다.
6. VLM finding을 `tile_surface`, `sprite_placement`, `ui_text`, `visual_presentation` 중 하나의
   구조화 수정 요청으로 분석한다. VLM이 제안한 경로는 실제 수정 가능 목록과 일치할 때만
   상위 파일 수정 계층에 전달한다.
7. 구조화 요청을 기존 공통 LLM provider와 체크리스트 수정기에 전달해 생성 프로젝트 파일에
   반영한다. 원본 VLM 응답과 분석된 `repair_directives`는 회차별 결과에 함께 남는다.
   타일은 Tilemap 셀 또는 Tiled Sprite의 반복 표현을, 크기는 Renderer·표현용 자식·UI
   RectTransform만 수정하며 루트 물리 오브젝트는 보존한다. 텍스트 수정은 문자열·폰트
   fallback·Text/TMP·UI layout으로 한정한다.
8. Unity 컴파일·Play Mode·기능 체크리스트를 다시 통과한 경우에만 재캡처한다.
9. 최초 비교를 포함해 최대 3회 실행한 뒤 최종 검증이 프로젝트를 다시 검사하고 ZIP을 만든다.

컴파일 또는 기능 검증을 깨뜨린 수정은 해당 파일을 원본 내용으로 되돌린다. 테스트, 패키지,
ProjectSettings는 수정 대상이 아니다.

## 실행 모드

기존 실행과 비용을 보호하기 위해 기본값은 비활성이다.

```powershell
# VLM 검증 포함
uv run --locked python -m mainflow.run_flow `
  --visual-validation `
  --image-style "Pixel Art" --mood-style "Fantasy" `
  --genre "플랫포머" --viewpoint "사이드뷰" `
  --condition "플레이어가 보석을 모아 목적지에 도달한다."

# 환경 변수로 켜져 있어도 이번 실행만 생략
uv run --locked python -m mainflow.run_flow `
  --skip-visual-validation `
  --image-style "Pixel Art" --mood-style "Fantasy" `
  --genre "플랫포머" --viewpoint "사이드뷰" `
  --condition "플레이어가 보석을 모아 목적지에 도달한다."
```

환경 변수 방식은 `MAINFLOW_VISUAL_VALIDATION=1`이며,
`MAINFLOW_VISUAL_VALIDATION_ATTEMPTS`는 1~3만 허용한다.
LocalWeb의 새 Generate 옵션에서는 시각 검증이 기본으로 켜져 있다. 톱니바퀴에서 끄면
`--skip-visual-validation`으로 실행하고 `mode=disabled`, `status=skipped`를 기록한다.
VLM 판독 기본값은 `Codex CLI`이며, 목표 이미지 생성 제공자는 별도로 설정해야 한다.
CLI에서 시각 비교를 사용하려면 `--visual-validation`을 명시한다.

### 이미지·사운드 없는 게임 테스트

다음 모드는 운영 그래프의 Edge를 변경하지 않는 별도 그래프다.

```powershell
uv run --locked python -m mainflow.run_flow `
  --game-test `
  --image-style "Pixel Art" --mood-style "Fantasy" `
  --genre "플랫포머" --viewpoint "사이드뷰" `
  --condition "플레이어가 보석을 모아 목적지에 도달한다."
```

실행 순서는 `모듈 합성 → Unity 컴파일 → 기능 체크리스트 → 시각 체크리스트`다.
`generate_image`, `generate_sound`, 이미지·사운드 검증, `apply_assets_to_game`은 등록되지 않는다.
시각 검증이 필수이므로 `--game-test`와 `--skip-visual-validation`은 함께 사용할 수 없다.

## 모델과 검증 전용 목표 이미지 생성기

- 기본 VLM provider: `LLM_VISUAL_VALIDATION_PROVIDER=codex_cli` (로그인된 Codex CLI 사용)
- LocalAI로 명시적으로 전환할 때의 기본 모델 이름: `qwen3-vl-4b-instruct-q4-k-m`
- 출력 상한: `LLM_VISUAL_VALIDATION_MAX_TOKENS=768` (허용 범위 256~2048)
- 응답 형식 재시도: `LLM_VISUAL_VALIDATION_RESPONSE_ATTEMPTS=2` (허용 범위 1~3)
- 교체: `LLM_VISUAL_VALIDATION_MODEL`과 provider를 바꾼다. 현재 이미지 content block은
  `local` 또는 `openai` provider를 지원한다.
- 전송 형식: 기존 `LLMSettings`와 OpenAI-compatible provider의 multimodal content block을 사용한다.
- 코드 수정 LLM: 기존 `LLM_FEATURE_CHECKLIST_REPAIR_PROVIDER` 또는
  `MAINFLOW_FEATURE_PROVIDER` 설정을 그대로 사용한다.

Qwen3-VL은 이미지를 **판독**하고, 목표 화면은 `RunNodeLLMVisualTargetGenerator`가
`run_node_llm(output="image")`로 만든다. 기본 별칭은 `sd_turbo`이며 다음 값만 사용한다.

- `MAINFLOW_VISUAL_TARGET_AI=sd_turbo`
- `MAINFLOW_VISUAL_TARGET_SIZE=512x288`
- `MAINFLOW_VISUAL_TARGET_STEPS=2`

이 경로는 `MAINFLOW_IMAGE_BACKEND`, `mainflow/image_backends.py`, `image_draft`, 에셋 manifest를
읽거나 수정하지 않는다. 생성 원본과 고정 비교본은 모두 `validation` category에 기록되며 Unity
에셋 적용기의 입력으로 전달되지 않는다. 따라서 기존 게임 에셋 이미지 생성 기능과 독립적이다.

LocalAI에는 `LocalAI/preload-visual.yaml`을 선택한다. 이 구성은 코드 모델과 VLM을 모두
등록하고, 활성 backend를 한 번에 하나만 유지하여 VRAM을 공유한다.

```powershell
$env:LOCALAI_PRELOAD_MODELS_CONFIG = "/configuration/preload-visual.yaml"
docker compose -f compose.yaml -f LocalAI/compose.yaml up -d --force-recreate Local-AIModel
```

## Unity와 Docker 제한

캡처 프로세스는 `-nographics`를 사용하지 않는다. 기본 `compose.yaml`의 mainflow 컨테이너에는
Unity Editor와 그래픽 세션이 없으므로 실제 캡처를 실행할 수 없다. LocalWeb 전용 Compose는
Unity Linux Editor, WebGL Build Support와 Xvfb를 포함하며, 컨테이너에서 Unity 라이선스를
활성화하면 같은 캡처 명령을 Docker 안에서 실행한다. 호스트 Python 실행 방식에서는
`UNITY_EDITOR_PATH`가 설정된 호스트 Editor를 사용한다. VLM은 LocalAI Docker에서 독립적으로
실행할 수 있다.

## 결과 파일

- `validation/visual_validation_result.json`: 모드, 상태, 모델, 회차별 점수/finding/수정 파일과
  선택적 초 단위 `timing_seconds`. `review`는 VLM 판독만, `repair_and_validation`은
  Codex 수정과 Unity 씬 재생성·컴파일 검증을 포함한다.
- `validation/visual_target_source_*.png`: `run_node_llm`이 만든 검증 전용 원본
- `validation/visual/target.png`: 목표 화면
- `validation/visual/initial.png`: VLM 수정 전 최초 Unity 실제 캡처
- `validation/visual/vlm_round_01.png`: 1차 VLM 수정 후 재캡처
- `validation/visual/vlm_round_02.png`: 2차 VLM 수정 후 재캡처
- `validation/visual/vlm_round_03.png`: 3차 VLM 수정 후 최종 재캡처

`MAINFLOW_VISUAL_VALIDATION_ATTEMPTS=3`은 최초 캡처를 제외한 수정 횟수다. 따라서 최대
실행에서는 최초·1차·2차·3차의 화면 4장과 각 화면의 VLM 체크리스트 결과가 남는다. 실험처럼
중간 통과 여부와 관계없이 모든 화면을 기록해야 할 때는
`MAINFLOW_VISUAL_VALIDATION_FORCE_ROUNDS=1`을 사용한다.

비활성 실행도 `visual_validation_result.json`에 `mode=disabled`, `status=skipped`를 남긴다.

## 읽기 전용 Visual Quality Report

목표 이미지 비교와 자동 수정이 필요하지 않고, 완성된 게임의 UI·스프라이트·애니메이션을
보고서로만 평가하려면 별도 옵션을 사용한다.

```powershell
uv run --locked python -m mainflow.run_flow `
  --skip-visual-validation `
  --visual-quality-report `
  --image-style "Pixel Art" --mood-style "Fantasy" `
  --genre "뱀서류" --viewpoint "탑다운" `
  --condition "플레이어가 몰려오는 적을 피하며 성장한다."
```

이 모드는 다음 순서로 실행한다.

1. Unity Play Mode에서 3초·5초·10초 화면을 캡처한다.
2. 테스트 입력으로 위·오른쪽·아래·왼쪽을 적용하고 방향당 7장, 총 28장의 연속 프레임을
   캡처한다.
3. 총 31장과 `Visual Quality Checklist.md`, 사용자 요청을 VLM에 전달한다.
4. UI, Sprites & Tiles, Sprite Animation Continuity를 1~5점으로 평가한다. Sprites & Tiles에는
   타일맵·반복 이미지 크기와 오브젝트 배치 크기·종횡비가, UI Text에는 텍스트 렌더링·내용
   품질이 별도 항목으로 포함된다.
5. 가중 리커트 점수, 100점 환산 점수, finding, 구조화 `repair_directives`와 근거 캡처를
   JSON·HTML로 저장한다.
6. 평가 전후 `Assets`, `Packages`, `ProjectSettings` 해시를 비교해 게임 소스가 수정되지
   않았음을 기록한다.

Quality Report 실행 자체는 계속 읽기 전용이다. 이후 `game_quality_validator` Node는 보고서의
`repair_directives`를 읽어 `presentation` finding으로 승격하며, 게임 제작기가 Codex CLI 또는
Claude Code이면 기존 CLI 파일 수정 계층에 전달한다. 따라서 VLM에는 파일 쓰기 권한이 없고,
상위 수정 계층만 Unity 소스를 바꾼 뒤 컴파일·Play Mode 검증을 수행한다. 수정 화면을 VLM으로
다시 확인하려면 자동 Visual Validation 재시도 또는 Quality Report 재실행이 필요하다.

이미 생성과 기능 검증을 마친 프로젝트는 전체 파이프라인을 다시 실행하지 않고 다음 명령으로
평가할 수 있다. 해당 프로젝트에는 이 버전의 `VisualQualityCaptureTests`가 포함되어 있어야 한다.

```powershell
uv run --locked python -m mainflow.run_visual_quality_report `
  --project-id 20261129_01
```

기능 검증을 통과하지 못한 보존 프로젝트도 화면 문제 조사를 위해 평가할 수 있다.
이 경우 보고서는 `scope=diagnostic`으로 표시되며 완성·플레이 가능성의 증거로 사용하지
않는다.

```powershell
uv run --locked python -m mainflow.run_visual_quality_report `
  --project-id 20261129_01 `
  --diagnostic
```

환경 변수는 다음과 같다.

- `MAINFLOW_VISUAL_QUALITY_REPORT=1`: 보고서 기능 활성화
- `LLM_VISUAL_QUALITY_PROVIDER`: 기본 `codex_cli`; `local`, `openai`, `vastai`로 변경 가능
- `LLM_VISUAL_QUALITY_MODEL`: 기본 `qwen3-vl-4b-instruct-q4-k-m`
- `MAINFLOW_CODEX_VISUAL_QUALITY_MODEL`: `codex_cli` 전용 모델. 미지정 시
  `MAINFLOW_CODEX_MODEL`, 기본 `gpt-5.6-luna`를 사용
- `LLM_VISUAL_QUALITY_TIMEOUT_SECONDS`: 시각 품질 평가 시간 제한. 기본 1200초
- `LLM_VISUAL_QUALITY_MAX_TOKENS`: 기본 4096, 허용 범위 1024~8192
- `LLM_VISUAL_QUALITY_RESPONSE_ATTEMPTS`: JSON 형식 재시도, 기본 2회

현재 ChatGPT 로그인을 Codex VLM으로 사용하려면 다음과 같이 설정한다.

```powershell
$env:LLM_VISUAL_QUALITY_PROVIDER = "codex_cli"
# 선택 설정
$env:MAINFLOW_CODEX_VISUAL_QUALITY_MODEL = "gpt-5.6-luna"
```

이 경로는 `codex login status`에 표시되는 ChatGPT 인증을 사용한다. 프로젝트의
OpenAI·Gemini·Vast.ai API 키는 Codex 자식 프로세스에 전달하지 않는다. 캡처는 임시
JPEG로 압축해 `codex exec --image`에 전달하고, `--output-schema`로 평가 JSON 형식을
강제하며, Codex의 작업 권한은 `read-only`로 제한한다.

`--visual-quality-report`는 기존 `--visual-validation`과 독립적이다. 두 기능을 함께 켤 수
있다. 둘 다 활성화하면 기존 목표 이미지 비교·수정이 끝난 후 Quality Report를 만든다.
Quality Report의 점수는 자동 수정이나 최종 통과 판정에 사용하지 않는다. 동일한 게임도
캡처 시점과 VLM 판단에 따라 점수가 달라질 수 있으므로 사람의 최종 검토를 대체하지 않는다.

추가 결과 파일은 다음과 같다.

- `validation/visual_quality/{run_id}/captures/*.png`: 정적 3장과 방향 전환 28장
- `validation/visual_quality/{run_id}/capture.log`: Unity Test Framework 캡처 로그
- `validation/visual_quality/{run_id}/report.json`: 점수, 항목별 근거, finding, 소스 무결성
- `validation/visual_quality/{run_id}/report.html`: 캡처와 결함 박스를 포함한 열람용 보고서

## 실제 통합 검증 기록

2026-11-29에 Windows Unity 6000.3.20f1과 ChatGPT 로그인 Codex CLI로 다음을
확인했다.

- Unity Play Mode에서 정적 3장과 네 방향 연속 프레임 28장, 총 31장 캡처 성공
- `codex exec --image`로 31장을 전달하고 `gpt-5.6-luna`로 시각 품질 평가 성공
- 당시 9개 루브릭 항목을 누락 없이 구조화 JSON으로 반환하고 finding 6개 생성
- 별도 OpenAI API 키와 LocalAI VLM 없이 현재 Codex ChatGPT 인증만 사용

2026-10-30에 Windows Unity 6000.3.20f1과 LocalAI v4.11.0에서 다음을 확인했다.

- Qwen3-VL Q4_K_M 본체와 Q8 vision projector 다운로드 및 해시 검증 완료
- workspace PNG 두 장을 넣은 `/v1/chat/completions` vision 요청 성공
- 공통 `VisualVLMReviewer`가 압축 JSON을 계약 형식으로 확장해 당시 VC01~VC10을 모두 반환
- Unity Play Mode에서 RenderTexture로 1280×720 화면 캡처 후 PNG 변환 성공
- 같은 Unity 캡처를 목표/현재 화면으로 비교한 결과: `passed`, 80점, finding 0개

실측 과정에서 긴 JSON의 무제한 생성이 300초를 넘는 문제가 있어 VLM 출력 상한을 추가했고,
로컬 모델의 `pass/fail/unknown/critical` 표현을 정식 계약 상태로 정규화했다. Unity
`ScreenCaptureModule` 참조 문제를 피하기 위해 캡처는 Core RenderTexture → PPM → Pillow PNG
경로를 사용한다. 통합 증거는 테스트 프로젝트의
`validation/visual/integration_test_result.json`과 ArtifactManager manifest에 기록된다.
