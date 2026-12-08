"""Shared data contracts for every agent in the game-generation workflow.

This module is the machine-readable source of truth.  Human-readable rules and
the agent input/output matrix live in ``docs/ContractRule.md``.
"""

from __future__ import annotations

from typing import Literal, NotRequired, TypedDict

ContractVersion = Literal["3.4.0"]
CONTRACT_VERSION: ContractVersion = "3.4.0"
MAX_APPROVED_FEATURES = 256

ImageStyle = Literal["Pixel Art", "Anime", "Cartoon", "Realistic", "Low Poly", "Custom"]
MoodStyle = Literal["Cyberpunk", "Medieval", "Modern", "Fantasy", "Horror", "Cozy"]
Viewpoint = Literal["사이드뷰", "탑다운", "쿼터뷰", "고정 화면"]
GameGenre = Literal[
    "플랫포머",
    "타워 디펜스",
    "카드",
    "비주얼 노벨",
    "육성 시뮬레이션",
    "뱀서류",
]
GenreProfile = Literal[
    "Platformer",
    "TowerDefense",
    "CardGame",
    "SurvivorLike",
    "VisualNovel",
    "RaisingSimulation",
]
AssetType = Literal["image", "sound"]
ImageAssetKind = Literal["sprite", "portrait", "ui", "tileset", "illustration", "background"]
SoundAssetKind = Literal["bgm", "sfx", "ui", "voice", "ambience"]
UnitySpriteMode = Literal["single", "multiple"]
UnityAudioLoadType = Literal["decompress_on_load", "compressed_in_memory", "streaming"]
AudioChannelMode = Literal["mono", "stereo"]
DraftStatus = Literal["pending", "generated", "failed"]
ValidationStatus = Literal["pending", "passed", "failed", "needs_revision"]
Severity = Literal["info", "warning", "error"]
ValidationTarget = Literal["game", "image", "sound", "integration"]
IntegrationStatus = Literal["pending", "integrated", "failed"]
ArtifactCategory = Literal["image", "sound", "game", "data", "validation"]


class ArtifactReference(TypedDict):
    contract_version: ContractVersion
    artifact_id: str
    project_id: str
    category: ArtifactCategory
    relative_path: str
    media_type: str
    size_bytes: int
    sha256: str
    created_at: str
    producer: str


# ---------------------------------------------------------------------------
# Domain payloads shared between agents
# ---------------------------------------------------------------------------
class GameFeature(TypedDict):
    feature_id: str
    description: str
    required: bool
    origin: NotRequired[Literal["user", "genre_inferred", "requirement_dependency"]]
    supports_feature_ids: NotRequired[list[str]]
    dependency_role: NotRequired[str]
    acceptance_criteria: NotRequired[str]
    checklist: NotRequired[FeatureChecklistSpec]


class FeatureChecklistSpec(TypedDict):
    preconditions: list[str]
    steps: list[str]
    expected_results: list[str]
    failure_signals: list[str]


class AssetRequirement(TypedDict):
    asset_id: str
    asset_type: AssetType
    purpose: str
    description: str
    required: bool


class ImageGenerationSpec(TypedDict):
    kind: ImageAssetKind
    width: int
    height: int
    transparent: bool
    sprite_mode: UnitySpriteMode
    pixels_per_unit: int
    tile_width: NotRequired[int]
    tile_height: NotRequired[int]
    columns: NotRequired[int]
    rows: NotRequired[int]


class SoundGenerationSpec(TypedDict):
    kind: SoundAssetKind
    audio_cue: str
    target_duration_seconds: float
    loop: bool
    channels: AudioChannelMode
    sample_rate_hz: int
    unity_load_type: UnityAudioLoadType
    mixer_group: str
    spatial_blend: float


class AssetGenerationItem(AssetRequirement):
    suggested_filename: str
    unity_binding_key: str
    generation_spec: ImageGenerationSpec | SoundGenerationSpec


