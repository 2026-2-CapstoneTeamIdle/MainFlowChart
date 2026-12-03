using System;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using TeamIdle.GameTemplate.Common;
using TeamIdle.GameTemplate.Core;
using TeamIdle.GameTemplate.Platformer;
using TeamIdle.GameTemplate.Prototype;
using TeamIdle.GameTemplate.SurvivorLike;
using TeamIdle.GameTemplate.TowerDefense;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;
using UnityEngine.UI;

namespace TeamIdle.GameTemplate.Editor
{
    // Host-owned tests: generated modules must not edit this file.
    [InitializeOnLoad]
    public static class RuntimeSmokeValidator
    {
        [Serializable]
        private sealed class PlaytestMetrics
        {
            public bool completed;
            public float elapsed_seconds;
            public int deaths;
            public float stuck_seconds;
            public string last_reached_zone = string.Empty;
            public string failed_transition = string.Empty;
            public List<string> unused_requested_features = new();
            public List<string> passed_scenarios = new();
            public List<string> passed_transitions = new();
            public List<string> validation_failures = new();
        }

        private const string Active = "TeamIdle.RuntimeSmoke.Active";
        private static double started;
        private static double deadline;
        private static int frames;
        private static bool failed;
        private static string failureDetail = string.Empty;
        private static Vector3 initialPosition;
        private static Vector3 phaseStartPosition;
        private static GameObject player;
        private static GameObject testWall;
        private static Rigidbody2D playerBody;
        private static SpriteRenderer animatedPlayerRenderer;
        private static Animator animatedPlayerAnimator;
        private static Sprite firstAnimationSprite;
        private static bool movingAnimationFrameChanged;
        private static AirDashModule airDash;
        private static WallClimbModule wallClimb;
        private static bool movementTest;
        private static bool airDashObserved;
        private static int traversalPhase;

        // Validation phases must keep advancing after a game pauses itself on clear/game-over.
        // Scaled game time freezes at Time.timeScale == 0 and previously turned a successful goal
        // transition into the generic runtime.timeout failure.
        private static float phaseStartedAt;
        private static ValidationPlan validationPlan;
        private static CollectibleSystemModule collectibleSystem;
        private static GoalSystemModule goalSystem;
        private static PrototypePlatformerStageController stageController;
        private static HealthComponent playerHealth;
        private static PrototypeCollectible[] collectibles = Array.Empty<PrototypeCollectible>();
        private static int collectibleIndex;
        private static int collectedBefore;
        private static PrototypeCheckpoint checkpoint;
        private static PrototypeHazard hazard;
        private static PrototypeGoal goalActor;
        private static bool compactPlatformer;
        private static float healthBeforeHazard;
        private static bool hazardContactStarted;
        private static bool hazardDamageObserved;
        private static float hazardTestStartedAt;
        private static readonly HashSet<string> PassedScenarios = new(StringComparer.Ordinal);
        private static readonly PlaytestMetrics Metrics = new();
        private static float runStartedAt;
        private static float routeGoalX;
        private static float routeBestX;
        private static float routeLastProgressAt;
        private static float routePreviousX;
        private static float routeTimeoutSeconds;
        private static readonly List<float> RouteObstacleXs = new();
        private static string activeGenre = string.Empty;
        private static Transform genreActor;
        private static Vector3 genreActorStart;
        private static float genreActorStartDistance;
        private static float genrePhaseStartedAt;
        private static bool genreCombatObserved;
        private static bool genreProgressionTriggered;
        private static int genreCurrencyAfterBuild;
        private static float genreEnemyHealthAtAttackStart;
        private static int genreExperienceAtAttackStart;
        private static int genreScenarioPhase;
        private static bool towerBuildMenuOpened;
        private static int towerBuildMenuOpenedFrame;
        private static float PhaseElapsed => Time.realtimeSinceStartup - phaseStartedAt;

        static RuntimeSmokeValidator()
        {
            if (SessionState.GetBool(Active, false))
            {
                started = EditorApplication.timeSinceStartup;
                deadline = started + 30;
                Application.logMessageReceived += OnLog;
                EditorApplication.update += Tick;
            }
        }

        public static void RunForBatch()
        {
            started = EditorApplication.timeSinceStartup;
            deadline = started + 30;
            frames = 0;
            failed = false;
            failureDetail = string.Empty;
            traversalPhase = 0;
            movementTest = false;
            animatedPlayerRenderer = null;
            animatedPlayerAnimator = null;
            firstAnimationSprite = null;
            movingAnimationFrameChanged = false;
            airDashObserved = false;
            validationPlan = null;
            activeGenre = string.Empty;
            genreActor = null;
            genreActorStartDistance = 0f;
            genrePhaseStartedAt = 0f;
            genreCombatObserved = false;
            genreProgressionTriggered = false;
            genreCurrencyAfterBuild = -1;
            genreEnemyHealthAtAttackStart = -1f;
            genreExperienceAtAttackStart = -1;
            genreScenarioPhase = 0;
            towerBuildMenuOpened = false;
            towerBuildMenuOpenedFrame = -1;
            collectibleSystem = null;
            goalSystem = null;
            stageController = null;
            playerHealth = null;
            collectibles = Array.Empty<PrototypeCollectible>();
            collectibleIndex = 0;
            hazardContactStarted = false;
            hazardDamageObserved = false;
            hazardTestStartedAt = 0f;
            compactPlatformer = false;
            PassedScenarios.Clear();
            Metrics.completed = false;
            Metrics.elapsed_seconds = 0f;
            Metrics.deaths = 0;
            Metrics.stuck_seconds = 0f;
            Metrics.last_reached_zone = "spawn";
            Metrics.failed_transition = string.Empty;
            Metrics.unused_requested_features.Clear();
            Metrics.passed_scenarios.Clear();
            Metrics.passed_transitions.Clear();
            Metrics.validation_failures.Clear();
            SessionState.SetBool(Active, true);
            EditorSceneManager.OpenScene(TemplateProjectBuilder.ScenePath);
            EditorApplication.EnterPlaymode();
        }

        private static void OnLog(string message, string stack, LogType type)
        {
            if (
                !failed
                && (type == LogType.Exception || type == LogType.Error || type == LogType.Assert)
                && !IsIgnorableEditorInfrastructureLog(message, stack)
            )
            {
                failed = true;
                failureDetail = "runtime.exception: " + message;
                if (!string.IsNullOrWhiteSpace(stack))
                {
                    failureDetail += " | " + stack.Replace('\n', ' ').Replace('\r', ' ');
                }
            }
        }

        private static bool IsIgnorableEditorInfrastructureLog(string message, string stack)
        {
            return message.StartsWith("ArgumentOutOfRangeException:", StringComparison.Ordinal)
                && stack.IndexOf("UnityEditor.Search.SearchDatabase", StringComparison.Ordinal) >= 0
                && stack.IndexOf(
                    "UnityEditor.Search.SearchInit.IndexationOnStartup",
                    StringComparison.Ordinal
                ) >= 0;
        }

