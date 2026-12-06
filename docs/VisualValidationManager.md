# Visual Validation Manager

버전: 2.1.0

## 기본 동작: Checklist 평가

시각 검증은 Unity 프로젝트의 **실제 Play Mode 화면 한 장**을 캡처해
`Visual Checklist.md`와 사용자 입력에 따라 평가한다. 목표 이미지를 생성하거나 VLM에
전달하지 않는다. 이미지 에셋 생성 백엔드는 이 검증과 별개로 유지된다.

1. Unity 컴파일을 확인한다. 기능 검증 옵션이 켜져 있으면 기능 체크리스트도 확인한다.
2. Unity Test Framework의 `VisualCaptureTests`로 `initial.png`를 캡처한다.
3. VLM에 캡처 한 장, 사용자 입력, `Visual Checklist.md`, 수정 가능 파일 목록을 전달한다.
4. VLM이 각 VC 항목의 `passed`·`failed`·`unverifiable`, 0~100점, 짧은 근거,
   최대 3개 finding과 수정 제안을 반환한다. 정지 화면으로 확인할 수 없는 동작은
   `unverifiable`이며 기능 검증을 대신하지 않는다.
5. finding을 `regenerate_asset`(이미지 재생성)과 `adjust_placement`(배치·표시 수정)로
   분리한다. 전자는 기존 이미지 요청서의 `asset_id`를 반드시 지정한다. 이미지 옵션이
   꺼져 있거나 실제 이미지 백엔드가 없으면 재생성을 실패로 기록한다.
6. 두 요청이 함께 있으면 **이미지 재생성 → Unity 에셋 재적용·씬 갱신 → 배치 수정**
   순서로 실행한다. 이미지는 기존 `MAINFLOW_IMAGE_BACKEND`로 생성하며 새 PNG와
   이미지 검증·바인딩 결과를 해당 프로젝트에 저장한다. 이미지를 새로 생성하지 않아도
   되는 문제는 Unity 파일 수정 계층으로만 전달한다. VLM 판독 자체에는 파일 쓰기 권한이 없다.
7. 수정 계층이 Unity 파일을 바꾼다. 씬 생성 코드를 고쳤으면 VLM 경로에서만
   `Bootstrap.unity`를 다시 생성한다. 컴파일과 활성화된 기능 체크리스트를 재검증하고
   실패한 수정은 되돌린다.
8. 새 화면을 캡처·평가한다. 수정은 최대 3회이며 `initial.png`,
   `vlm_round_01.png`~`vlm_round_03.png`를 남길 수 있다. 통과하면 일찍 종료한다.

`passed`는 **80점 이상**, `error` finding 없음, 필수 VC 항목 모두 통과가 필요하다.
점수와 항목별 판단은 VLM 결과이며, 기능 동작의 증거로 사용하지 않는다. 기능 검증이
실패한 프로젝트에서 계속 수행한 시각 평가는 진단용 결과로 표기한다.

## 실행

```powershell
uv run --locked python -m mainflow.run_flow `
  --visual-validation `
  --image-style "Pixel Art" --mood-style "Fantasy" `
  --genre "플랫포머" --viewpoint "사이드뷰" `
  --condition "플레이어가 보석을 모아 목적지에 도달한다."
```

기본 VLM 제공자는 로그인된 Codex CLI다. LocalWeb의 Generate 옵션에서 시각 검증을
끄면 VLM 판독·수정을 생략한다. 시각 검증이 켜져 있어도 **목표 이미지 모델/API 키를
설정할 필요가 없다.** 게임 에셋 이미지 생성에는 별도의 백엔드 설정이 필요할 수 있다.

| 환경 변수 | 기본값 | 의미 |
| --- | --- | --- |
| `MAINFLOW_VISUAL_VALIDATION` | `0` | CLI에서 시각 검증 활성화 |
| `MAINFLOW_VISUAL_REVIEW_MODE` | `checklist` | 기본 단일 캡처 평가 또는 `legacy` |
| `MAINFLOW_VISUAL_VALIDATION_ATTEMPTS` | `3` | 최대 수정 횟수(1~3) |
| `MAINFLOW_VISUAL_VALIDATION_FORCE_ROUNDS` | `0` | 실험에서 통과 후에도 정해진 회차 캡처 |
| `LLM_VISUAL_VALIDATION_PROVIDER` | `codex_cli` | VLM 제공자 |
| `LLM_VISUAL_VALIDATION_MODEL` | `builder` | Codex 선택 모델 또는 제공자 모델 |

`--game-test`는 이미지·사운드 에셋 생성 없이 게임 모듈, Unity 컴파일, 기능
체크리스트, 시각 체크리스트를 순서대로 검증하는 별도 그래프다.

## 결과와 계약

- `validation/visual_validation_result.json`: `review_mode=checklist`, 점수, VC별 결과,
  finding, `repair_directives`, 수정 파일, 검증 상태, 선택적 `timing_seconds`
- `validation/visual/initial.png`: 수정 전 실제 Unity 화면
- `validation/visual/vlm_round_01.png`~`vlm_round_03.png`: 각 수정 뒤 실제 화면
- `validation/visual/capture_runs/{run_id}/`: Unity Play Mode 캡처 테스트의 `results.xml`,
  `capture.log`, 원본 캡처를 보존한다. 캡처가 실패해도 테스트 실패 원인을 확인할 수 있다.
- `validation/visual/scene_rebuild_*.log`: 씬 생성 코드 수정 후 Unity 재생성 로그. Windows에서
  Editor가 로그를 잠시 점유해도 임시 디렉터리 삭제 오류로 수정이 중단되지 않도록 보존한다.
- `generated/images/visual_repair/round_XX/`: 회차별 재생성 PNG와 해당 스프라이트 시트.
- `validation/visual/round_XX/`: 재생성 후 이미지 초안·검증 결과의 불변 스냅샷.
- `game/asset_binding_manifest_visual.json`, `game/integrated_game_visual.json`:
  재생성된 이미지를 반영한 통합 계약과 Unity 프로젝트 바인딩.
- `target_image`: 기존 계약과의 호환을 위해 필드는 유지하지만 기본 모드에서는 `null`

`timing_seconds.review`는 VLM 판독 시간이고, `repair_and_validation`은 Codex 수정,
Unity 씬 재생성·컴파일·활성화된 기능 검증 시간이다. 전체 검증 시간에는 캡처와 초기
검증도 포함한다.
Codex CLI를 사용하면 각 회차의 `token_usage.review`와 `token_usage.repair`에
입력·캐시 입력·출력·추론 출력·전체 토큰 수를 기록한다. CLI가 사용량을 반환하지 않으면
추정치를 넣지 않고 해당 필드를 생략한다.

## Legacy: 목표 이미지 비교

과거 방식은 `MAINFLOW_VISUAL_REVIEW_MODE=legacy`를 명시했을 때만 사용한다.
이 모드는 별도 목표 이미지를 생성해 `target.png`에 저장하고, 목표·현재 화면 두 장과
`Visual Checklist Legacy.md`를 VLM에 전달한다. 기본 웹 설정에는 Legacy 목표 이미지
선택 항목을 표시하지 않는다. 세부 이력과 사용법은
[VisualValidationLegacy.md](VisualValidationLegacy.md)에 보존했다.

## 별도 Visual Quality Report

`--visual-quality-report`는 정적·연속 프레임을 평가하는 읽기 전용 보고서로,
이 시각 검증의 자동 수정 및 최종 통과 판정과 독립적이다.