class AssetGenerationRequest(TypedDict):
    contract_version: ContractVersion
    request_id: str
    source_design_id: str
    game_title: str
    genre: GenreProfile
    asset_type: AssetType
    image_style: ImageStyle
    mood_style: MoodStyle
    viewpoint: Viewpoint
    reference_image: ArtifactReference | None
    output_directory: str
    assets: list[AssetGenerationItem]


class GameSpec(TypedDict):
    title: str
    genre: GenreProfile
    viewpoint: Viewpoint
    features: list[GameFeature]
    mechanics: list[str]
    controls: dict[str, str]
    win_conditions: list[str]
    lose_conditions: list[str]
    target_engine: Literal["Unity"]
    asset_requirements: list[AssetRequirement]


class GeneratedGameModule(TypedDict):
    module_id: str
    feature_id: str
    feature_description: str
    class_name: str
    source_code: str
    source_sha256: str
    implementation_plan: NotRequired[dict[str, object]]
    requirement_contract: NotRequired[dict[str, str]]


class ImplementationSystem(TypedDict):
    system_id: str
    module_ids: list[str]
    depends_on: list[str]
    responsibilities: list[str]


class PlannedContent(TypedDict):
    archetype: str
    count: int
    purpose: str


class PlaytestScenario(TypedDict):
    scenario_id: str
    title: str
    steps: list[str]
    assertions: list[str]


class GameImplementationPlan(TypedDict):
    plan_version: Literal["1.0.0"]
    complexity_tier: Literal["advanced_prototype"]
    minimum_session_minutes: int
    core_loop_phases: list[str]
    systems: list[ImplementationSystem]
    content: list[PlannedContent]
    ui_screens: list[str]
    playtest_scenarios: list[PlaytestScenario]


class BlueprintContentDirective(TypedDict):
    archetype: str
    count: int
    purpose: str


class BlueprintEntity(TypedDict):
    entity_id: str
    display_name: str
    archetype: str
    position_x: float
    position_y: float
    scale_x: float
    scale_y: float
    color_hex: str
    behavior_tags: list[str]


class BlueprintProgressionOption(TypedDict):
    option_id: str
    display_name: str
    description: str
    rarity: Literal["common", "rare", "epic", "legendary"]
    observable_stat_id: NotRequired[str]
    expected_stat_change: NotRequired[Literal["change", "increase", "decrease"]]


class GameBlueprint(TypedDict):
    blueprint_version: Literal["1.0.0"]
    blueprint_id: str
    source: Literal["deterministic", "local", "gemini"]
    title: str
    summary: str
    scene_width: float
    scene_height: float
    background_color_hex: str
    core_loop: list[str]
    content: list[BlueprintContentDirective]
    entities: list[BlueprintEntity]
    progression_options: list[BlueprintProgressionOption]
    ui_labels: list[str]


class ExperienceCurve(TypedDict):
    opening: str
    midgame: str
    endgame: str


class GameDirectorDesign(TypedDict):
    design_version: Literal["2.0.0"]
    title: str
    player_experience: str
    target_play_minutes: int
    differentiators: list[str]
    experience_curve: ExperienceCurve
    win_conditions: list[str]
    lose_conditions: list[str]


class StatTuning(TypedDict):
    stat_id: str
    initial: float
    minimum: float
    maximum: float
    unit: str


class EventConnection(TypedDict):
    event_id: str
    producer: str
    consumers: list[str]
    payload: list[str]


class SystemDesign(TypedDict):
    design_version: Literal["2.0.0"]
    player_states: list[str]
    player_abilities: list[str]
    enemy_states: list[str]
    combat_formulas: list[str]
    resources: list[str]
    progression: list[str]
    save_data: list[str]
    event_connections: list[EventConnection]
    stats: list[StatTuning]


class ContentDefinition(TypedDict):
    content_id: str
    role: str
    count: int
    stats: list[ContentStat]
    behaviors: list[str]


class ContentStat(TypedDict):
    stat_id: str
    value: float


class ContentPlan(TypedDict):
    plan_version: Literal["2.0.0"]
    enemies: list[ContentDefinition]
    obstacles: list[ContentDefinition]
    rewards: list[ContentDefinition]
    stages: list[str]
    final_goal: str