        private static void Tick()
        {
            if (EditorApplication.timeSinceStartup > deadline)
            {
                Finish(
                    false,
                    $"runtime.timeout: phase={traversalPhase}, "
                        + $"route_best_x={routeBestX:F2}, route_goal_x={routeGoalX:F2}"
                );
                return;
            }
            if (!EditorApplication.isPlaying || EditorApplication.isPaused)
                return;
            if (failed)
            {
                Finish(
                    false,
                    string.IsNullOrWhiteSpace(failureDetail)
                        ? "runtime.exception: unknown Unity error"
                        : failureDetail
                );
                return;
            }
            frames++;
            if (frames == 10)
            {
                var bootstrap = GameBootstrap.Instance;
                if (bootstrap?.Config == null)
                {
                    Finish(false, "runtime.bootstrap: GameBootstrap or config is missing");
                    return;
                }

                foreach (var moduleId in bootstrap.Config.SelectedModules)
                {
                    if (
                        moduleId != "game_bootstrap"
                        && moduleId != "validation_probe"
                        && !bootstrap.IsModuleInitialized(moduleId)
                    )
                    {
                        Finish(false, "runtime.missing_module: " + moduleId);
                        return;
                    }
                }

                foreach (
                    var module in UnityEngine.Object.FindObjectsByType<GameModuleBehaviour>(
                        FindObjectsSortMode.None
                    )
                )
                {
                    if (
                        !module.IsInitialized
                        || (module is IGeneratedFeatureModule feature && !feature.IsFeatureBound)
                    )
                    {
                        Finish(
                            false,
                            "runtime.binding: "
                                + module.ModuleId
                                + " initialized="
                                + module.IsInitialized
                        );
                        return;
                    }
                }
                if (
                    IsAgentHarnessProject()
                    && bootstrap.Config.Genre == "SurvivorLike"
                    && !ValidateSurvivorUpgradePool(out var upgradeFailure)
                )
                {
                    Finish(false, "runtime.survivor_upgrade_contract: " + upgradeFailure);
                    return;
                }
                if (IsAgentHarnessProject() && !ValidateAgentHarnessUi(out var uiFailure))
                {
                    Finish(false, "runtime.ui_quality: " + uiFailure);
                    return;
                }
                player = GameObject.Find("Player");
                activeGenre = GameBootstrap.Instance?.Config?.Genre ?? "unknown";
                movementTest =
                    UnityEngine.Object.FindFirstObjectByType<PlatformerMovementModule>() != null;
                if (movementTest && player == null)
                {
                    Finish(false, "runtime.player_missing");
                    return;
                }
                if (player != null)
                {
                    initialPosition = player.transform.position;
                    playerBody = player.GetComponent<Rigidbody2D>();
                    var animationDriver =
                        player.GetComponentInChildren<GeneratedSpriteAnimationDriver>(true);
                    if (animationDriver != null)
                    {
                        animatedPlayerRenderer = animationDriver.GetComponent<SpriteRenderer>();
                        animatedPlayerAnimator = animationDriver.GetComponent<Animator>();
                        if (
                            animatedPlayerAnimator == null
                            || animatedPlayerAnimator.runtimeAnimatorController == null
                        )
                        {
                            animatedPlayerRenderer = null;
                        }
                        else
                        {
                            firstAnimationSprite = animatedPlayerRenderer.sprite;
                        }
                    }
                }
                airDash = UnityEngine.Object.FindFirstObjectByType<AirDashModule>();
                wallClimb = UnityEngine.Object.FindFirstObjectByType<WallClimbModule>();
                InputAdapterModule.TestInputEnabled = movementTest || activeGenre == "SurvivorLike";
                InputAdapterModule.TestMovement = Vector2.right;
                InputAdapterModule.TestConfirmPressed = false;
                phaseStartedAt = Time.realtimeSinceStartup;
                runStartedAt = Time.timeSinceLevelLoad;
            }
            if (frames < 10)
                return;
            if (animatedPlayerRenderer != null && firstAnimationSprite == null)
            {
                firstAnimationSprite = animatedPlayerRenderer.sprite;
            }
            if (
                animatedPlayerRenderer != null
                && firstAnimationSprite != null
                && animatedPlayerRenderer.sprite != firstAnimationSprite
                && animatedPlayerAnimator != null
            )
            {
                var state = animatedPlayerAnimator.GetCurrentAnimatorStateInfo(0);
                movingAnimationFrameChanged |=
                    state.IsName("Base Layer.run") || state.IsName("Base Layer.walk");
            }
            if (!movementTest)
            {
                if (activeGenre == "TowerDefense")
                {
                    TickTowerDefenseScenario();
                    return;
                }

                if (activeGenre == "SurvivorLike")
                {
                    TickSurvivorLikeScenario();
                    return;
                }

                Debug.Log("UNITY_VALIDATION_PLAN_SKIPPED:" + activeGenre);
                Debug.Log("UNITY_VALIDATION_PLAN_OK:0");
                Finish(true, "runtime.smoke: module bindings; genre scenario runner pending");
                return;
            }
            if (Time.timeSinceLevelLoad < 1f)
                return;
            var presentation =
                UnityEngine.Object.FindFirstObjectByType<PrototypePresentationController>();
            if (presentation == null || !presentation.IsInitialized)
            {
                Finish(
                    false,
                    "runtime.presentation: HUD and feedback bindings are not ready: "
                        + (presentation == null ? "controller missing" : presentation.BindingStatus)
                );
                return;
            }
            if (traversalPhase >= 10)
            {
                TickValidationPlan();
                return;
            }
            if (player != null)
            {
                var position = player.transform.position;
                if (
                    float.IsNaN(position.x)
                    || float.IsNaN(position.y)
                    || float.IsInfinity(position.x)
                    || float.IsInfinity(position.y)
                )
                {
                    Finish(false, "runtime.position_non_finite");
                    return;
                }
                if (traversalPhase == 0 && PhaseElapsed >= 0.5f)
                {
                    if (position.x - initialPosition.x < 0.1f)
                    {
                        Finish(
                            false,
                            "runtime.horizontal_movement: right input must move Player by at least 0.1"
                        );
                        return;
                    }

                    if (animatedPlayerRenderer != null && !movingAnimationFrameChanged)
                    {
                        Finish(
                            false,
                            "runtime.character_animation_static: generated player sprite "
                                + "did not advance through run/walk frames while moving"
                        );
                        return;
                    }

                    if (airDash != null)
                    {
                        BeginAirDashTest();
                        return;
                    }

                    if (wallClimb != null)
                    {
                        BeginWallClimbTest();
                        return;
                    }

                    BeginValidationPlanTests();
                    return;
                }

                if (traversalPhase == 1)
                {
                    var elapsed = PhaseElapsed;
                    InputAdapterModule.TestDashPressed = elapsed < 0.1f;
                    airDashObserved |= airDash.IsDashing;
                    if (elapsed < 0.35f)
                        return;
                    if (!airDashObserved || position.x - phaseStartPosition.x < 0.5f)
                    {
                        Finish(false, "runtime.air_dash: Player did not receive a dash burst");
                        return;
                    }

                    if (wallClimb != null)
                    {
                        BeginWallClimbTest();
                        return;
                    }

                    BeginValidationPlanTests();
                    return;
                }

                if (traversalPhase == 2 && PhaseElapsed >= 0.35f)
                {
                    if (position.y - phaseStartPosition.y < 0.2f || !wallClimb.IsClimbing)
                    {
                        Finish(false, "runtime.wall_climb: Player did not climb an adjacent wall");
                        return;
                    }

                    BeginValidationPlanTests();
                    return;
                }

                if (traversalPhase == 3)
                {
                    TickAutoTraversal(position);
                    return;
                }
            }
        }

        private static bool IsAgentHarnessProject()
        {
            const string designPath = "Assets/GameTemplate/Generated/GameLogicDesign.json";
            return System.IO.File.Exists(designPath)
                && System
                    .IO.File.ReadAllText(designPath)
                    .Contains("\"agent_harness_mode\"", StringComparison.Ordinal);
        }

        private static bool ValidateAgentHarnessUi(out string issue)
        {
            var canvases = SceneObjects<Canvas>();
            if (canvases.Count == 0)
            {
                issue = "a player-facing Canvas is required";
                return false;
            }

            var hasResponsiveScaler = false;
            foreach (var canvas in canvases)
            {
                var scaler = canvas.GetComponent<CanvasScaler>();
                hasResponsiveScaler |=
                    scaler != null
                    && scaler.uiScaleMode == CanvasScaler.ScaleMode.ScaleWithScreenSize;
            }
            if (!hasResponsiveScaler)
            {
                issue = "CanvasScaler.ScaleWithScreenSize is required";
                return false;
            }

            var graphics = SceneObjects<Graphic>();
            var texts = SceneObjects<Text>();
            var buttons = SceneObjects<Button>();
            if (graphics.Count < 6 || texts.Count < 3 || buttons.Count < 1)
            {
                issue =
                    $"insufficient uGUI hierarchy: graphics={graphics.Count}, texts={texts.Count}, "
                    + $"buttons={buttons.Count}; require >=6, >=3, >=1";
                return false;
            }

            foreach (var text in texts)
            {
                if (text.fontSize > 0 && text.fontSize < 14)
                {
                    issue = $"text '{text.name}' is too small ({text.fontSize}px)";
                    return false;
                }
            }

            Canvas.ForceUpdateCanvases();
            foreach (var canvas in canvases)
            {
                var decoratedImages = canvas
                    .GetComponentsInChildren<Image>(true)
                    .Where(image =>
                        image.gameObject.activeInHierarchy
                        && image.name.StartsWith("HudArt_", StringComparison.Ordinal)
                    )
                    .ToList();
                var layoutIssues = new List<string>();
                var artPanels = decoratedImages
                    .Select(image => image.rectTransform)
                    .Distinct()
                    .ToList();
                var contentOwners = new Dictionary<Graphic, RectTransform>();
                foreach (var graphic in canvas.GetComponentsInChildren<Graphic>(false))
                {
                    if (!IsHudContent(graphic))
                    {
                        continue;
                    }
                    var ancestor = graphic.transform.parent;
                    while (ancestor != null && ancestor != canvas.transform)
                    {
                        if (ancestor is RectTransform panel && artPanels.Contains(panel))
                        {
                            contentOwners[graphic] = panel;
                            break;
                        }
                        ancestor = ancestor.parent;
                    }
                    if (contentOwners.ContainsKey(graphic))
                    {
                        continue;
                    }

                    // Some generated HUDs keep live text beside the decorative Image.
                    // Associate those siblings by visible overlap, never by the Canvas root.
                    var contentRect = ScreenRect(graphic.rectTransform, canvas);
                    var contentArea = contentRect.width * contentRect.height;
                    if (contentArea <= 0f)
                    {
                        continue;
                    }
                    RectTransform bestPanel = null;
                    var bestCoverage = 0f;
                    foreach (var panel in artPanels)
                    {
                        var peer = graphic.transform;
                        while (peer.parent != null && peer.parent != panel.parent)
                        {
                            peer = peer.parent;
                        }
                        if (peer.parent != panel.parent || peer == panel)
                        {
                            continue;
                        }
                        var panelRect = ScreenRect(panel, canvas);
                        var overlapWidth = Mathf.Max(
                            0f,
                            Mathf.Min(panelRect.xMax, contentRect.xMax)
                                - Mathf.Max(panelRect.xMin, contentRect.xMin)
                        );
                        var overlapHeight = Mathf.Max(
                            0f,
                            Mathf.Min(panelRect.yMax, contentRect.yMax)
                                - Mathf.Max(panelRect.yMin, contentRect.yMin)
                        );
                        var coverage = overlapWidth * overlapHeight / contentArea;
                        if (coverage > bestCoverage)
                        {
                            bestCoverage = coverage;
                            bestPanel = panel;
                        }
                    }
                    if (bestPanel != null && bestCoverage >= 0.25f)
                    {
                        contentOwners[graphic] = bestPanel;
                    }
                }
                foreach (var panel in artPanels)
                {
                    var panelRect = ScreenRect(panel, canvas);
                    if (
                        panelRect.width <= 0f
                        || panelRect.height <= 0f
                        || panelRect.xMin < -2f
                        || panelRect.yMin < -2f
                        || panelRect.xMax > Screen.width + 2f
                        || panelRect.yMax > Screen.height + 2f
                    )
                    {
                        layoutIssues.Add(
                            $"HUD panel '{panel.name}' is outside the visible screen "
                                + $"{Screen.width}x{Screen.height}: bounds {panelRect}. "
                                + "Inspect its RectTransform anchors, pivot, anchoredPosition, and sizeDelta; "
                                + "sizeDelta is width/height, not the upper-right corner."
                        );
                        continue;
                    }
                    // The frame art has a narrow ornament; only reject meaningful
                    // clipping rather than a few pixels of layout rounding.
                    var horizontalInset = Mathf.Min(panelRect.width * 0.08f, 24f);
                    var verticalInset = Mathf.Min(panelRect.height * 0.08f, 24f);
                    var layoutTolerance = 4f;
                    var safeRect = Rect.MinMaxRect(
                        panelRect.xMin + horizontalInset,
                        panelRect.yMin + verticalInset,
                        panelRect.xMax - horizontalInset,
                        panelRect.yMax - verticalInset
                    );
                    foreach (var entry in contentOwners)
                    {
                        if (entry.Value != panel)
                        {
                            continue;
                        }
                        var graphic = entry.Key;
                        var contentRect = ScreenRect(graphic.rectTransform, canvas);
                        if (
                            contentRect.xMin < safeRect.xMin - layoutTolerance
                            || contentRect.xMax > safeRect.xMax + layoutTolerance
                            || contentRect.yMin < safeRect.yMin - layoutTolerance
                            || contentRect.yMax > safeRect.yMax + layoutTolerance
                        )
                        {
                            var overflowLeft = Mathf.Max(0f, safeRect.xMin - contentRect.xMin);
                            var overflowRight = Mathf.Max(0f, contentRect.xMax - safeRect.xMax);
                            var overflowBottom = Mathf.Max(0f, safeRect.yMin - contentRect.yMin);
                            var overflowTop = Mathf.Max(0f, contentRect.yMax - safeRect.yMax);
                            layoutIssues.Add(
                                $"HUD content '{graphic.name}' escapes decorated panel '{panel.name}' "
                                    + $"safe area {safeRect}; content bounds {contentRect}. "
                                    + $"Overflow screen pixels: left={overflowLeft:0.##}, "
                                    + $"right={overflowRight:0.##}, bottom={overflowBottom:0.##}, "
                                    + $"top={overflowTop:0.##}. "
                                    + $"Content anchoredPosition={graphic.rectTransform.anchoredPosition}, "
                                    + $"sizeDelta={graphic.rectTransform.sizeDelta}, "
                                    + $"Canvas scaleFactor={canvas.scaleFactor:0.###}. "
                                    + "Correct all reported content together, leaving extra padding."
                            );
                        }
                        if (
                            graphic is Text label
                            && (
                                label.horizontalOverflow == HorizontalWrapMode.Overflow
                                || label.verticalOverflow == VerticalWrapMode.Overflow
                            )
                        )
                        {
                            layoutIssues.Add(
                                $"HUD text '{label.name}' in decorated panel '{panel.name}' uses "
                                    + $"overflow modes: horizontal={label.horizontalOverflow}, "
                                    + $"vertical={label.verticalOverflow}. Use Wrap or Truncate "
                                    + "and keep the complete text readable inside the safe area."
                            );
                        }
                    }
                }
                if (layoutIssues.Count > 0)
                {
                    issue = string.Join(" | ", layoutIssues);
                    return false;
                }

                var hudPanels = canvas
                    .GetComponentsInChildren<RectTransform>(true)
                    .Where(rect =>
                        rect.gameObject.activeInHierarchy
                        && rect.parent == canvas.transform
                        && rect.name.Contains("Panel", StringComparison.OrdinalIgnoreCase)
                        && (
                            rect.name.Contains("Hud", StringComparison.OrdinalIgnoreCase)
                            || rect.name.Contains("Status", StringComparison.OrdinalIgnoreCase)
                            || rect.name.Contains("Timer", StringComparison.OrdinalIgnoreCase)
                        )
                    )
                    .ToList();
                for (var index = 0; index < hudPanels.Count; index++)
                {
                    var first = ScreenRect(hudPanels[index], canvas);
                    if (
                        first.width < 1f
                        || first.height < 1f
                        || first.xMin < -2f
                        || first.yMin < -2f
                        || first.xMax > Screen.width + 2f
                        || first.yMax > Screen.height + 2f
                    )
                    {
                        issue = $"HUD panel '{hudPanels[index].name}' extends outside the screen";
                        return false;
                    }
                    for (var next = index + 1; next < hudPanels.Count; next++)
                    {
                        var second = ScreenRect(hudPanels[next], canvas);
                        var overlapWidth = Mathf.Max(
                            0f,
                            Mathf.Min(first.xMax, second.xMax) - Mathf.Max(first.xMin, second.xMin)
                        );
                        var overlapHeight = Mathf.Max(
                            0f,
                            Mathf.Min(first.yMax, second.yMax) - Mathf.Max(first.yMin, second.yMin)
                        );
                        var smallerArea = Mathf.Min(
                            first.width * first.height,
                            second.width * second.height
                        );
                        if (smallerArea > 0f && overlapWidth * overlapHeight > smallerArea * 0.15f)
                        {
                            issue =
                                $"HUD panels '{hudPanels[index].name}' and '{hudPanels[next].name}' overlap";
                            return false;
                        }
                    }
                }
            }

            var legacyDebugUi =
                UnityEngine.Object.FindFirstObjectByType<PrototypeSceneController>();
            var hasLegacyOnGui =
                legacyDebugUi != null
                && legacyDebugUi
                    .GetType()
                    .GetMethod(
                        "OnGUI",
                        BindingFlags.Instance
                            | BindingFlags.Public
                            | BindingFlags.NonPublic
                            | BindingFlags.DeclaredOnly
                    ) != null;
            if (legacyDebugUi != null && legacyDebugUi.enabled && hasLegacyOnGui)
            {
                issue = "PrototypeSceneController IMGUI debug panel must be disabled or replaced";
                return false;
            }

            issue = string.Empty;
            Debug.Log(
                $"UNITY_UI_QUALITY_OK:canvas={canvases.Count}:graphics={graphics.Count}:"
                    + $"texts={texts.Count}:buttons={buttons.Count}"
            );
            return true;
        }