class LevelPlatform(TypedDict):
    platform_id: str
    role: Literal["ground", "landing", "moving", "wall", "goal"]
    x: float
    y: float
    width: float
    height: float


class LevelPlacement(TypedDict):
    placement_id: str
    archetype: str
    x: float
    y: float


class LevelZone(TypedDict):
    zone_id: str
    title: str
    purpose: Literal["tutorial", "challenge", "mastery"]
    challenge: str
    reward: str
    difficulty: int
    required_mechanics: list[str]
    start_x: float
    end_x: float
    checkpoint: LevelPlacement | None
    platforms: list[LevelPlatform]
    hazards: list[LevelPlacement]
    enemies: list[LevelPlacement]
    collectibles: list[LevelPlacement]


class LevelPlan(TypedDict):
    plan_version: Literal["2.0.0"]
    genre: GenreProfile
    player_spawn: LevelPlacement
    goal: LevelPlacement
    zones: list[LevelZone]
    safe_start_seconds: float
    camera_orthographic_size: float
    max_horizontal_gap: float
    max_step_up: float
    minimum_landing_width: float


class BalancePlan(TypedDict):
    plan_version: Literal["2.0.0"]
    stats: list[StatTuning]
    formulas: list[str]
    difficulty_curve: list[str]
    reward_costs: list[str]


class PresentationCue(TypedDict):
    cue_id: str
    trigger: str
    visual_feedback: str
    audio_asset_id: str


class UiTheme(TypedDict):
    visual_direction: str
    palette: list[str]
    typography: str
    panel_style: str


class UiLayoutRegion(TypedDict):
    region_id: str
    anchor: str
    purpose: str
    visible_data: list[str]


class UiScreenRequirement(TypedDict):
    screen_id: str
    purpose: str
    required_elements: list[str]
    activation_condition: str


class PresentationPlan(TypedDict):
    plan_version: Literal["2.0.0"]
    ui_screens: list[str]
    state_transitions: list[str]
    feedback_cues: list[PresentationCue]
    camera_effects: list[str]
    particle_requests: list[str]
    animation_requests: list[str]
    required_image_asset_ids: list[str]
    required_sound_asset_ids: list[str]
    ui_theme: UiTheme
    hud_layout: list[UiLayoutRegion]
    screen_requirements: list[UiScreenRequirement]


class ValidationRule(TypedDict):
    rule_id: str
    description: str
    required: bool


class ValidationPlan(TypedDict):
    plan_version: Literal["2.0.0"]
    scenarios: list[PlaytestScenario]
    rules: list[ValidationRule]
    required_scene_objects: list[str]
    required_feature_bindings: list[str]


class ImplementationTask(TypedDict):
    task_id: str
    category: Literal[
        "design_review",
        "module_reuse",
        "code_generation",
        "content_configuration",
        "level_assembly",
        "ui_binding",
        "project_generation",
        "project_context_review",
        "unity_validation",
        "quality_evaluation",
        "packaging",
    ]
    description: str
    dependencies: list[str]
    acceptance_criteria: list[str]
    max_attempts: int
    attempts: int
    status: Literal["pending", "running", "passed", "failed"]
    evidence: list[str]
    last_error: str | None


class ImplementationTaskPlan(TypedDict):
    plan_version: Literal["1.0.0"]
    genre: GenreProfile
    time_budget_seconds: int
    tasks: list[ImplementationTask]


class DesignV2Bundle(TypedDict):
    game_design: GameDirectorDesign
    system_design: SystemDesign
    content_plan: ContentPlan
    level_plan: LevelPlan
    balance_plan: BalancePlan
    presentation_plan: PresentationPlan
    validation_plan: ValidationPlan


class PlaytestMetrics(TypedDict):
    completed: bool
    elapsed_seconds: float
    deaths: int
    stuck_seconds: float
    last_reached_zone: str
    failed_transition: str
    unused_requested_features: list[str]
    passed_scenarios: list[str]
    passed_transitions: list[str]
    validation_failures: list[str]