        private static bool IsHudContent(Graphic graphic)
        {
            return graphic is Text
                || graphic.GetComponent<Button>() != null
                || graphic is Image image
                    && (
                        image.type == Image.Type.Filled
                        || image.name.StartsWith("HudIcon", StringComparison.Ordinal)
                    );
        }

        private static Rect ScreenRect(RectTransform rect, Canvas canvas)
        {
            var corners = new Vector3[4];
            rect.GetWorldCorners(corners);
            var camera =
                canvas.renderMode == RenderMode.ScreenSpaceOverlay ? null : canvas.worldCamera;
            var first = RectTransformUtility.WorldToScreenPoint(camera, corners[0]);
            var third = RectTransformUtility.WorldToScreenPoint(camera, corners[2]);
            return Rect.MinMaxRect(
                Mathf.Min(first.x, third.x),
                Mathf.Min(first.y, third.y),
                Mathf.Max(first.x, third.x),
                Mathf.Max(first.y, third.y)
            );
        }

        private static List<T> SceneObjects<T>()
            where T : Component
        {
            var result = new List<T>();
            foreach (var candidate in Resources.FindObjectsOfTypeAll<T>())
            {
                if (
                    candidate != null
                    && candidate.gameObject.scene.IsValid()
                    && candidate.hideFlags == HideFlags.None
                )
                {
                    result.Add(candidate);
                }
            }
            return result;
        }

        private static void TickTowerDefenseScenario()
        {
            var spawner = UnityEngine.Object.FindFirstObjectByType<WaveSpawnerModule>();
            if (spawner != null && spawner.GetType().GetMethod("GetTargets") != null)
            {
                TickGeneratedTowerDefenseScenario(spawner);
                return;
            }
            var defense = UnityEngine.Object.FindFirstObjectByType<BaseDefenseSystemModule>();
            var targeting = UnityEngine.Object.FindFirstObjectByType<TowerTargetingSystemModule>();
            var economy = UnityEngine.Object.FindFirstObjectByType<EconomySystemModule>();
            var build = UnityEngine.Object.FindFirstObjectByType<PrototypeTowerBuildController>();
            if (
                spawner == null
                || defense == null
                || targeting == null
                || economy == null
                || build == null
            )
            {
                Finish(false, "runtime.tower_setup: required tower-defense modules are missing");
                return;
            }

            if (build.BuiltTowerCount == 0)
            {
                var slot = UnityEngine.Object.FindFirstObjectByType<PrototypeTowerBuildSlot>();
                var currencyBeforeBuild = economy.Currency;
                if (slot == null)
                {
                    Finish(false, "runtime.tower_build_input: no build slot exists");
                    return;
                }
                if (IsAgentHarnessProject())
                {
                    if (!TryBuildTowerThroughUi(slot, out var buildIssue))
                    {
                        Finish(false, buildIssue);
                        return;
                    }
                    if (buildIssue == "pending")
                    {
                        if (build.BuiltTowerCount != 0)
                        {
                            Finish(
                                false,
                                "runtime.tower_build_input: slot built a tower before the menu button was clicked"
                            );
                        }
                        return;
                    }
                }
                else if (!slot.Activate())
                {
                    Finish(false, "runtime.tower_build_input: build slot could not place a tower");
                    return;
                }
                if (build.BuiltTowerCount == 0)
                {
                    Finish(false, "runtime.tower_build_input: tower button created no tower");
                    return;
                }

                if (economy.Currency != currencyBeforeBuild - build.BuildCost)
                {
                    Finish(false, "runtime.tower_economy: tower cost was not deducted");
                    return;
                }

                genreCurrencyAfterBuild = economy.Currency;
                MarkCausalTransition("tower.build_to_currency");

                Metrics.passed_scenarios.Add("tower_build_and_spend");
                Debug.Log("UNITY_VALIDATION_SCENARIO_OK:tower_build_and_spend");
            }

            if (genreScenarioPhase == 3)
            {
                if (economy.Currency <= genreCurrencyAfterBuild)
                {
                    if (Time.timeSinceLevelLoad - genrePhaseStartedAt > 1f)
                    {
                        Finish(false, "runtime.tower_reward: killing an enemy granted no gold");
                    }
                    return;
                }

                MarkCausalTransition("tower.death_to_reward");
                Metrics.passed_scenarios.Add("tower_spawn_and_path");
                Metrics.passed_scenarios.Add("tower_kill_reward");
                Debug.Log("UNITY_VALIDATION_SCENARIO_OK:tower_spawn_and_path");
                Debug.Log("UNITY_VALIDATION_SCENARIO_OK:tower_kill_reward");
                Debug.Log("UNITY_VALIDATION_PLAN_OK:1");
                Finish(true, "runtime.tower_defense: build, path, attack, kill, and reward linked");
                return;
            }

            if (genreActor == null)
            {
                foreach (
                    var candidate in UnityEngine.Object.FindObjectsByType<PathFollower2D>(
                        FindObjectsSortMode.None
                    )
                )
                {
                    if (candidate.gameObject.scene.IsValid())
                    {
                        genreActor = candidate.transform;
                        genreActorStart = genreActor.position;
                        genrePhaseStartedAt = Time.timeSinceLevelLoad;
                        genreScenarioPhase = 1;
                        break;
                    }
                }

                if (genreActor == null)
                {
                    if (Time.timeSinceLevelLoad > 5f)
                    {
                        Finish(false, "runtime.tower_spawn: first wave did not create an enemy");
                    }
                    return;
                }
            }

            if (genreScenarioPhase == 1 && Time.timeSinceLevelLoad - genrePhaseStartedAt < 0.6f)
            {
                return;
            }

            if (
                genreScenarioPhase == 1
                && Vector3.Distance(genreActorStart, genreActor.position) < 0.1f
            )
            {
                Finish(false, "runtime.tower_path: spawned enemy did not follow the path");
                return;
            }

            if (genreActor.GetComponent<PrototypeTowerEndpoint>() == null)
            {
                Finish(false, "runtime.tower_endpoint: enemy cannot damage the base at path end");
                return;
            }

            var enemyHealth = genreActor.GetComponent<HealthComponent>();
            if (enemyHealth == null)
            {
                Finish(false, "runtime.tower_combat: enemy has no damageable health");
                return;
            }

            if (genreScenarioPhase == 1)
            {
                var weapon = UnityEngine.Object.FindFirstObjectByType<PrototypeTowerWeapon>();
                if (weapon == null)
                {
                    Finish(false, "runtime.tower_combat: built tower has no active weapon");
                    return;
                }
                MarkCausalTransition("tower.spawn_to_path");
                genreEnemyHealthAtAttackStart = enemyHealth.Current;
                genreActor.position =
                    weapon.transform.position
                    + Vector3.right * Mathf.Min(1.5f, weapon.Range * 0.5f);
                Physics2D.SyncTransforms();
                genreScenarioPhase = 2;
                genrePhaseStartedAt = Time.timeSinceLevelLoad;
                return;
            }

            if (genreScenarioPhase == 2)
            {
                if (enemyHealth.Current < genreEnemyHealthAtAttackStart)
                {
                    genreCombatObserved = true;
                    MarkCausalTransition("tower.attack_to_damage");
                    enemyHealth.Damage(enemyHealth.Current);
                    genreScenarioPhase = 3;
                    genrePhaseStartedAt = Time.timeSinceLevelLoad;
                    return;
                }
                if (Time.timeSinceLevelLoad - genrePhaseStartedAt > 5f)
                {
                    Finish(false, "runtime.tower_attack: built tower caused no enemy damage");
                }
                return;
            }
        }

        private static void TickGeneratedTowerDefenseScenario(WaveSpawnerModule spawner)
        {
            if (genreScenarioPhase == 0)
            {
                var buildPoints = FindSceneBehaviours("BuildPointRuntime");
                if (buildPoints.Count == 0)
                {
                    Finish(false, "runtime.tower_build_input: no generated build points exist");
                    return;
                }

                var camera = Camera.main;
                var backdrop = GameObject.Find("CastleFloor")?.GetComponent<SpriteRenderer>();
                var visible = 0;
                var clickable = 0;
                foreach (var point in buildPoints)
                {
                    var renderer = point.GetComponent<SpriteRenderer>();
                    var viewport =
                        camera == null
                            ? Vector3.zero
                            : camera.WorldToViewportPoint(point.transform.position);
                    if (
                        viewport.z > 0f
                        && viewport.x >= 0f
                        && viewport.x <= 1f
                        && viewport.y >= 0f
                        && viewport.y <= 1f
                        && renderer != null
                        && renderer.enabled
                        && (backdrop == null || renderer.sortingOrder > backdrop.sortingOrder)
                    )
                    {
                        visible++;
                    }
                    if (
                        camera != null
                        && point.GetComponent<Collider2D>() != null
                        && !IsBuildPointBlockedByUi(camera, point.transform.position)
                    )
                    {
                        clickable++;
                    }
                }
                if (visible != buildPoints.Count)
                {
                    Finish(
                        false,
                        $"runtime.tower_build_visibility: {visible}/{buildPoints.Count} build points are visible"
                    );
                    return;
                }
                if (clickable != buildPoints.Count)
                {
                    Finish(
                        false,
                        $"runtime.tower_build_clickability: {clickable}/{buildPoints.Count} build points accept pointer input"
                    );
                    return;
                }

                buildPoints[0].SendMessage("OnMouseDown", SendMessageOptions.DontRequireReceiver);
                if (!TryReadTowerGold(out genreCurrencyAfterBuild))
                {
                    Finish(false, "runtime.tower_economy: visible gold counter is missing");
                    return;
                }
                if (!TryClickBasicTowerButton(out var buildIssue))
                {
                    Finish(false, buildIssue);
                    return;
                }
                if (FindSceneBehaviours("TowerRuntime").Count == 0)
                {
                    Finish(false, "runtime.tower_build_input: build button created no tower");
                    return;
                }
                genreScenarioPhase = 1;
                genrePhaseStartedAt = Time.timeSinceLevelLoad;
                return;
            }

            if (genreScenarioPhase == 1)
            {
                if (
                    !TryReadTowerGold(out var goldAfterBuild)
                    || goldAfterBuild >= genreCurrencyAfterBuild
                )
                {
                    if (Time.timeSinceLevelLoad - genrePhaseStartedAt > 1f)
                    {
                        Finish(
                            false,
                            "runtime.tower_economy: building a tower did not deduct visible gold"
                        );
                    }
                    return;
                }
                MarkCausalTransition("tower.build_to_currency");
                Metrics.passed_scenarios.Add("tower_build_and_spend");
                Debug.Log("UNITY_VALIDATION_SCENARIO_OK:tower_build_and_spend");
                genreCurrencyAfterBuild = goldAfterBuild;
                if (!spawner.StartNextWave())
                {
                    Finish(false, "runtime.tower_wave: first wave could not start");
                    return;
                }
                genreScenarioPhase = 2;
                genrePhaseStartedAt = Time.timeSinceLevelLoad;
                return;
            }

            if (genreScenarioPhase == 2)
            {
                var enemies = FindSceneBehaviours("EnemyRuntime");
                if (enemies.Count == 0)
                {
                    if (Time.timeSinceLevelLoad - genrePhaseStartedAt > 5f)
                    {
                        Finish(false, "runtime.tower_spawn: started wave created no enemy");
                    }
                    return;
                }
                genreActor = enemies[0].transform;
                genreActorStart = genreActor.position;
                genrePhaseStartedAt = Time.timeSinceLevelLoad;
                genreScenarioPhase = 3;
                return;
            }

            if (genreScenarioPhase == 3)
            {
                if (genreActor == null)
                {
                    Finish(false, "runtime.tower_spawn: enemy vanished before moving");
                    return;
                }
                if (Vector3.Distance(genreActorStart, genreActor.position) < 0.1f)
                {
                    if (Time.timeSinceLevelLoad - genrePhaseStartedAt > 3f)
                    {
                        Finish(false, "runtime.tower_path: spawned enemy did not move");
                    }
                    return;
                }
                var towers = FindSceneBehaviours("TowerRuntime");
                if (towers.Count == 0)
                {
                    Finish(false, "runtime.tower_combat: built tower disappeared");
                    return;
                }
                MarkCausalTransition("tower.spawn_to_path");
                genreActor.position = towers[0].transform.position + Vector3.right;
                Physics2D.SyncTransforms();
                genrePhaseStartedAt = Time.timeSinceLevelLoad;
                genreScenarioPhase = 4;
                return;
            }

            if (genreActor == null)
            {
                if (
                    !TryReadTowerGold(out var goldAfterKill)
                    || goldAfterKill <= genreCurrencyAfterBuild
                )
                {
                    if (Time.timeSinceLevelLoad - genrePhaseStartedAt > 6f)
                    {
                        Finish(false, "runtime.tower_reward: defeating an enemy granted no gold");
                    }
                    return;
                }
                MarkCausalTransition("tower.attack_to_damage");
                MarkCausalTransition("tower.death_to_reward");
                Metrics.passed_scenarios.Add("tower_spawn_and_path");
                Metrics.passed_scenarios.Add("tower_kill_reward");
                Debug.Log("UNITY_VALIDATION_SCENARIO_OK:tower_spawn_and_path");
                Debug.Log("UNITY_VALIDATION_SCENARIO_OK:tower_kill_reward");
                Debug.Log("UNITY_VALIDATION_PLAN_OK:1");
                Finish(
                    true,
                    "runtime.tower_defense: build, spawn, movement, and tower kill linked"
                );
                return;
            }
            if (Time.timeSinceLevelLoad - genrePhaseStartedAt > 6f)
            {
                Finish(false, "runtime.tower_attack: built tower did not defeat the nearby enemy");
            }
        }

        private static bool TryBuildTowerThroughUi(PrototypeTowerBuildSlot slot, out string issue)
        {
            if (towerBuildMenuOpened)
            {
                if (Time.frameCount <= towerBuildMenuOpenedFrame)
                {
                    issue = "pending";
                    return true;
                }
                towerBuildMenuOpened = false;
                return TryClickBasicTowerButton(out issue);
            }

            var camera = Camera.main;
            var collider = slot.GetComponent<Collider2D>();
            var renderer = slot.GetComponent<SpriteRenderer>();
            var viewport =
                camera == null
                    ? Vector3.zero
                    : camera.WorldToViewportPoint(slot.transform.position);
            if (
                collider == null
                || renderer == null
                || !renderer.enabled
                || viewport.z <= 0f
                || viewport.x < 0f
                || viewport.x > 1f
                || viewport.y < 0f
                || viewport.y > 1f
                || IsBuildPointBlockedByUi(camera, slot.transform.position)
            )
            {
                issue = "runtime.tower_build_clickability: build slot is off-screen or blocked";
                return false;
            }
            slot.SendMessage("OnMouseDown", SendMessageOptions.DontRequireReceiver);
            towerBuildMenuOpened = true;
            towerBuildMenuOpenedFrame = Time.frameCount;
            issue = "pending";
            return true;
        }

        private static bool TryClickBasicTowerButton(out string issue)
        {
            Canvas.ForceUpdateCanvases();
            var eventSystem = UnityEngine.EventSystems.EventSystem.current;
            if (eventSystem == null)
            {
                issue = "runtime.tower_build_input: EventSystem is missing";
                return false;
            }

            Button basicButton = null;
            foreach (var button in SceneObjects<Button>())
            {
                var label = button.GetComponentInChildren<Text>();
                if (
                    label != null
                    && label.text.IndexOf("BASIC", StringComparison.OrdinalIgnoreCase) >= 0
                )
                {
                    basicButton = button;
                    break;
                }
            }
            if (basicButton == null || !basicButton.interactable || !basicButton.isActiveAndEnabled)
            {
                issue = "runtime.tower_build_menu_visibility: basic tower button is not visible";
                return false;
            }

            var rect = basicButton.GetComponent<RectTransform>();
            if (rect == null || rect.rect.width <= 0f || rect.rect.height <= 0f)
            {
                issue =
                    "runtime.tower_build_menu_visibility: basic tower button has no screen area";
                return false;
            }
            var canvas = basicButton.GetComponentInParent<Canvas>();
            var uiCamera =
                canvas != null && canvas.renderMode != RenderMode.ScreenSpaceOverlay
                    ? canvas.worldCamera
                    : null;
            var corners = new Vector3[4];
            rect.GetWorldCorners(corners);
            foreach (var corner in corners)
            {
                var screen = RectTransformUtility.WorldToScreenPoint(uiCamera, corner);
                if (
                    screen.x < 0f
                    || screen.x > Screen.width
                    || screen.y < 0f
                    || screen.y > Screen.height
                )
                {
                    issue =
                        "runtime.tower_build_menu_visibility: basic tower button is outside the screen";
                    return false;
                }
            }

            var center = RectTransformUtility.WorldToScreenPoint(
                uiCamera,
                rect.TransformPoint(rect.rect.center)
            );
            var pointer = new UnityEngine.EventSystems.PointerEventData(eventSystem)
            {
                position = center,
            };
            var hits = new List<UnityEngine.EventSystems.RaycastResult>();
            eventSystem.RaycastAll(pointer, hits);
            if (hits.Count == 0 || !hits[0].gameObject.transform.IsChildOf(basicButton.transform))
            {
                var image = basicButton.GetComponent<Image>();
                var groups = basicButton.GetComponentsInParent<CanvasGroup>(true);
                var blockedGroup = groups.FirstOrDefault(group => !group.blocksRaycasts);
                var raycaster = canvas == null ? null : canvas.GetComponent<GraphicRaycaster>();
                issue =
                    "runtime.tower_build_menu_clickability: basic tower button is covered or misses UI raycasts; "
                    + $"top_hit={(hits.Count > 0 ? hits[0].gameObject.name : "none")}, "
                    + $"button={basicButton.name}, hit_count={hits.Count}, "
                    + $"button_raycast_target={image != null && image.raycastTarget}, "
                    + $"canvas_raycaster_enabled={raycaster != null && raycaster.isActiveAndEnabled}, "
                    + $"blocked_canvas_group={(blockedGroup == null ? "none" : blockedGroup.name)}, "
                    + $"screen_center={center}";
                return false;
            }

            UnityEngine.EventSystems.ExecuteEvents.Execute(
                basicButton.gameObject,
                pointer,
                UnityEngine.EventSystems.ExecuteEvents.pointerClickHandler
            );
            issue = string.Empty;
            return true;
        }