class QualityMetric(TypedDict):
    metric_id: str
    score: float
    maximum: float
    passed: bool
    evidence: str


class GameQualityReport(TypedDict):
    report_version: Literal["1.0.0"]
    score: float
    threshold: float
    passed: bool
    metrics: list[QualityMetric]
    problems: list[str]
    telemetry: PlaytestMetrics


class GameLogicDesign(TypedDict):
    contract_version: ContractVersion
    design_id: str
    game_spec: GameSpec
    common_modules: list[str]
    genre_modules: list[str]
    selected_modules: list[str]
    unsupported_mechanics: list[str]
    generated_modules: list[GeneratedGameModule]
    implementation_plan: GameImplementationPlan
    implementation_tasks: ImplementationTaskPlan
    game_blueprint: GameBlueprint
    design_v2: DesignV2Bundle
    quality_report: NotRequired[GameQualityReport]
    codex_harness_requirements: NotRequired[list[str]]
    agent_harness_mode: NotRequired[Literal["whole_project"]]
    agent_harness_feature_requirements: NotRequired[list[GameFeature]]
    agent_harness_template_modules: NotRequired[list[str]]


class ParsedRequest(TypedDict):
    contract_version: ContractVersion
    image_style: ImageStyle
    mood_style: MoodStyle
    genre: GameGenre
    viewpoint: Viewpoint
    condition: str
    custom_image: ArtifactReference | None


class FeatureRequirement(TypedDict):
    feature_id: str
    name: str
    description: str
    source_text: str
    acceptance_items: NotRequired[list[str]]
    origin: NotRequired[Literal["user", "genre_inferred", "requirement_dependency"]]
    rationale: NotRequired[str]
    acceptance_criteria: NotRequired[str]
    checklist: NotRequired[FeatureChecklistSpec]
    supports_feature_ids: NotRequired[list[str]]
    dependency_role: NotRequired[
        Literal[
            "prerequisite_state",
            "required_actor",
            "runtime_binding",
            "interaction_consequence",
            "player_feedback",
            "failure_recovery",
            "genre_core",
        ]
    ]
    implementation_kind: NotRequired[
        Literal[
            "reuse_module",
            "configure_existing",
            "scene_binding",
            "design_constraint",
            "generate_code",
            "validation_only",
        ]
    ]
    target_mechanics: NotRequired[list[str]]


class AnalysisResult(TypedDict):
    contract_version: ContractVersion
    analysis_id: str
    condition_summary: str
    features: list[FeatureRequirement]


class LogicAnalysis(TypedDict):
    contract_version: ContractVersion
    logic_analysis_id: str
    genre: GameGenre
    viewpoint: Viewpoint
    mood_style: MoodStyle
    core_loop: str
    features: list[FeatureRequirement]
    criteria: list[ValidationCriterion]


class ValidationCriterion(TypedDict):
    criterion_id: str
    target: ValidationTarget
    description: str
    required: bool
    verification_kind: NotRequired[Literal["asset_binding"]]
    asset_ids: NotRequired[list[str]]


class ValidationCheckResult(TypedDict):
    criterion_id: str
    passed: bool
    message: str


class ValidationIssueRequired(TypedDict):
    code: str
    severity: Severity
    message: str


class ValidationIssue(ValidationIssueRequired, total=False):
    target_id: str


class ImageAsset(TypedDict):
    asset_id: str
    name: str
    kind: ImageAssetKind
    unity_binding_key: str
    artifact: ArtifactReference
    file_format: str
    width: int
    height: int
    prompt: str


class ImageDraft(TypedDict):
    contract_version: ContractVersion
    draft_id: str
    status: DraftStatus
    assets: list[ImageAsset]
    missing_required_asset_ids: list[str]
    notes: list[str]
    # Style the images were drawn and post-processed in. Differs from the request's
    # image_style when an attached reference image's analyzed style took priority.
    effective_image_style: NotRequired[ImageStyle]