        private static bool IsBuildPointBlockedByUi(Camera camera, Vector3 worldPosition)
        {
            var eventSystem = UnityEngine.EventSystems.EventSystem.current;
            if (eventSystem == null)
            {
                return true;
            }
            var pointer = new UnityEngine.EventSystems.PointerEventData(eventSystem)
            {
                position = camera.WorldToScreenPoint(worldPosition),
            };
            var hits = new List<UnityEngine.EventSystems.RaycastResult>();
            foreach (
                var raycaster in UnityEngine.Object.FindObjectsByType<GraphicRaycaster>(
                    FindObjectsSortMode.None
                )
            )
            {
                raycaster.Raycast(pointer, hits);
            }
            return hits.Count > 0;
        }

        private static bool TryReadTowerGold(out int amount)
        {
            foreach (
                var text in UnityEngine.Object.FindObjectsByType<Text>(FindObjectsSortMode.None)
            )
            {
                var match = System.Text.RegularExpressions.Regex.Match(
                    text.text ?? string.Empty,
                    @"(?:GOLD|골드)\s*[:：]?\s*(\d+)",
                    System.Text.RegularExpressions.RegexOptions.IgnoreCase
                );
                if (match.Success && int.TryParse(match.Groups[1].Value, out amount))
                {
                    return true;
                }
            }
            amount = -1;
            return false;
        }

        private static List<MonoBehaviour> FindSceneBehaviours(string typeName)
        {
            var result = new List<MonoBehaviour>();
            foreach (
                var behaviour in UnityEngine.Object.FindObjectsByType<MonoBehaviour>(
                    FindObjectsSortMode.None
                )
            )
            {
                if (
                    behaviour != null
                    && behaviour.gameObject.scene.IsValid()
                    && behaviour.GetType().Name == typeName
                )
                {
                    result.Add(behaviour);
                }
            }
            return result;
        }