class SoundAssetRequired(TypedDict):
    asset_id: str
    name: str
    kind: SoundAssetKind
    unity_binding_key: str
    artifact: ArtifactReference
    file_format: str
    duration_seconds: float
    loop: bool
    mixer_group: str
    prompt: str


class SoundAsset(SoundAssetRequired, total=False):
    provider: str  # "procedural" marks a fallback placeholder that needs human review


class SoundDraft(TypedDict):
    contract_version: ContractVersion
    draft_id: str
    status: DraftStatus
    assets: list[SoundAsset]
    missing_required_asset_ids: list[str]
    notes: list[str]


class GameLogicDraft(TypedDict):
    contract_version: ContractVersion
    draft_id: str
    status: DraftStatus
    engine: str
    entry_scene: str | None
    diagnostic_compile_passed: NotRequired[bool]
    source_artifacts: list[ArtifactReference]
    required_image_asset_ids: list[str]
    required_sound_asset_ids: list[str]
    notes: list[str]


class GameValidationResult(TypedDict):
    contract_version: ContractVersion
    status: ValidationStatus
    asset_generation_ready: NotRequired[bool]
    checks: list[ValidationCheckResult]
    issues: list[ValidationIssue]


class AssetValidationSpec(TypedDict):
    contract_version: ContractVersion
    spec_id: str
    image_criteria: list[ValidationCriterion]
    sound_criteria: list[ValidationCriterion]


class ValidatedAsset(TypedDict):
    asset_id: str
    asset_type: AssetType
    unity_binding_key: str
    artifact: ArtifactReference
    file_format: str


class ValidatedAssetManifest(TypedDict):
    manifest_version: Literal["1.0.0"]
    contract_version: ContractVersion
    assets: list[ValidatedAsset]


class ImageValidationResult(TypedDict):
    contract_version: ContractVersion
    status: ValidationStatus
    checks: list[ValidationCheckResult]
    issues: list[ValidationIssue]
    validated_asset_ids: list[str]
    validated_assets: NotRequired[ValidatedAssetManifest]


class SoundValidationResult(TypedDict):
    contract_version: ContractVersion
    status: ValidationStatus
    checks: list[ValidationCheckResult]
    issues: list[ValidationIssue]
    validated_asset_ids: list[str]
    validated_assets: NotRequired[ValidatedAssetManifest]
    fallback_asset_ids: NotRequired[list[str]]


class AssetBindingEntry(TypedDict):
    asset_id: str
    asset_type: AssetType
    kind: str
    unity_binding_key: str
    unity_path: str
    required: bool
    sprite_mode: str
    pixels_per_unit: int
    transparent: bool
    tile_width: int
    tile_height: int
    columns: int
    rows: int
    loop: bool
    unity_load_type: str
    mixer_group: str
    spatial_blend: float
    audio_cue: str  # gameplay event that plays a sound; empty for images
    # Tilesets only: separate top-left ground tile repeated on platforms.
    surface_tile_path: NotRequired[str]
    # Fraction of the surface tile above its solid ground edge.
    surface_top_inset: NotRequired[float]
    # Tilesets only: fill tile repeated under the surface on thick ground.
    surface_fill_path: NotRequired[str]
    # Stage background only: original plus mirrored copy, repeatable without seams.
    scroll_tile_path: NotRequired[str]
    # Character animation sheet and state metadata, staged after image validation.
    animation_sheet_path: NotRequired[str]
    animation_metadata_path: NotRequired[str]


class AssetBindingManifest(TypedDict):
    binding_version: Literal["1.0.0"]
    contract_version: ContractVersion
    image_style: ImageStyle
    entries: list[AssetBindingEntry]
    missing_required_asset_ids: list[str]
    suppressed_placeholder_image_asset_ids: NotRequired[list[str]]
    warnings: list[str]


class IntegratedGame(TypedDict):
    contract_version: ContractVersion
    status: IntegrationStatus
    entry_artifact: ArtifactReference | None
    game_artifacts: list[ArtifactReference]
    applied_image_asset_ids: list[str]
    applied_sound_asset_ids: list[str]
    suppressed_placeholder_image_asset_ids: NotRequired[list[str]]
    notes: list[str]
    asset_binding_manifest: NotRequired[ArtifactReference]


class FinalValidationResult(TypedDict):
    evidence: NotRequired[list[ArtifactReference]]
    entry_artifact: NotRequired[ArtifactReference | None]
    contract_version: ContractVersion
    status: ValidationStatus
    checks: list[ValidationCheckResult]
    issues: list[ValidationIssue]


class GameValidatorAIRequirement(TypedDict):
    requirement: str
    status: Literal["satisfied", "partial", "missing", "unverifiable"]
    evidence: list[str]


class GameValidatorAIFinding(TypedDict):
    severity: Severity
    category: Literal[
        "requirement",
        "gameplay",
        "progression",
        "balance",
        "content",
        "presentation",
        "integration",
        "evidence",
    ]
    message: str
    evidence: list[str]
    recommendation: str


class GameValidatorAIResult(TypedDict):
    report_version: Literal["1.0.0"]
    contract_version: ContractVersion
    status: Literal["passed", "needs_revision", "failed"]
    score: float
    summary: str
    requirement_coverage: list[GameValidatorAIRequirement]
    findings: list[GameValidatorAIFinding]
    strengths: list[str]
    limitations: list[str]
    inspected_files: list[str]
    provider: str
    model: str
    attempts: int
    turns: int
    tool_calls: list[str]


class VisualChecklistResult(TypedDict):
    criterion_id: str
    status: Literal["passed", "failed", "unverifiable"]
    message: str
    evidence: list[str]


class VisualValidationFinding(TypedDict):
    severity: Literal["warning", "error"]
    criterion_id: str
    message: str
    recommendation: str
    suggested_files: list[str]
    action: NotRequired[Literal["regenerate_asset", "adjust_placement"]]
    asset_id: NotRequired[str]


class VisualRepairDirective(TypedDict):
    directive_id: str
    criterion_id: str
    category: Literal["tile_surface", "sprite_placement", "ui_text", "visual_presentation"]
    severity: Literal["warning", "error"]
    problem: str
    required_change: str
    target_files: list[str]
    protected_systems: list[str]
    evidence: NotRequired[list[str]]
    action: NotRequired[Literal["regenerate_asset", "adjust_placement"]]
    asset_id: NotRequired[str]


class VisualValidationAttempt(TypedDict):
    attempt: int
    status: Literal["passed", "needs_revision", "failed"]
    score: float
    summary: str
    screenshot: ArtifactReference | None
    checklist_results: list[VisualChecklistResult]
    findings: list[VisualValidationFinding]
    repair_directives: NotRequired[list[VisualRepairDirective]]
    regeneration_requests: NotRequired[list[VisualRepairDirective]]
    placement_requests: NotRequired[list[VisualRepairDirective]]
    regenerated_asset_ids: NotRequired[list[str]]
    modified_files: list[str]
    compile_passed: bool | None
    feature_checklist_passed: bool | None
    timing_seconds: NotRequired[dict[str, float]]
    token_usage: NotRequired[dict[str, dict[str, int]]]


class VisualQualityCriterionResult(TypedDict):
    id: str
    category: str
    name: str
    weight: float
    rating: float
    reason: str
    evidence: list[str]


class VisualQualityFinding(TypedDict, total=False):
    id: str
    criterion_id: str
    severity: Literal["low", "medium", "high"]
    message: str
    recommendation: str
    evidence: list[str]
    box: dict[str, object]


class VisualQualityReport(TypedDict, total=False):
    report_version: Literal["1.0.0"]
    status: Literal["completed", "failed", "skipped"]
    scope: Literal["validated_game", "diagnostic"]
    run_id: str
    project_id: str
    provider: str
    model: str
    score: float
    weighted_likert: float
    evaluated_weight_percent: float
    category_scores: dict[str, float]
    summary: str
    criteria: list[VisualQualityCriterionResult]
    mood: dict[str, object]
    findings: list[VisualQualityFinding]
    repair_directives: list[VisualRepairDirective]
    captures: list[dict[str, object]]
    source_integrity: dict[str, object]
    limitations: list[str]