        private static void TickSurvivorLikeScenario()
        {
            var spawner = UnityEngine.Object.FindFirstObjectByType<EnemySpawnSystemModule>();
            var cameraFollow = UnityEngine.Object.FindFirstObjectByType<PrototypeCameraFollow>();
            var playerHealth = player == null ? null : player.GetComponent<HealthComponent>();
            var healthSystem = UnityEngine.Object.FindFirstObjectByType<HealthDamageSystemModule>();
            if (player == null || spawner == null || playerHealth == null || healthSystem == null)
            {
                Finish(
                    false,
                    "runtime.survivor_setup: player, health, or enemy spawn foundation is missing"
                );
                return;
            }

            var scenePlayers = SceneObjects<Transform>()
                .FindAll(item => item.name == "Player" && item.gameObject.activeInHierarchy);
            if (scenePlayers.Count != 1)
            {
                Finish(
                    false,
                    $"runtime.survivor_player_identity: expected exactly one active Player, found {scenePlayers.Count}"
                );
                return;
            }

            var movementOwner = UnityEngine.Object.FindFirstObjectByType<TopDownMovementModule>();
            var movementBody =
                movementOwner == null
                    ? null
                    : new SerializedObject(movementOwner)
                        .FindProperty("target")
                        ?.objectReferenceValue as Rigidbody2D;
            if (movementOwner == null || movementBody != playerBody)
            {
                Finish(
                    false,
                    "runtime.survivor_player_binding: TopDownMovementModule must control the scene Player Rigidbody2D"
                );
                return;
            }

            if (playerHealth.Maximum <= 0f || playerHealth.Current <= 0f || healthSystem.IsGameOver)
            {
                Finish(
                    false,
                    $"runtime.initial_state_viable: health={playerHealth.Current:F1}/"
                        + $"{playerHealth.Maximum:F1}, game_over={healthSystem.IsGameOver}"
                );
                return;
            }

            if (cameraFollow == null || cameraFollow.Target != player.transform)
            {
                Finish(false, "runtime.survivor_camera: camera is not bound to Player");
                return;
            }

            foreach (
                var projectile in UnityEngine.Object.FindObjectsByType<Projectile2D>(
                    FindObjectsSortMode.None
                )
            )
            {
                if (projectile.gameObject.scene.IsValid())
                {
                    genreCombatObserved = true;
                    break;
                }
            }

            if (genreActor == null && Time.timeSinceLevelLoad < 0.75f)
            {
                return;
            }

            if (genreActor == null)
            {
                foreach (
                    var candidate in UnityEngine.Object.FindObjectsByType<ChaseAgent2D>(
                        FindObjectsSortMode.None
                    )
                )
                {
                    if (candidate.gameObject.scene.IsValid())
                    {
                        if (Vector3.Distance(initialPosition, player.transform.position) < 0.1f)
                        {
                            var movementModule =
                                UnityEngine.Object.FindFirstObjectByType<TopDownMovementModule>();
                            var inputModule =
                                UnityEngine.Object.FindFirstObjectByType<InputAdapterModule>();
                            var movementTarget =
                                movementModule == null
                                    ? null
                                    : new SerializedObject(movementModule)
                                        .FindProperty("target")
                                        ?.objectReferenceValue as Rigidbody2D;
                            Finish(
                                false,
                                "runtime.survivor_movement: test input did not move Player"
                                    + $"; initial={initialPosition}, current={player.transform.position}"
                                    + $"; body={playerBody?.position}, input_enabled={InputAdapterModule.TestInputEnabled}"
                                    + $"; requested_input={InputAdapterModule.TestMovement}"
                                    + $"; movement_initialized={movementModule?.IsInitialized}, move_speed={movementModule?.MoveSpeed}"
                                    + $"; movement_enabled={movementModule?.isActiveAndEnabled}, adapter_input={inputModule?.Movement}"
                                    + $"; target_is_player={movementTarget == playerBody}, target_simulated={movementTarget?.simulated}"
                                    + $"; target_object={movementTarget?.gameObject.GetInstanceID()}, player_object={player.GetInstanceID()}"
                                    + $"; player_body_count={player.GetComponents<Rigidbody2D>().Length}"
                                    + $"; target_scene={movementTarget?.gameObject.scene.path}, player_scene={player.scene.path}"
                                    + $"; time_scale={Time.timeScale}, delta_time={Time.deltaTime}"
                                    + $"; play_frames={Time.frameCount}, editor_ticks={frames}, game_time={Time.timeSinceLevelLoad}"
                            );
                            return;
                        }

                        InputAdapterModule.TestMovement = Vector2.zero;
                        candidate.transform.position =
                            player.transform.position + Vector3.right * 2.5f;
                        Physics2D.SyncTransforms();
                        genreActor = candidate.transform;
                        genreActorStart = genreActor.position;
                        genreActorStartDistance = Vector3.Distance(
                            genreActor.position,
                            player.transform.position
                        );
                        genrePhaseStartedAt = Time.timeSinceLevelLoad;
                        var health = candidate.GetComponent<HealthComponent>();
                        genreEnemyHealthAtAttackStart = health?.Current ?? -1f;
                        var experienceAtSpawn =
                            UnityEngine.Object.FindFirstObjectByType<ExperienceSystemModule>();
                        genreExperienceAtAttackStart = experienceAtSpawn?.Experience ?? -1;
                        if (candidate.Target != player.transform)
                        {
                            Finish(
                                false,
                                "runtime.survivor_target: spawned enemy is not bound to Player"
                            );
                        }
                        MarkCausalTransition("survivor.spawn_to_chase");
                        break;
                    }
                }

                if (genreActor == null)
                {
                    if (Time.timeSinceLevelLoad > 5f)
                    {
                        Finish(false, "runtime.survivor_spawn: enemy spawner created no enemies");
                    }
                    return;
                }
            }

            if (Time.timeSinceLevelLoad - genrePhaseStartedAt < 0.6f)
            {
                return;
            }

            var currentDistance = Vector3.Distance(genreActor.position, player.transform.position);
            if (Vector3.Distance(genreActorStart, genreActor.position) < 0.1f)
            {
                Finish(false, "runtime.survivor_chase: spawned enemy did not move toward Player");
                return;
            }

            if (currentDistance > genreActorStartDistance + 0.25f)
            {
                Finish(false, "runtime.survivor_chase: spawned enemy moved away from Player");
                return;
            }

            var experience = UnityEngine.Object.FindFirstObjectByType<ExperienceSystemModule>();
            var upgrades = UnityEngine.Object.FindFirstObjectByType<UpgradeSelectionSystemModule>();
            if (experience == null || upgrades == null)
            {
                Finish(false, "runtime.survivor_progression: XP or upgrade module is missing");
                return;
            }

            if (genreActor != null)
            {
                var enemyHealth = genreActor.GetComponent<HealthComponent>();
                if (
                    enemyHealth != null
                    && genreEnemyHealthAtAttackStart >= 0f
                    && enemyHealth.Current < genreEnemyHealthAtAttackStart
                )
                {
                    genreCombatObserved = true;
                }
                if (!genreCombatObserved)
                {
                    if (Time.timeSinceLevelLoad > 10f)
                    {
                        Finish(
                            false,
                            "runtime.survivor_attack: requested attack caused no observable damage"
                        );
                    }
                    return;
                }
                MarkCausalTransition("survivor.attack_to_damage");
                if (
                    enemyHealth != null
                    && genreEnemyHealthAtAttackStart >= 0f
                    && enemyHealth.Current >= genreEnemyHealthAtAttackStart
                )
                {
                    if (Time.timeSinceLevelLoad > 10f)
                    {
                        Finish(
                            false,
                            "runtime.survivor_damage: projectiles never damaged the chased enemy"
                        );
                    }
                    return;
                }

                if (enemyHealth != null)
                {
                    enemyHealth.Damage(enemyHealth.Maximum);
                }
            }

            if (
                genreExperienceAtAttackStart >= 0
                && experience.Experience <= genreExperienceAtAttackStart
            )
            {
                Finish(false, "runtime.survivor_reward: defeating an enemy granted no XP");
                return;
            }
            MarkCausalTransition("survivor.death_to_progression");

            if (!genreProgressionTriggered)
            {
                var previousRandomState = UnityEngine.Random.state;
                try
                {
                    UnityEngine.Random.InitState(0x51A7);
                    experience.Add(experience.RequiredExperience);
                }
                finally
                {
                    UnityEngine.Random.state = previousRandomState;
                }
                genreProgressionTriggered = true;
            }

            if (experience.Level < 2 || upgrades.CurrentChoices.Count == 0)
            {
                Finish(false, "runtime.survivor_progression: level-up produced no upgrade choices");
                return;
            }
            MarkCausalTransition("survivor.xp_to_choices");

            if (IsAgentHarnessProject())
            {
                foreach (var choice in upgrades.CurrentChoices)
                {
                    var definition = choice.Upgrade;
                    var declaredStat = definition?.observableStatId?.Trim() ?? string.Empty;
                    if (string.IsNullOrEmpty(declaredStat))
                    {
                        Finish(
                            false,
                            "runtime.survivor_upgrade_contract: offered choice has no observableStatId; "
                                + $"upgrade={definition?.upgradeId ?? "unknown"}."
                        );
                        return;
                    }
                    if (
                        definition.expectedStatChange != "change"
                        && definition.expectedStatChange != "increase"
                        && definition.expectedStatChange != "decrease"
                    )
                    {
                        Finish(
                            false,
                            "runtime.survivor_upgrade_contract: invalid expectedStatChange; "
                                + $"upgrade={definition.upgradeId}; direction={definition.expectedStatChange}."
                        );
                        return;
                    }
                    if (!TryFindGameplayStatSource(declaredStat, out _, out _))
                    {
                        Finish(
                            false,
                            "runtime.survivor_upgrade_contract: no unique live IGameplayStatSource "
                                + $"exposes '{declaredStat}' for {definition.upgradeId}."
                        );
                        return;
                    }
                }
            }

            var movement = UnityEngine.Object.FindFirstObjectByType<TopDownMovementModule>();
            var autoTarget = UnityEngine.Object.FindFirstObjectByType<AutoTargetSystemModule>();
            var moveSpeedBefore = movement?.MoveSpeed ?? -1f;
            var damageBefore = autoTarget?.Damage ?? -1f;
            var attackSpeedBefore = autoTarget?.AttacksPerSecond ?? -1f;
            var projectileCountBefore = autoTarget?.ProjectileCount ?? -1;
            var maximumHealthBefore = playerHealth?.Maximum ?? -1f;
            var currentHealthBefore = playerHealth?.Current ?? -1f;
            var selectedIndex = SelectObservableSurvivorUpgrade(upgrades, playerHealth);
            var selectedUpgrade = upgrades.CurrentChoices[selectedIndex].Upgrade;
            var selectedUpgradeId = selectedUpgrade?.upgradeId;
            var statId = selectedUpgrade?.observableStatId?.Trim() ?? string.Empty;
            var requiresEffectContract = IsAgentHarnessProject();
            if (requiresEffectContract && string.IsNullOrEmpty(statId))
            {
                Finish(
                    false,
                    "runtime.survivor_upgrade_contract: selected choice has no observableStatId; "
                        + $"selected_upgrade={selectedUpgradeId ?? "unknown"}. "
                        + "Declare the gameplay value changed by this choice on UpgradeDefinition."
                );
                return;
            }
            MonoBehaviour statSource = null;
            var statBefore = 0f;
            if (
                !string.IsNullOrEmpty(statId)
                && !TryFindGameplayStatSource(statId, out statSource, out statBefore)
            )
            {
                Finish(
                    false,
                    "runtime.survivor_upgrade_contract: no unique live IGameplayStatSource "
                        + $"exposes '{statId}' for {selectedUpgradeId ?? "unknown"}."
                );
                return;
            }
            if (!upgrades.Select(selectedIndex))
            {
                Finish(
                    false,
                    "runtime.survivor_upgrade_selection: selected choice could not be selected"
                );
                return;
            }
            var statAfter = 0f;
            var declaredEffectChanged =
                statSource != null
                && statSource is IGameplayStatSource gameplaySource
                && gameplaySource.TryGetGameplayStat(statId, out statAfter)
                && StatChangedInExpectedDirection(
                    statBefore,
                    statAfter,
                    selectedUpgrade?.expectedStatChange
                );
            var legacyEffectChanged =
                (movement != null && !Mathf.Approximately(movement.MoveSpeed, moveSpeedBefore))
                || (
                    autoTarget != null
                    && (
                        !Mathf.Approximately(autoTarget.Damage, damageBefore)
                        || !Mathf.Approximately(autoTarget.AttacksPerSecond, attackSpeedBefore)
                        || autoTarget.ProjectileCount != projectileCountBefore
                    )
                )
                || (
                    playerHealth != null
                    && (
                        !Mathf.Approximately(playerHealth.Maximum, maximumHealthBefore)
                        || !Mathf.Approximately(playerHealth.Current, currentHealthBefore)
                    )
                );
            var upgradeChangedState = !string.IsNullOrEmpty(statId)
                ? declaredEffectChanged
                : !requiresEffectContract && legacyEffectChanged;
            if (!upgradeChangedState)
            {
                Finish(
                    false,
                    "runtime.survivor_upgrade_effect: selected choice did not change its declared "
                        + "live gameplay stat in the expected direction; "
                        + $"selected_upgrade={selectedUpgradeId ?? "unknown"}; "
                        + $"observable_stat_id={statId}; stat_before={statBefore:0.###}; "
                        + $"stat_after={statAfter:0.###}; "
                        + $"expected_change={selectedUpgrade?.expectedStatChange ?? "change"}. "
                        + "Verify the selected effect mutates the stat source, not just the UI."
                );
                return;
            }
            MarkCausalTransition("survivor.choice_to_stat");

            Metrics.passed_scenarios.Add("survivor_spawn_chase_attack_progression");
            Debug.Log("UNITY_VALIDATION_SCENARIO_OK:survivor_spawn_chase_attack_progression");
            Debug.Log("UNITY_VALIDATION_PLAN_OK:1");
            Finish(
                true,
                "runtime.survivor_like: enemy spawned, chased Player, and camera followed"
            );
        }

        private static int SelectObservableSurvivorUpgrade(
            UpgradeSelectionSystemModule upgrades,
            HealthComponent health
        )
        {
            var fullHealth = health != null && Mathf.Approximately(health.Current, health.Maximum);
            var fallback = 0;
            var requireContract = IsAgentHarnessProject();
            for (var index = 0; index < upgrades.CurrentChoices.Count; index++)
            {
                var choice = upgrades.CurrentChoices[index].Upgrade;
                var id = choice?.upgradeId ?? string.Empty;
                var healing =
                    id.Contains("heal", StringComparison.OrdinalIgnoreCase)
                    || id.Contains("restore", StringComparison.OrdinalIgnoreCase)
                    || id.Contains("recover", StringComparison.OrdinalIgnoreCase);
                if (healing && fullHealth)
                {
                    continue;
                }
                fallback = index;
                if (requireContract)
                {
                    if (!string.IsNullOrWhiteSpace(choice?.observableStatId))
                    {
                        return index;
                    }
                    continue;
                }
                if (
                    id.Contains("count", StringComparison.OrdinalIgnoreCase)
                    || id.Contains("damage", StringComparison.OrdinalIgnoreCase)
                    || id.Contains("speed", StringComparison.OrdinalIgnoreCase)
                    || id.Contains("size", StringComparison.OrdinalIgnoreCase)
                    || id.Contains("radius", StringComparison.OrdinalIgnoreCase)
                    || id.Contains("range", StringComparison.OrdinalIgnoreCase)
                    || id.Contains("max_health", StringComparison.OrdinalIgnoreCase)
                )
                {
                    return index;
                }
            }
            return fallback;
        }

        private static bool TryFindGameplayStatSource(
            string statId,
            out MonoBehaviour source,
            out float value
        )
        {
            return TryFindGameplayStatSource(statId, out source, out value, out _);
        }

        private static bool TryFindGameplayStatSource(
            string statId,
            out MonoBehaviour source,
            out float value,
            out int matches
        )
        {
            source = null;
            value = 0f;
            matches = 0;
            foreach (var component in SceneObjects<MonoBehaviour>())
            {
                if (
                    component == null
                    || !component.isActiveAndEnabled
                    || component is UpgradeSelectionSystemModule
                    || component.GetComponentInParent<Canvas>() != null
                    || component is not IGameplayStatSource gameplaySource
                    || !gameplaySource.TryGetGameplayStat(statId, out var observed)
                    || float.IsNaN(observed)
                    || float.IsInfinity(observed)
                )
                {
                    continue;
                }
                matches++;
                source = component;
                value = observed;
            }
            if (matches != 1)
            {
                source = null;
                value = 0f;
                return false;
            }
            return true;
        }

        private static bool ValidateSurvivorUpgradePool(out string issue)
        {
            issue = string.Empty;
            var upgrades = UnityEngine.Object.FindFirstObjectByType<UpgradeSelectionSystemModule>();
            if (upgrades == null || upgrades.UpgradePool.Count == 0)
            {
                return true;
            }

            var failures = new List<string>();
            foreach (var definition in upgrades.UpgradePool)
            {
                var upgradeId = definition?.upgradeId ?? "unknown";
                var statId = definition?.observableStatId?.Trim() ?? string.Empty;
                if (string.IsNullOrEmpty(statId))
                {
                    failures.Add($"{upgradeId}: observableStatId is missing");
                    continue;
                }
                if (
                    definition.expectedStatChange != "change"
                    && definition.expectedStatChange != "increase"
                    && definition.expectedStatChange != "decrease"
                )
                {
                    failures.Add($"{upgradeId}: expectedStatChange is invalid");
                }
                if (!TryFindGameplayStatSource(statId, out _, out _, out var matches))
                {
                    failures.Add(
                        $"{upgradeId}: '{statId}' has {matches} live gameplay stat sources; expected 1"
                    );
                }
            }
            issue = string.Join("; ", failures);
            return failures.Count == 0;
        }

        private static bool StatChangedInExpectedDirection(
            float before,
            float after,
            string direction
        )
        {
            if (float.IsNaN(after) || float.IsInfinity(after) || Mathf.Approximately(before, after))
            {
                return false;
            }
            return direction?.ToLowerInvariant() switch
            {
                "increase" => after > before,
                "decrease" => after < before,
                _ => true,
            };
        }

        private static void BeginAutoTraversalTest()
        {
            LevelPlan levelPlan;
            try
            {
                levelPlan = LevelPlan.Load();
            }
            catch (Exception error)
            {
                Finish(false, "runtime.level_plan_load: " + error.Message);
                return;
            }

            traversalPhase = 3;
            player.transform.position = new Vector3(
                levelPlan.player_spawn.x,
                levelPlan.player_spawn.y,
                0f
            );
            playerBody.linearVelocity = Vector2.zero;
            Physics2D.SyncTransforms();
            routeGoalX = levelPlan.goal.x - 1f;
            routeBestX = player.transform.position.x;
            routePreviousX = routeBestX;
            var routeDistance = Mathf.Max(0f, routeGoalX - routeBestX);
            routeTimeoutSeconds = Mathf.Clamp(routeDistance / 3f + 10f, 12f, 180f);
            // The route budget begins after checkpoint and hazard checks. Leave time for
            // collectible/goal checks as well; otherwise a long valid level hits the
            // process-wide deadline before its own traversal deadline.
            deadline = Math.Max(
                deadline,
                EditorApplication.timeSinceStartup + routeTimeoutSeconds + 15f
            );
            routeLastProgressAt = Time.timeSinceLevelLoad;
            RouteObstacleXs.Clear();
            var firstPlatform = true;
            foreach (var zone in levelPlan.zones)
            {
                foreach (var platform in zone.platforms)
                {
                    if (!firstPlatform)
                    {
                        // Platform edges and upward steps are traversal obstacles too. The old
                        // smoke runner only anticipated hazards and enemies, so it could walk
                        // directly into the vertical face of a higher landing and remain stuck.
                        RouteObstacleXs.Add(platform.x - platform.width * 0.5f);
                    }

                    firstPlatform = false;
                }

                foreach (var hazardPlan in zone.hazards)
                {
                    RouteObstacleXs.Add(hazardPlan.x);
                }
            }
            foreach (
                var enemy in UnityEngine.Object.FindObjectsByType<PrototypePatrolEnemy>(
                    FindObjectsSortMode.None
                )
            )
            {
                // Patrol enemies can move well to the left of their authored spawn point. Jump
                // before the complete patrol range instead of waiting for the nominal plan X.
                RouteObstacleXs.Add(enemy.transform.position.x - enemy.Range);
            }
            RouteObstacleXs.Sort();
            phaseStartedAt = Time.realtimeSinceStartup;
            InputAdapterModule.TestMovement = Vector2.right;
            InputAdapterModule.TestConfirmPressed = true;
        }

        private static void TickAutoTraversal(Vector3 position)
        {
            var now = Time.timeSinceLevelLoad;
            if (position.x < routePreviousX - 3f)
            {
                Metrics.deaths++;
            }
            routePreviousX = position.x;
            foreach (var obstacleX in RouteObstacleXs)
            {
                var distance = obstacleX - position.x;
                if (distance >= 0f && distance < 2f && playerBody.linearVelocity.y < 1f)
                {
                    playerBody.linearVelocity = new Vector2(playerBody.linearVelocity.x, 12f);
                    break;
                }
            }
            if (position.x > routeBestX + 0.15f)
            {
                routeBestX = position.x;
                routeLastProgressAt = now;
            }
            if (now - routeLastProgressAt > 1.5f)
            {
                Metrics.stuck_seconds += Time.deltaTime;
            }
            if (now - routeLastProgressAt > 5f)
            {
                Finish(
                    false,
                    $"runtime.route_no_progress: best_x={routeBestX:F2}, "
                        + $"current=({position.x:F2},{position.y:F2}), "
                        + $"velocity=({playerBody.linearVelocity.x:F2},{playerBody.linearVelocity.y:F2}), "
                        + $"goal_x={routeGoalX:F2}"
                );
                return;
            }
            if (position.x >= routeGoalX)
            {
                Metrics.last_reached_zone = "mastery";
                InputAdapterModule.TestConfirmPressed = false;
                BeginCollectibleTest();
                return;
            }
            if (PhaseElapsed > routeTimeoutSeconds)
            {
                Finish(
                    false,
                    $"runtime.route_blocked: best_x={routeBestX:F2}, goal_x={routeGoalX:F2}, "
                        + $"timeout={routeTimeoutSeconds:F2}s"
                );
            }
        }

        private static void BeginValidationPlanTests()
        {
            try
            {
                validationPlan = ValidationPlan.Load();
            }
            catch (Exception error)
            {
                Finish(false, "runtime.validation_plan_load: " + error.Message);
                return;
            }

            foreach (
                var scenarioId in new[]
                {
                    "feature_binding",
                    "checkpoint_recovery",
                    "start_to_goal",
                }
            )
            {
                if (!validationPlan.HasScenario(scenarioId))
                {
                    Finish(false, "runtime.validation_scenario_missing: " + scenarioId);
                    return;
                }
            }

            if (!ValidateRequiredSceneObjects() || !ValidateRuntimeFeatureBindings())
            {
                return;
            }

            collectibleSystem = UnityEngine.Object.FindFirstObjectByType<CollectibleSystemModule>();
            goalSystem = UnityEngine.Object.FindFirstObjectByType<GoalSystemModule>();
            stageController =
                UnityEngine.Object.FindFirstObjectByType<PrototypePlatformerStageController>();
            playerHealth = player.GetComponent<HealthComponent>();
            checkpoint = null;
            foreach (
                var candidate in UnityEngine.Object.FindObjectsByType<PrototypeCheckpoint>(
                    FindObjectsSortMode.None
                )
            )
            {
                if (
                    candidate != null
                    && candidate.isActiveAndEnabled
                    && (
                        checkpoint == null || candidate.CheckpointIndex < checkpoint.CheckpointIndex
                    )
                )
                {
                    checkpoint = candidate;
                }
            }

            hazard = null;
            var nearestHazardDistance = float.PositiveInfinity;
            foreach (
                var candidate in UnityEngine.Object.FindObjectsByType<PrototypeHazard>(
                    FindObjectsSortMode.None
                )
            )
            {
                if (candidate == null || !candidate.isActiveAndEnabled || candidate.Damage <= 0f)
                {
                    continue;
                }
                var distance =
                    checkpoint == null
                        ? candidate.transform.position.sqrMagnitude
                        : (
                            candidate.transform.position - checkpoint.transform.position
                        ).sqrMagnitude;
                if (distance < nearestHazardDistance)
                {
                    hazard = candidate;
                    nearestHazardDistance = distance;
                }
            }
            goalActor = UnityEngine.Object.FindFirstObjectByType<PrototypeGoal>();
            collectibles = UnityEngine.Object.FindObjectsByType<PrototypeCollectible>(
                FindObjectsInactive.Include,
                FindObjectsSortMode.None
            );
            Array.Sort(collectibles, (left, right) => string.CompareOrdinal(left.name, right.name));
            compactPlatformer =
                LevelPlan.Load().zones.Count == 1 && checkpoint == null && hazard == null;
            if (compactPlatformer)
            {
                if (
                    collectibleSystem == null
                    || goalSystem == null
                    || stageController == null
                    || playerHealth == null
                    || goalActor == null
                    || (collectibleSystem.RequiredCount > 0 && collectibles.Length == 0)
                )
                {
                    Finish(false, "runtime.validation_fixture_missing");
                    return;
                }
                MarkScenarioPassed("feature_binding");
                InputAdapterModule.TestMovement = Vector2.zero;
                InputAdapterModule.TestDashPressed = false;
                InputAdapterModule.TestConfirmPressed = false;
                traversalPhase = 15;
                TeleportPlayer(new Vector3(player.transform.position.x, -10f, 0f));
                return;
            }
            if (
                collectibleSystem == null
                || goalSystem == null
                || stageController == null
                || playerHealth == null
                || checkpoint == null
                || hazard == null
                || goalActor == null
                || collectibles.Length == 0
            )
            {
                Finish(false, "runtime.validation_fixture_missing");
                return;
            }

            MarkScenarioPassed("feature_binding");
            InputAdapterModule.TestMovement = Vector2.zero;
            InputAdapterModule.TestDashPressed = false;
            InputAdapterModule.TestConfirmPressed = false;
            collectibleIndex = 0;
            BeginCheckpointTest();
        }

        private static bool ValidateRequiredSceneObjects()
        {
            foreach (var objectName in validationPlan.required_scene_objects)
            {
                if (GameObject.Find(objectName) == null)
                {
                    Finish(false, "runtime.required_scene_object_missing: " + objectName);
                    return false;
                }
            }

            return true;
        }

        private static bool ValidateRuntimeFeatureBindings()
        {
            var moduleIds = new HashSet<string>(StringComparer.Ordinal);
            foreach (
                var module in UnityEngine.Object.FindObjectsByType<GameModuleBehaviour>(
                    FindObjectsSortMode.None
                )
            )
            {
                if (module.IsInitialized)
                {
                    moduleIds.Add(module.ModuleId);
                }
            }

            foreach (var binding in validationPlan.required_feature_bindings)
            {
                var moduleId = ModuleComponentCatalog.ResolveFeatureBindingModuleId(binding);
                var isBound = moduleIds.Contains(moduleId);
                if (binding == "health_damage")
                {
                    isBound |= player.GetComponent<HealthComponent>() != null;
                }
                if (!isBound)
                {
                    Metrics.unused_requested_features.Add(binding);
                    Finish(false, "runtime.required_feature_unbound: " + binding);
                    return false;
                }
            }

            return true;
        }

        private static float PlayerCheckpointDistance()
        {
            var playerCollider = player.GetComponent<Collider2D>();
            var nearestPoint =
                playerCollider != null
                    ? playerCollider.ClosestPoint(stageController.CurrentCheckpoint)
                    : (Vector2)player.transform.position;
            return Vector2.Distance(nearestPoint, stageController.CurrentCheckpoint);
        }