class VisualValidationResult(TypedDict):
    report_version: Literal["1.0.0"]
    contract_version: ContractVersion
    mode: Literal["enabled", "disabled"]
    review_mode: NotRequired[Literal["checklist", "legacy"]]
    status: Literal["passed", "failed", "skipped"]
    model: str
    max_attempts: int
    max_repair_rounds: NotRequired[int]
    attempts: list[VisualValidationAttempt]
    target_image: ArtifactReference | None
    summary: str
    scope: NotRequired[Literal["validated_game", "diagnostic"]]
    limitations: NotRequired[list[str]]
    ui_readability: NotRequired[dict[str, object]]
    quality_report: NotRequired[ArtifactReference]
    quality_report_html: NotRequired[ArtifactReference]
    timing_seconds: NotRequired[dict[str, float]]


# ---------------------------------------------------------------------------
# LangGraph shared state
# total=False is intentional because the graph fills fields incrementally.
# ---------------------------------------------------------------------------
class WorkflowState(TypedDict, total=False):
    image_style: ImageStyle
    mood_style: MoodStyle
    genre: GameGenre
    viewpoint: Viewpoint
    condition: str
    custom_image_path: str
    project_id: str
    parsed_request: ArtifactReference
    analysis: ArtifactReference
    logic_analysis: ArtifactReference
    image_asset_request: ArtifactReference
    sound_asset_request: ArtifactReference
    image_draft: ArtifactReference
    game_logic_draft: ArtifactReference
    sound_draft: ArtifactReference
    game_validation_result: ArtifactReference
    asset_validation_spec: ArtifactReference
    image_validation_result: ArtifactReference
    sound_validation_result: ArtifactReference
    integrated_game: ArtifactReference
    visual_validation_result: ArtifactReference
    final_validation_result: ArtifactReference
    game_validator_ai_result: ArtifactReference


# ---------------------------------------------------------------------------
# Agent boundary contracts
# An agent receives the declared input view of WorkflowState and returns only
# the declared patch.  Extra state keys may exist at runtime and are ignored.
# ---------------------------------------------------------------------------
class UserInputAgentInput(TypedDict, total=False):
    image_style: ImageStyle
    mood_style: MoodStyle
    genre: GameGenre
    viewpoint: Viewpoint
    condition: str
    custom_image_path: str


class UserInputAgentOutput(TypedDict):
    image_style: ImageStyle
    mood_style: MoodStyle
    genre: GameGenre
    viewpoint: Viewpoint
    condition: str
    custom_image_path: NotRequired[str]


class ParseInputAgentInput(TypedDict):
    image_style: ImageStyle
    mood_style: MoodStyle
    genre: GameGenre
    viewpoint: Viewpoint
    condition: str
    custom_image_path: NotRequired[str]


class ParseInputAgentOutput(TypedDict):
    project_id: str
    parsed_request: ArtifactReference


class AnalysisAgentInput(TypedDict):
    project_id: str
    parsed_request: ArtifactReference


class AnalysisAgentOutput(TypedDict):
    analysis: ArtifactReference


class LogicAnalysisAgentInput(TypedDict):
    project_id: str
    parsed_request: ArtifactReference
    analysis: ArtifactReference


class LogicAnalysisAgentOutput(TypedDict):
    logic_analysis: ArtifactReference


class GenerateImageAgentInput(TypedDict):
    project_id: str
    parsed_request: ArtifactReference
    analysis: ArtifactReference
    logic_analysis: ArtifactReference
    image_asset_request: ArtifactReference
    game_logic_draft: NotRequired[ArtifactReference]
    game_validation_result: NotRequired[ArtifactReference]


class GenerateImageAgentOutput(TypedDict):
    image_draft: ArtifactReference


class DesignGameLogicAgentInput(TypedDict):
    project_id: str
    parsed_request: ArtifactReference
    analysis: ArtifactReference
    logic_analysis: ArtifactReference