        private static void BeginCollectibleTest()
        {
            traversalPhase = 10;
            // Traversal may collect a gem before this phase starts. That is valid gameplay
            // evidence, so do not try to collect the inactive object a second time.
            if (collectibleSystem.RequirementMet)
            {
                if (collectibleSystem.CollectedCount > 0)
                {
                    MarkCausalTransition("platformer.collectible_to_progress");
                }
                BeginGoalTest();
                return;
            }
            while (
                collectibleIndex < collectibles.Length
                && (
                    collectibles[collectibleIndex] == null
                    || !collectibles[collectibleIndex].isActiveAndEnabled
                )
            )
            {
                collectibleIndex++;
            }
            if (collectibleIndex >= collectibles.Length)
            {
                if (!collectibleSystem.RequirementMet)
                {
                    Finish(
                        false,
                        "runtime.collectible_requirement: no live collectible remains before the requirement was met"
                    );
                    return;
                }
                BeginGoalTest();
                return;
            }
            collectedBefore = collectibleSystem.CollectedCount;
            TeleportPlayer(collectibles[collectibleIndex].transform.position);
        }

        private static void BeginCheckpointTest()
        {
            traversalPhase = 11;
            TeleportPlayer(checkpoint.transform.position);
        }

        private static void BeginHazardTest()
        {
            traversalPhase = 12;
            playerHealth.SetMaximum(playerHealth.Maximum);
            healthBeforeHazard = playerHealth.Current;
            hazardContactStarted = false;
            hazardDamageObserved = false;
            hazardTestStartedAt = Time.timeSinceLevelLoad;
            playerHealth.Changed -= OnHazardHealthChanged;
            playerHealth.Changed += OnHazardHealthChanged;
            phaseStartedAt = Time.realtimeSinceStartup;
        }

        private static void OnHazardHealthChanged(float current, float maximum)
        {
            // A lethal hit may synchronously recover and refill health before the next validator
            // tick. Preserve the transient decrease instead of sampling only the final value.
            if (current < healthBeforeHazard || current < maximum)
            {
                hazardDamageObserved = true;
            }
        }

        private static void BeginGoalTest()
        {
            traversalPhase = 13;
            TeleportPlayer(goalActor.transform.position);
        }

        private static void TeleportPlayer(Vector3 position)
        {
            player.transform.position = position;
            playerBody.linearVelocity = Vector2.zero;
            Physics2D.SyncTransforms();
            phaseStartedAt = Time.realtimeSinceStartup;
        }

        private static void TickValidationPlan()
        {
            if (PhaseElapsed < 0.25f)
            {
                return;
            }

            if (traversalPhase == 15)
            {
                if (PlayerCheckpointDistance() > 0.75f)
                {
                    Finish(false, "runtime.fall_respawn: player did not return to stage start");
                    return;
                }
                Metrics.deaths++;
                MarkScenarioPassed("checkpoint_recovery");
                MarkCausalTransition("platformer.fall_to_checkpoint");
                BeginAutoTraversalTest();
                return;
            }
            if (traversalPhase == 10)
            {
                if (collectibleSystem.CollectedCount <= collectedBefore)
                {
                    Finish(false, "runtime.collectible_trigger: count did not increase");
                    return;
                }
                MarkCausalTransition("platformer.collectible_to_progress");
                collectibleIndex++;
                BeginCollectibleTest();
                return;
            }

            if (traversalPhase == 11)
            {
                if (stageController.CheckpointIndex < checkpoint.CheckpointIndex)
                {
                    Finish(false, "runtime.checkpoint_trigger: checkpoint was not activated");
                    return;
                }
                BeginHazardTest();
                return;
            }

            if (traversalPhase == 12)
            {
                if (hazardDamageObserved)
                {
                    MarkCausalTransition("platformer.hazard_to_health");
                    playerHealth.Changed -= OnHazardHealthChanged;
                    // Verify the requested recovery path after proving contact damage.
                    if (stageController.RespawnOnDeath)
                    {
                        if (playerHealth.IsAlive && PlayerCheckpointDistance() > 0.75f)
                        {
                            playerHealth.Damage(playerHealth.Current);
                        }
                    }
                    else
                    {
                        TeleportPlayer(new Vector3(player.transform.position.x, -10f, 0f));
                    }
                    traversalPhase = 14;
                    phaseStartedAt = Time.realtimeSinceStartup;
                    return;
                }

                if (Time.timeSinceLevelLoad - hazardTestStartedAt >= 6f)
                {
                    playerHealth.Changed -= OnHazardHealthChanged;
                    Finish(false, "runtime.hazard_damage: player health did not decrease");
                    return;
                }

                if (!hazardContactStarted)
                {
                    healthBeforeHazard = playerHealth.Current;
                    hazardContactStarted = true;
                    TeleportPlayer(hazard.transform.position);
                    return;
                }

                // Invulnerability or an active dash may legitimately reject this trigger entry.
                // Move out before retrying so the next contact produces a fresh OnTriggerEnter2D.
                hazardContactStarted = false;
                TeleportPlayer(hazard.transform.position + Vector3.up * 4f);
                return;
            }

            if (traversalPhase == 14)
            {
                Metrics.deaths++;
                if (PlayerCheckpointDistance() > 0.75f)
                {
                    // Death recovery may finish in a coroutine on the next frame.
                    // Allow a short transition window, then keep the same causal check.
                    if (Time.realtimeSinceStartup - phaseStartedAt < 1.5f)
                    {
                        return;
                    }
                    var distance = PlayerCheckpointDistance();
                    Finish(
                        false,
                        "runtime.checkpoint_respawn: player did not return to checkpoint; "
                            + $"player={player.transform.position}, "
                            + $"checkpoint={stageController.CurrentCheckpoint}, "
                            + $"distance={distance:F2}"
                    );
                    return;
                }
                MarkScenarioPassed("checkpoint_recovery");
                MarkCausalTransition(
                    stageController.RespawnOnDeath
                        ? "platformer.death_to_checkpoint"
                        : "platformer.fall_to_checkpoint"
                );
                BeginAutoTraversalTest();
                return;
            }

            if (traversalPhase == 13)
            {
                if (!goalSystem.IsCompleted)
                {
                    Finish(false, "runtime.goal_trigger: clear state was not entered");
                    return;
                }
                MarkScenarioPassed("start_to_goal");
                MarkCausalTransition("platformer.requirements_to_clear");
                if (PassedScenarios.Count != validationPlan.scenarios.Count)
                {
                    Finish(
                        false,
                        $"runtime.validation_scenario_count: expected={validationPlan.scenarios.Count}, "
                            + $"passed={PassedScenarios.Count}"
                    );
                    return;
                }
                Debug.Log($"UNITY_VALIDATION_PLAN_OK:{PassedScenarios.Count}");
                Finish(true, "runtime.smoke: movement, requested features, recovery, clear flow");
            }
        }

        private static void MarkScenarioPassed(string scenarioId)
        {
            if (PassedScenarios.Add(scenarioId))
            {
                Metrics.passed_scenarios.Add(scenarioId);
                Metrics.last_reached_zone = scenarioId switch
                {
                    "feature_binding" => "tutorial",
                    "checkpoint_recovery" => "challenge",
                    "start_to_goal" => "mastery",
                    _ => Metrics.last_reached_zone,
                };
                Debug.Log("UNITY_VALIDATION_SCENARIO_OK:" + scenarioId);
            }
        }

        private static void MarkCausalTransition(string transitionId)
        {
            if (!Metrics.passed_transitions.Contains(transitionId))
            {
                Metrics.passed_transitions.Add(transitionId);
                Debug.Log("UNITY_CAUSAL_TRANSITION_OK:" + transitionId);
            }
        }

        private static void BeginAirDashTest()
        {
            traversalPhase = 1;
            player.transform.position = new Vector3(0f, 2f, 0f);
            playerBody.linearVelocity = Vector2.zero;
            phaseStartPosition = player.transform.position;
            phaseStartedAt = Time.realtimeSinceStartup;
            InputAdapterModule.TestMovement = Vector2.right;
            InputAdapterModule.TestDashPressed = true;
        }

        private static void BeginWallClimbTest()
        {
            traversalPhase = 2;
            InputAdapterModule.TestDashPressed = false;
            InputAdapterModule.TestConfirmPressed = false;
            player.transform.position = new Vector3(0f, 2f, 0f);
            playerBody.linearVelocity = Vector2.zero;
            testWall = new GameObject("RuntimeSmokeWall");
            testWall.transform.position = new Vector3(0.65f, 2f, 0f);
            var collider = testWall.AddComponent<BoxCollider2D>();
            collider.size = new Vector2(0.25f, 4f);
            Physics2D.SyncTransforms();
            phaseStartPosition = player.transform.position;
            phaseStartedAt = Time.realtimeSinceStartup;
            InputAdapterModule.TestMovement = Vector2.one;
        }

        private static void Finish(bool passed, string detail)
        {
            if (passed)
            {
                foreach (
                    var probe in UnityEngine.Object.FindObjectsByType<ValidationProbe>(
                        FindObjectsSortMode.None
                    )
                )
                {
                    foreach (var record in probe.Records)
                    {
                        if (record.passed)
                            continue;
                        var failure = record.eventId + ":" + record.message;
                        Metrics.validation_failures.Add(failure);
                        passed = false;
                        detail = "runtime.validation_probe_failed: " + failure;
                    }
                }
            }
            SessionState.SetBool(Active, false);
            InputAdapterModule.TestInputEnabled = false;
            InputAdapterModule.TestDashPressed = false;
            if (playerHealth != null)
                playerHealth.Changed -= OnHazardHealthChanged;
            if (testWall != null)
                UnityEngine.Object.Destroy(testWall);
            EditorApplication.update -= Tick;
            Application.logMessageReceived -= OnLog;
            Metrics.completed = passed;
            Metrics.elapsed_seconds = Mathf.Max(0f, Time.timeSinceLevelLoad - runStartedAt);
            if (!passed)
            {
                var separator = detail.IndexOf(':');
                Metrics.failed_transition = separator >= 0 ? detail[..separator] : detail;
            }
            Debug.Log("UNITY_PLAYTEST_METRICS:" + JsonUtility.ToJson(Metrics));
            Debug.Log(
                (passed ? "UNITY_RUNTIME_SMOKE_OK: " : "UNITY_RUNTIME_SMOKE_FAILED: ") + detail
            );
            EditorApplication.Exit(passed ? 0 : 1);
        }
    }
}