class DesignGameLogicAgentOutput(TypedDict):
    game_logic_draft: ArtifactReference
    image_asset_request: ArtifactReference
    sound_asset_request: ArtifactReference


class GenerateSoundAgentInput(TypedDict):
    project_id: str
    parsed_request: ArtifactReference
    analysis: ArtifactReference
    logic_analysis: ArtifactReference
    sound_asset_request: ArtifactReference
    game_logic_draft: NotRequired[ArtifactReference]
    game_validation_result: NotRequired[ArtifactReference]


class GenerateSoundAgentOutput(TypedDict):
    sound_draft: ArtifactReference


class ValidateGameAgentInput(TypedDict):
    project_id: str
    parsed_request: ArtifactReference
    logic_analysis: ArtifactReference
    game_logic_draft: ArtifactReference


class ValidateGameAgentOutput(TypedDict):
    game_validation_result: ArtifactReference


class AssetValidationSpecAgentInput(TypedDict):
    project_id: str
    parsed_request: ArtifactReference
    game_validation_result: ArtifactReference


class AssetValidationSpecAgentOutput(TypedDict):
    asset_validation_spec: ArtifactReference


class ValidateImageAgentInput(TypedDict):
    project_id: str
    parsed_request: ArtifactReference
    image_asset_request: ArtifactReference
    image_draft: ArtifactReference
    asset_validation_spec: NotRequired[ArtifactReference]


class ValidateImageAgentOutput(TypedDict):
    image_validation_result: ArtifactReference


class ValidateSoundAgentInput(TypedDict):
    project_id: str
    parsed_request: ArtifactReference
    sound_asset_request: ArtifactReference
    sound_draft: ArtifactReference
    asset_validation_spec: NotRequired[ArtifactReference]


class ValidateSoundAgentOutput(TypedDict):
    sound_validation_result: ArtifactReference


class ApplyAssetsAgentInput(TypedDict):
    project_id: str
    game_logic_draft: ArtifactReference
    image_asset_request: ArtifactReference
    sound_asset_request: ArtifactReference
    image_draft: ArtifactReference
    sound_draft: ArtifactReference
    image_validation_result: ArtifactReference
    sound_validation_result: ArtifactReference


class ApplyAssetsAgentOutput(TypedDict):
    integrated_game: ArtifactReference


class FinalValidationAgentInput(TypedDict):
    parsed_request: ArtifactReference
    game_logic_draft: ArtifactReference
    game_validation_result: ArtifactReference
    image_validation_result: ArtifactReference
    sound_validation_result: ArtifactReference
    project_id: str
    logic_analysis: ArtifactReference
    integrated_game: ArtifactReference
    visual_validation_result: ArtifactReference


class FinalValidationAgentOutput(TypedDict):
    final_validation_result: ArtifactReference
    game_validation_result: NotRequired[ArtifactReference]


class VisualValidationAgentInput(TypedDict):
    project_id: str
    parsed_request: ArtifactReference
    logic_analysis: ArtifactReference
    game_logic_draft: ArtifactReference
    game_validation_result: ArtifactReference
    image_draft: NotRequired[ArtifactReference]
    image_validation_result: NotRequired[ArtifactReference]
    integrated_game: NotRequired[ArtifactReference]


class VisualValidationAgentOutput(TypedDict):
    visual_validation_result: ArtifactReference
    image_draft: NotRequired[ArtifactReference]
    image_validation_result: NotRequired[ArtifactReference]
    integrated_game: NotRequired[ArtifactReference]


class GameValidatorAIAgentInput(TypedDict):
    project_id: str
    parsed_request: ArtifactReference
    logic_analysis: ArtifactReference
    game_logic_draft: ArtifactReference
    game_validation_result: ArtifactReference
    image_validation_result: ArtifactReference
    sound_validation_result: ArtifactReference
    integrated_game: ArtifactReference
    visual_validation_result: ArtifactReference
    final_validation_result: ArtifactReference


class GameValidatorAIAgentOutput(TypedDict):
    game_validator_ai_result: ArtifactReference
    final_validation_result: NotRequired[ArtifactReference]
