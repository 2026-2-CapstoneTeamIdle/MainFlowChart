using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using TeamIdle.GameTemplate.Card;
using TeamIdle.GameTemplate.Common;
using TeamIdle.GameTemplate.Core;
using TeamIdle.GameTemplate.Platformer;
using TeamIdle.GameTemplate.Prototype;
using TeamIdle.GameTemplate.RaisingSimulation;
using TeamIdle.GameTemplate.SurvivorLike;
using TeamIdle.GameTemplate.TowerDefense;
using TeamIdle.GameTemplate.VisualNovel;
using UnityEditor;
using UnityEngine;

namespace TeamIdle.GameTemplate.Editor
{
    public static class PrefabSceneAssembler
    {
        private const float PlatformerPlayerWidth = 0.8f;
        private const float PlatformerPlayerHeight = 1.2f;

        // Draw order so generated art overlaps naturally: background < ground < props
        // (goal, checkpoint) < pickups and hazards < enemies < player.
        private const int PlatformSortingOrder = -10;
        private const int LandmarkSortingOrder = -5;
        private const int PickupSortingOrder = 2;
        private const int EnemySortingOrder = 5;
        private const int PlayerSortingOrder = 10;
        private const float PlatformerMinimumLandingWidth = 2.4f;
        private const float PlatformerMaximumHorizontalGap = 1.35f;
        private const float PlatformerMaximumStepUp = 1.15f;

        public const string GeneratedPrefabRoot = "Assets/GameTemplate/Generated/Prefabs";
        public const string GeneratedVisualRoot =
            "Assets/GameTemplate/Generated/PlaceholderVisuals";
        public const string ReportPath = "Assets/GameTemplate/Generated/SceneAssemblyReport.json";

        [Serializable]
        private sealed class AssemblyReport
        {
            public string genre = string.Empty;
            public string scene = string.Empty;
            public int sceneObjectCount;
            public List<string> generatedPrefabs = new();
            public List<string> roots = new();
        }

        private sealed class AssemblyContext
        {
            public GameTemplateConfig Config;
            public GameImplementationPlan Plan;
            public GameBlueprint Blueprint;
            public LevelPlan Level;
            public ContentPlan Content;
            public BalancePlan Balance;
            public PresentationPlan Presentation;
            public Transform Modules;
            public Transform Environment;
            public Transform Entities;
            public Transform Ui;
            public Camera Camera;
            public AssemblyReport Report;
            public bool AgentHarnessMode;
        }

        public static void Assemble(
            GameTemplateConfig config,
            Transform moduleRoot,
            Camera sceneCamera,
            ValidationProbe validation
        )
        {
            if (config == null)
                throw new ArgumentNullException(nameof(config), "Scene assembly requires config.");
            if (moduleRoot == null)
                throw new ArgumentNullException(
                    nameof(moduleRoot),
                    "Scene assembly requires modules."
                );
            if (sceneCamera == null)
                throw new ArgumentNullException(
                    nameof(sceneCamera),
                    "Scene assembly requires a camera."
                );

            EnsureAssetFolder(GeneratedPrefabRoot);
            EnsureAssetFolder(GeneratedVisualRoot);
            DeleteGeneratedAssets();

            var generatedRoot = new GameObject("GeneratedGame").transform;
            var environment = CreateRoot("Environment", generatedRoot);
            var entities = CreateRoot("Entities", generatedRoot);
            var ui = CreateRoot("UI", generatedRoot);
            // Keep the required UI root independent of component.name assignments in generated code.
            var controller = CreateRoot("SceneController", ui)
                .gameObject.AddComponent<PrototypeSceneController>();
            controller.Configure(config.GameTitle, config.Genre);

            var report = new AssemblyReport
            {
                genre = config.Genre,
                scene = TemplateProjectBuilder.ScenePath,
                roots = new List<string>
                {
                    "GeneratedGame/Environment",
                    "GeneratedGame/Entities",
                    "GeneratedGame/UI",
                },
            };
            var context = new AssemblyContext
            {
                Config = config,
                Plan = GameImplementationPlan.Load(),
                Blueprint = GameBlueprint.Load(),
                Level = LevelPlan.Load(),
                Content = ContentPlan.Load(),
                Balance = BalancePlan.Load(),
                Presentation = PresentationPlan.Load(),
                Modules = moduleRoot,
                Environment = environment,
                Entities = entities,
                Ui = ui,
                Camera = sceneCamera,
                Report = report,
                AgentHarnessMode = IsAgentHarnessProject(),
            };

            context.Blueprint.ApplyContentTo(context.Plan);

            CreateBackground(
                context,
                context.Blueprint.BackgroundColor(new Color(0.055f, 0.065f, 0.09f, 1f))
            );
            switch (config.Genre)
            {
                case "Platformer":
                    AssemblePlatformer(context);
                    break;
                case "TowerDefense":
                    AssembleTowerDefense(context);
                    break;
                case "CardGame":
                    AssembleCardGame(context);
                    break;
                case "VisualNovel":
                    AssembleVisualNovel(context);
                    break;
                case "RaisingSimulation":
                    AssembleRaisingSimulation(context);
                    break;
                case "SurvivorLike":
                    AssembleSurvivorLike(context);
                    break;
                default:
                    validation.Fail("scene.unsupported_genre", config.Genre);
                    break;
            }

            ApplyBlueprintEntities(context);
            AttachGeneratedFeatureBinder(context, generatedRoot.gameObject);
            report.sceneObjectCount = generatedRoot.GetComponentsInChildren<Transform>(true).Length;
            File.WriteAllText(ReportPath, JsonUtility.ToJson(report, true));
            AssetDatabase.ImportAsset(ReportPath, ImportAssetOptions.ForceUpdate);
            validation.Pass(
                "scene.assembled",
                $"{config.Genre}:{report.sceneObjectCount}:{report.generatedPrefabs.Count}"
            );
        }

        public static void ValidateCurrentSceneForBatch(GameTemplateConfig config)
        {
            var generatedRoot = GameObject.Find("GeneratedGame");
            RequireObject(generatedRoot, "GeneratedGame");
            RequireObject(generatedRoot.transform.Find("Environment"), "GeneratedGame/Environment");
            RequireObject(generatedRoot.transform.Find("Entities"), "GeneratedGame/Entities");
            RequireObject(generatedRoot.transform.Find("UI"), "GeneratedGame/UI");
            RequireObject(
                generatedRoot.GetComponentInChildren<PrototypeSceneController>(true),
                "PrototypeSceneController"
            );
            var featureBinder = generatedRoot.GetComponent<GeneratedFeatureBinder>();
            RequireObject(featureBinder, "GeneratedFeatureBinder");
            var implementationPlan = GameImplementationPlan.Load();
            var blueprint = GameBlueprint.Load();
            var levelPlan = LevelPlan.Load();
            var contentPlan = ContentPlan.Load();
            var balancePlan = BalancePlan.Load();
            var presentationPlan = PresentationPlan.Load();
            var validationPlan = ValidationPlan.Load();
            blueprint.ApplyContentTo(implementationPlan);
            if (implementationPlan.playtest_scenarios.Count < 3)
            {
                throw new InvalidOperationException(
                    "At least three playtest scenarios are required."
                );
            }

            var moduleRoot = GameObject.Find("Modules");
            RequireObject(moduleRoot, "Modules");
            var generatedFeatureCount = 0;
            foreach (var behaviour in moduleRoot.GetComponentsInChildren<MonoBehaviour>(true))
            {
                if (
                    behaviour
                        .GetType()
                        .GetCustomAttributes(typeof(GeneratedGameModuleAttribute), false)
                        .Length == 0
                )
                {
                    continue;
                }

                if (behaviour is not IGeneratedFeatureModule)
                {
                    throw new InvalidOperationException(
                        $"Generated module must implement IGeneratedFeatureModule: {behaviour.GetType().Name}"
                    );
                }

                generatedFeatureCount++;
            }

            // Batch scene validation runs outside Play Mode, so GameBootstrap has not initialized
            // runtime modules yet. Seed host-owned bindings that generated modules may inspect.
            var batchPlayer = FindChildByName(generatedRoot.transform, "Player");
            var batchHealth =
                batchPlayer == null ? null : batchPlayer.GetComponent<HealthComponent>();
            moduleRoot
                .GetComponentInChildren<HealthDamageSystemModule>(true)
                ?.BindPlayer(batchHealth);
            var boundFeatureCount = featureBinder.BindNow();
            if (boundFeatureCount != generatedFeatureCount)
            {
                throw new InvalidOperationException(
                    $"Expected {generatedFeatureCount} generated feature bindings but found {boundFeatureCount}."
                );
            }

            var expectedObjects = new Dictionary<string, string[]>
            {
                ["Platformer"] = levelPlan.zones.Any(zone => zone.collectibles.Count > 0)
                    ? new[] { "Player", "Ground", "StageGoal", "Collectible_1" }
                    : new[] { "Player", "Ground", "StageGoal" },
                ["TowerDefense"] = new[] { "EnemyPath", "Base" },
                ["CardGame"] = new[] { "OpponentArea", "PlayerArea", "CardSlot_1" },
                ["VisualNovel"] = new[] { "SceneBackground", "CharacterLeft", "CharacterRight" },
                ["RaisingSimulation"] = new[] { "Room", "Trainee", "ActivityCard_1" },
                ["SurvivorLike"] = IsAgentHarnessProject()
                    ? new[] { "Player" }
                    : new[] { "Player", "ArenaMarker_1" },
            };
            if (!expectedObjects.TryGetValue(config.Genre, out var names))
            {
                throw new InvalidOperationException($"Unknown scene profile: {config.Genre}");
            }

            foreach (var name in names)
            {
                RequireObject(FindChildByName(generatedRoot.transform, name), name);
            }

            if (config.Genre == "TowerDefense")
            {
                var startingTower = FindChildByName(generatedRoot.transform, "Tower");
                if (startingTower == null)
                {
                    RequireObject(
                        generatedRoot.GetComponentInChildren<PrototypeTowerBuildController>(true),
                        "TowerBuildController"
                    );
                    if (
                        generatedRoot.GetComponentsInChildren<PrototypeTowerBuildSlot>(true).Length
                        == 0
                    )
                    {
                        throw new InvalidOperationException(
                            "Tower defense scene must contain a starting Tower or at least one tower build slot."
                        );
                    }
                }
            }

            if (config.Genre == "Platformer")
            {
                foreach (var name in validationPlan.required_scene_objects)
                {
                    RequireObject(FindChildByName(generatedRoot.transform, name), name);
                }
                ValidateRequiredFeatureBindings(config, validationPlan);
                ValidatePlatformerTraversal(
                    generatedRoot.transform,
                    levelPlan,
                    contentPlan,
                    balancePlan
                );
                var presentation =
                    generatedRoot.GetComponentInChildren<PrototypePresentationController>(true);
                RequireObject(presentation, "PrototypePresentationController");
                if (!presentation.IsBound)
                {
                    throw new InvalidOperationException(
                        "Platformer presentation controller is not fully bound."
                    );
                }
                RequireObject(
                    FindChildByName(generatedRoot.transform, "PresentationCanvas"),
                    "HUD"
                );
            }

            if (!File.Exists(ReportPath))
            {
                throw new InvalidOperationException(
                    $"Scene assembly report is missing: {ReportPath}"
                );
            }

            Debug.Log($"UNITY_GENERATED_FEATURE_BINDINGS_OK:{boundFeatureCount}");
            Debug.Log(
                $"UNITY_IMPLEMENTATION_PLAN_OK:{implementationPlan.complexity_tier}:"
                    + implementationPlan.playtest_scenarios.Count
            );
            Debug.Log($"UNITY_SCENE_ASSEMBLY_OK:{config.Genre}:{names.Length}");
            Debug.Log(
                $"UNITY_GAME_BLUEPRINT_OK:{blueprint.blueprint_id}:{blueprint.entities.Count}"
            );
            Debug.Log($"UNITY_LEVEL_PLAN_OK:{levelPlan.genre}:{levelPlan.zones.Count}");
            Debug.Log(
                $"UNITY_GAMEPLAY_TUNING_OK:{contentPlan.plan_version}:{balancePlan.plan_version}"
            );
            Debug.Log(
                $"UNITY_PRESENTATION_PLAN_OK:{presentationPlan.plan_version}:"
                    + presentationPlan.feedback_cues.Count
            );
            Debug.Log(
                $"UNITY_VALIDATION_PLAN_STATIC_OK:{validationPlan.plan_version}:"
                    + validationPlan.scenarios.Count
            );
        }

        private static void ValidateRequiredFeatureBindings(
            GameTemplateConfig config,
            ValidationPlan validationPlan
        )
        {
            var selected = new HashSet<string>(config.SelectedModules, StringComparer.Ordinal);
            foreach (var binding in validationPlan.required_feature_bindings)
            {
                var moduleId = ModuleComponentCatalog.ResolveFeatureBindingModuleId(binding);
                if (!selected.Contains(moduleId))
                {
                    throw new InvalidOperationException(
                        $"Validation feature binding is not selected: {binding} -> {moduleId}"
                    );
                }
            }
        }

        private static void ApplyBlueprintEntities(AssemblyContext context)
        {
            foreach (var entity in context.Blueprint.entities)
            {
                if (string.IsNullOrWhiteSpace(entity.entity_id))
                {
                    continue;
                }

                // In agent mode, blueprint entries are requirements for the agent, not
                // decorative blocks. The agent authors the actual scene geometry.
                if (context.AgentHarnessMode && entity.archetype != "player_anchor")
                {
                    continue;
                }

                if (entity.archetype == "player_anchor")
                {
                    var player = FindChildByName(context.Entities, "Player");
                    if (player != null && context.Config.Genre != "Platformer")
                    {
                        player.position = new Vector2(entity.position_x, entity.position_y);
                    }
                    continue;
                }

                // Feature and objective entries describe requirements, not scene geometry.
                // Tower-defense and platformer landmarks are also abstract blueprint markers:
                // the path or the LevelPlan already authors the scene, and rendering them as
                // sprites drops unrelated colored blocks over the route and generated art.
                if (
                    entity.archetype == "feature_marker"
                    || entity.archetype == "objective"
                    || (
                        entity.archetype == "landmark"
                        && (
                            context.Config.Genre == "TowerDefense"
                            || context.Config.Genre == "Platformer"
                        )
                    )
                )
                {
                    continue;
                }

                var color = ColorUtility.TryParseHtmlString(entity.color_hex, out var parsedColor)
                    ? parsedColor
                    : Color.white;
                var parent =
                    entity.archetype == "landmark" ? context.Environment : context.Entities;
                var marker = CreateSpriteObject(
                    $"Blueprint_{entity.entity_id}",
                    parent,
                    new Vector2(entity.position_x, entity.position_y),
                    new Vector2(Mathf.Max(0.1f, entity.scale_x), Mathf.Max(0.1f, entity.scale_y)),
                    color,
                    $"blueprint-{entity.entity_id}",
                    entity.archetype == "landmark" ? -5 : 1
                );
                marker.name = $"Blueprint_{entity.display_name}";
            }

            context.Camera.orthographicSize = Mathf.Max(
                context.Camera.orthographicSize,
                context.Blueprint.scene_height * 0.34f
            );
        }

        private static void AttachGeneratedFeatureBinder(
            AssemblyContext context,
            GameObject generatedRoot
        )
        {
            var player = FindChildByName(context.Entities, "Player");
            var binder = generatedRoot.AddComponent<GeneratedFeatureBinder>();
            binder.Configure(
                player == null ? null : player.gameObject,
                context.Modules,
                context.Environment,
                context.Entities,
                context.Ui
            );
        }

        private static void AssemblePlatformer(AssemblyContext context)
        {
            var levelPlan = context.Level;
            context.Camera.orthographicSize = Mathf.Max(4f, levelPlan.camera_orthographic_size);
            context.Camera.transform.position = new Vector3(0f, 0f, -10f);
            var playerSpawn = ResolvePlatformerSpawn(levelPlan);
            var player = CreateSpriteObject(
                "Player",
                context.Entities,
                playerSpawn,
                new Vector2(PlatformerPlayerWidth, PlatformerPlayerHeight),
                new Color(0.25f, 0.75f, 1f),
                "platformer-player",
                PlayerSortingOrder
            );
            player.tag = "Player";
            var playerBody = player.AddComponent<Rigidbody2D>();
            playerBody.freezeRotation = true;
            playerBody.gravityScale = 3f;
            player.AddComponent<BoxCollider2D>();
            var playerHealth = player.AddComponent<HealthComponent>();
            playerHealth.SetMaximum(context.Balance.Initial("player_health", 3f));
            var stageController =
                context.Ui.gameObject.AddComponent<PrototypePlatformerStageController>();
            stageController.Bind(player.transform);
            stageController.ConfigureDeathRecovery(
                !context.Presentation.ui_screens.Contains("failure")
            );
            var cameraFollow = context.Camera.gameObject.AddComponent<PrototypeCameraFollow>();
            cameraFollow.Bind(player.transform);
            var groundCheck = new GameObject("GroundCheck").transform;
            groundCheck.SetParent(player.transform, false);
            groundCheck.localPosition = new Vector3(0f, -PlatformerPlayerHeight * 0.55f, 0f);

            var stageStart = levelPlan.zones[0].start_x;
            var stageEnd = levelPlan.zones[^1].end_x;
            var cameraYBounds = ResolvePlatformerCameraYBounds(levelPlan);
            cameraFollow.ConfigureBounds(
                Mathf.Min(stageStart, playerSpawn.x),
                Mathf.Max(stageEnd, levelPlan.goal.x),
                cameraYBounds.x,
                cameraYBounds.y
            );
            CreatePlatform(
                context,
                "Ground",
                new Vector2((stageStart + stageEnd) * 0.5f, -4f),
                new Vector2(stageEnd - stageStart + 4f, 1f)
            );
            var platformIndex = 0;
            var collectibleIndex = 0;
            var requiredCollectibleScore = 0;
            var hazardIndex = 0;
            var enemyIndex = 0;
            var checkpointIndex = 0;
            foreach (var zone in levelPlan.zones)
            {
                var zoneRoot = CreateRoot($"Zone_{zone.zone_id}", context.Environment);
                foreach (var platformPlan in zone.platforms)
                {
                    platformIndex++;
                    CreatePlatform(
                        context,
                        $"Platform_{platformIndex}",
                        new Vector2(platformPlan.x, platformPlan.y),
                        new Vector2(platformPlan.width, platformPlan.height),
                        zoneRoot
                    );
                }

                foreach (var collectiblePlan in zone.collectibles)
                {
                    collectibleIndex++;
                    var collectible = CreateSpriteObject(
                        $"Collectible_{collectibleIndex}",
                        context.Entities,
                        new Vector2(collectiblePlan.x, collectiblePlan.y),
                        Vector2.one * 0.45f,
                        new Color(1f, 0.82f, 0.2f),
                        "collectible",
                        PickupSortingOrder
                    );
                    var collider = collectible.AddComponent<CircleCollider2D>();
                    collider.isTrigger = true;
                    var collectibleDefinition = context.Content.Find(collectiblePlan.archetype);
                    var rewardAmount = Mathf.RoundToInt(collectibleDefinition.Stat("score", 1f));
                    collectible
                        .AddComponent<PrototypeCollectible>()
                        .Configure(collectiblePlan.archetype, rewardAmount);
                    requiredCollectibleScore += rewardAmount;
                }

                foreach (var hazardPlan in zone.hazards)
                {
                    hazardIndex++;
                    var hazard = CreateSpriteObject(
                        $"Hazard_{hazardIndex}",
                        context.Entities,
                        new Vector2(hazardPlan.x, hazardPlan.y),
                        new Vector2(0.9f, 0.35f),
                        new Color(1f, 0.2f, 0.25f),
                        "hazard",
                        PickupSortingOrder
                    );
                    var collider = hazard.AddComponent<BoxCollider2D>();
                    collider.isTrigger = true;
                    var hazardDefinition = context.Content.Find(hazardPlan.archetype);
                    hazard
                        .AddComponent<PrototypeHazard>()
                        .Configure(hazardPlan.archetype, hazardDefinition.Stat("damage", 1f));
                }

                foreach (var enemyPlan in zone.enemies)
                {
                    enemyIndex++;
                    var enemy = CreateSpriteObject(
                        $"PatrolEnemy_{enemyIndex}",
                        context.Entities,
                        new Vector2(enemyPlan.x, enemyPlan.y),
                        new Vector2(0.8f, 0.8f),
                        new Color(0.95f, 0.35f, 0.4f),
                        "platformer-enemy",
                        EnemySortingOrder
                    );
                    enemy.AddComponent<BoxCollider2D>();
                    var body = enemy.AddComponent<Rigidbody2D>();
                    body.bodyType = RigidbodyType2D.Kinematic;
                    var enemyDefinition = context.Content.Find(enemyPlan.archetype);
                    enemy
                        .AddComponent<HealthComponent>()
                        .SetMaximum(enemyDefinition.Stat("health", 1f));
                    enemy
                        .AddComponent<PrototypePatrolEnemy>()
                        .Configure(
                            enemyPlan.archetype,
                            enemyDefinition.Stat("patrol_range", 1.5f),
                            enemyDefinition.Stat("speed", 1.5f),
                            enemyDefinition.Stat(
                                "contact_damage",
                                context.Balance.Initial("enemy_damage", 1f)
                            )
                        );
                }

                if (zone.checkpoint != null)
                {
                    checkpointIndex++;
                    var checkpoint = CreateSpriteObject(
                        $"Checkpoint_{checkpointIndex}",
                        context.Entities,
                        new Vector2(zone.checkpoint.x, zone.checkpoint.y),
                        new Vector2(0.45f, 1.8f),
                        new Color(0.25f, 0.9f, 0.95f),
                        "checkpoint",
                        LandmarkSortingOrder
                    );
                    var collider = checkpoint.AddComponent<BoxCollider2D>();
                    collider.isTrigger = true;
                    checkpoint.AddComponent<PrototypeCheckpoint>().Configure(checkpointIndex);
                }
            }

            var movement = GetModule<PlatformerMovementModule>(context);
            if (movement != null)
            {
                var jumpHeight = context.Balance.Initial("jump_height", 2.4f);
                var gravity = Mathf.Abs(Physics2D.gravity.y) * playerBody.gravityScale;
                movement.Configure(
                    context.Balance.Initial("move_speed", 7f),
                    Mathf.Sqrt(2f * gravity * jumpHeight)
                );
                movement.Bind(playerBody, groundCheck);
            }
            GetModule<WallClimbModule>(context)?.Bind(playerBody);
            GetModule<AirDashModule>(context)?.Bind(playerBody, groundCheck);
            SetInt(GetModule<CollectibleSystemModule>(context), "requiredCount", collectibleIndex);
            SetInt(
                GetModule<CollectibleSystemModule>(context),
                "requiredScore",
                requiredCollectibleScore
            );

            var goalPosition = ResolvePlatformerGoal(levelPlan);
            var goal = CreateSpriteObject(
                "StageGoal",
                context.Entities,
                goalPosition,
                new Vector2(0.8f, 2f),
                new Color(0.2f, 1f, 0.45f),
                "goal",
                LandmarkSortingOrder
            );
            var goalCollider = goal.AddComponent<BoxCollider2D>();
            goalCollider.isTrigger = true;
            goal.AddComponent<PrototypeGoal>();

            var collectibleSystem = GetModule<CollectibleSystemModule>(context);
            var goalSystem = GetModule<GoalSystemModule>(context);
            if (collectibleSystem == null || goalSystem == null)
            {
                throw new InvalidOperationException(
                    "Platformer presentation requires collectible and goal modules."
                );
            }

            PresentationSceneAssembler.AssemblePlatformer(
                context.Ui,
                context.Entities,
                player,
                context.Camera,
                stageController,
                context.Presentation,
                collectibleSystem,
                goalSystem
            );
        }

        private static void AssembleTowerDefense(AssemblyContext context)
        {
            context.Camera.orthographicSize = 6f;
            var pathRoot = CreateRoot("EnemyPath", context.Environment);
            var waypointPositions = new[]
            {
                new Vector2(-8f, 2.5f),
                new Vector2(-3f, 2.5f),
                new Vector2(-3f, -2f),
                new Vector2(2.5f, -2f),
                new Vector2(2.5f, 2f),
                new Vector2(8f, 2f),
            };
            for (var index = 1; index < waypointPositions.Length - 1; index++)
            {
                waypointPositions[index] += new Vector2(
                    BlueprintNoise(context, index + 100, 0.8f),
                    BlueprintNoise(context, index + 120, 0.65f)
                );
            }
            var waypoints = new List<Transform>();
            for (var index = 0; index < waypointPositions.Length; index++)
            {
                var marker = CreateSpriteObject(
                    $"Waypoint_{index + 1}",
                    pathRoot,
                    waypointPositions[index],
                    Vector2.one * 0.35f,
                    new Color(0.5f, 0.55f, 0.65f),
                    "path-marker"
                );
                waypoints.Add(marker.transform);
            }

            var enemyPrefab = CreateTowerEnemyPrefab(context);
            var projectilePrefab = CreateProjectilePrefab(
                context,
                "TowerProjectile",
                new Color(1f, 0.75f, 0.15f)
            );
            var waveSpawner = GetModule<WaveSpawnerModule>(context);
            SetObject(waveSpawner, "enemyPrefab", enemyPrefab);
            SetObject(waveSpawner, "spawnPoint", waypoints[0]);
            SetObjectList(waveSpawner, "waypoints", waypoints);

            var towerModule = GetModule<TowerTargetingSystemModule>(context);
            SetObject(towerModule, "projectilePrefab", projectilePrefab);
            SetInt(towerModule, "enemyMask", 1 << 8);
            var towerVisual = CreateSpriteObject(
                "Tower",
                context.Entities,
                new Vector2(BlueprintNoise(context, 140, 1.2f), BlueprintNoise(context, 141, 0.8f)),
                new Vector2(1.2f, 1.6f),
                new Color(0.3f, 0.8f, 1f),
                "tower"
            );
            if (towerModule != null)
            {
                towerModule.transform.position = towerVisual.transform.position;
            }

            var economy = GetModule<EconomySystemModule>(context);
            SetInt(economy, "startingCurrency", 120);
            var buildSlots = new List<PrototypeTowerBuildSlot>();
            var buildSlotPositions = new[]
            {
                new Vector2(-5.5f, 0.5f),
                new Vector2(-0.5f, 0.3f),
                new Vector2(4.8f, -0.2f),
            };
            for (var index = 0; index < buildSlotPositions.Length; index++)
            {
                var slotObject = CreateSpriteObject(
                    $"TowerBuildSlot_{index + 1}",
                    context.Entities,
                    buildSlotPositions[index],
                    Vector2.one * 0.9f,
                    new Color(1f, 0.75f, 0.15f),
                    "tower-build-slot"
                );
                slotObject.AddComponent<BoxCollider2D>();
                buildSlots.Add(slotObject.AddComponent<PrototypeTowerBuildSlot>());
            }

            var buildControllerObject = new GameObject("TowerBuildController");
            buildControllerObject.transform.SetParent(context.Entities, false);
            buildControllerObject
                .AddComponent<PrototypeTowerBuildController>()
                .Configure(projectilePrefab, buildSlots);

            CreateSpriteObject(
                "Base",
                context.Entities,
                waypointPositions[^1],
                new Vector2(1.4f, 2f),
                new Color(0.2f, 1f, 0.5f),
                "base"
            );
        }

        private static void AssembleCardGame(AssemblyContext context)
        {
            context.Camera.orthographicSize = 6f;
            CreateSpriteObject(
                "OpponentArea",
                context.Environment,
                new Vector2(2f, 2.6f),
                new Vector2(9f, 2.2f),
                new Color(0.25f, 0.18f, 0.32f),
                "card-opponent-area"
            );
            CreateSpriteObject(
                "PlayerArea",
                context.Environment,
                new Vector2(2f, -2.3f),
                new Vector2(9f, 2.5f),
                new Color(0.12f, 0.28f, 0.36f),
                "card-player-area"
            );
            for (var index = 0; index < context.Plan.Count("starting_hand_slot", 5); index++)
            {
                CreateSpriteObject(
                    $"CardSlot_{index + 1}",
                    context.Entities,
                    new Vector2(-2f + index * 1.65f, -2.3f),
                    new Vector2(1.2f, 1.8f),
                    new Color(0.82f, 0.78f, 0.62f),
                    "card"
                );
            }

            var deck = GetModule<DeckSystemModule>(context);
            var serialized = new SerializedObject(deck);
            var cards = serialized.FindProperty("startingDeck");
            cards.arraySize = context.Plan.Count("card", 20);
            for (var index = 0; index < cards.arraySize; index++)
            {
                var card = cards.GetArrayElementAtIndex(index);
                card.FindPropertyRelative("cardId").stringValue = $"prototype-card-{index + 1}";
                card.FindPropertyRelative("displayName").stringValue =
                    $"Prototype Card {index + 1}";
                card.FindPropertyRelative("cost").intValue = index % 3 + 1;
                card.FindPropertyRelative("power").intValue = 4 + index * 2;
                card.FindPropertyRelative("description").stringValue =
                    "Generated placeholder card effect.";
            }

            serialized.ApplyModifiedPropertiesWithoutUndo();
        }

        private static void AssembleVisualNovel(AssemblyContext context)
        {
            context.Camera.orthographicSize = 5f;
            CreateSpriteObject(
                "SceneBackground",
                context.Environment,
                new Vector2(2f, 0f),
                new Vector2(12f, 9f),
                new Color(0.2f, 0.24f, 0.38f),
                "novel-background"
            );
            CreateSpriteObject(
                "CharacterLeft",
                context.Entities,
                new Vector2(-0.5f, -0.5f),
                new Vector2(2.2f, 5f),
                new Color(0.75f, 0.42f, 0.68f),
                "novel-character-left"
            );
            CreateSpriteObject(
                "CharacterRight",
                context.Entities,
                new Vector2(4.5f, -0.5f),
                new Vector2(2.2f, 5f),
                new Color(0.38f, 0.7f, 0.85f),
                "novel-character-right"
            );
            var dialogue = GetModule<DialogueRunnerModule>(context);
            var serialized = new SerializedObject(dialogue);
            var lines = serialized.FindProperty("lines");
            lines.arraySize = context.Plan.Count("dialogue_line", 40);
            SetDialogueLine(
                lines.GetArrayElementAtIndex(0),
                "intro-1",
                "Guide",
                context.Blueprint.summary
            );
            SetDialogueLine(
                lines.GetArrayElementAtIndex(1),
                "intro-2",
                "Hero",
                context.Blueprint.core_loop[0]
            );
            SetDialogueLine(
                lines.GetArrayElementAtIndex(2),
                "intro-3",
                "Guide",
                context.Blueprint.core_loop[1]
            );
            for (var index = 3; index < lines.arraySize; index++)
            {
                SetDialogueLine(
                    lines.GetArrayElementAtIndex(index),
                    $"generated-{index + 1}",
                    index % 2 == 0 ? "Hero" : "Guide",
                    $"{context.Blueprint.core_loop[index % context.Blueprint.core_loop.Count]}: "
                        + $"generated story beat {index + 1}."
                );
            }
            serialized.ApplyModifiedPropertiesWithoutUndo();
        }

        private static void AssembleRaisingSimulation(AssemblyContext context)
        {
            context.Camera.orthographicSize = 5.5f;
            CreateSpriteObject(
                "Room",
                context.Environment,
                new Vector2(2f, 0f),
                new Vector2(12f, 9f),
                new Color(0.3f, 0.25f, 0.2f),
                "raising-room"
            );
            CreateSpriteObject(
                "Trainee",
                context.Entities,
                new Vector2(3.5f, -0.5f),
                new Vector2(2.5f, 5f),
                new Color(0.85f, 0.55f, 0.42f),
                "raising-character"
            );
            for (var index = 0; index < context.Plan.Count("activity", 8); index++)
            {
                CreateSpriteObject(
                    $"ActivityCard_{index + 1}",
                    context.Entities,
                    new Vector2(-3.5f + (index % 4) * 1.8f, -3f + (index / 4) * 1.35f),
                    new Vector2(1.4f, 1.2f),
                    new Color(0.75f, 0.68f - index * 0.08f, 0.35f + index * 0.12f),
                    "activity-card"
                );
            }

            var stats = GetModule<StatSystemModule>(context);
            var serialized = new SerializedObject(stats);
            var initialStats = serialized.FindProperty("initialStats");
            var values = new[] { ("knowledge", 10), ("fitness", 10), ("fatigue", 0) };
            initialStats.arraySize = values.Length;
            for (var index = 0; index < values.Length; index++)
            {
                var item = initialStats.GetArrayElementAtIndex(index);
                item.FindPropertyRelative("statId").stringValue = values[index].Item1;
                item.FindPropertyRelative("value").intValue = values[index].Item2;
                item.FindPropertyRelative("minimum").intValue = 0;
                item.FindPropertyRelative("maximum").intValue = 100;
            }

            serialized.ApplyModifiedPropertiesWithoutUndo();
        }

        private static void AssembleSurvivorLike(AssemblyContext context)
        {
            context.Camera.orthographicSize = 6f;
            var player = CreateSpriteObject(
                "Player",
                context.Entities,
                Vector2.zero,
                new Vector2(1f, 1.2f),
                new Color(0.25f, 0.75f, 1f),
                "survivor-player"
            );
            player.tag = "Player";
            var body = player.AddComponent<Rigidbody2D>();
            body.gravityScale = 0f;
            body.freezeRotation = true;
            player.AddComponent<CircleCollider2D>();
            var playerHealth = player.AddComponent<HealthComponent>();
            playerHealth.SetMaximum(context.Balance.Initial("player_health", 100f));
            player.AddComponent<PrototypeWingUpgradeApplier>();
            GetModule<TopDownMovementModule>(context)?.Bind(body);
            var cameraFollow =
                context.Camera.GetComponent<PrototypeCameraFollow>()
                ?? context.Camera.gameObject.AddComponent<PrototypeCameraFollow>();
            var halfWidth = Mathf.Max(10f, context.Blueprint.scene_width * 0.5f);
            var halfHeight = Mathf.Max(7f, context.Blueprint.scene_height * 0.5f);
            cameraFollow.Bind(player.transform);
            cameraFollow.ConfigureBounds(-halfWidth, halfWidth, -halfHeight, halfHeight);

            var enemyPrefab = CreateSurvivorEnemyPrefab(context);
            var spawner = GetModule<EnemySpawnSystemModule>(context);
            SetObject(spawner, "enemyPrefab", enemyPrefab);
            SetObject(spawner, "target", player.transform);
            SetFloat(spawner, "spawnInterval", 1.25f);
            SetInt(spawner, "maximumAlive", 24);

            var autoTarget = GetModule<AutoTargetSystemModule>(context);
            if (autoTarget != null && !context.AgentHarnessMode)
            {
                CreateSpriteObject(
                    "LeftWing",
                    player.transform,
                    new Vector2(-0.75f, 0f),
                    new Vector2(0.8f, 0.35f),
                    new Color(0.85f, 0.9f, 1f),
                    "wing"
                );
                CreateSpriteObject(
                    "RightWing",
                    player.transform,
                    new Vector2(0.75f, 0f),
                    new Vector2(0.8f, 0.35f),
                    new Color(0.85f, 0.9f, 1f),
                    "wing"
                );
                var projectilePrefab = CreateProjectilePrefab(
                    context,
                    "DefaultProjectile",
                    new Color(0.95f, 0.95f, 1f)
                );
                SetObject(autoTarget, "origin", player.transform);
                SetObject(autoTarget, "projectilePrefab", projectilePrefab);
                SetInt(autoTarget, "enemyMask", 1 << 8);
            }
            ConfigureUpgradePool(
                GetModule<UpgradeSelectionSystemModule>(context),
                context.Blueprint,
                context.AgentHarnessMode
            );

            var arenaMarkerCount = context.AgentHarnessMode
                ? 0
                : context.Plan.Count("arena_marker", 20);
            for (var index = 0; index < arenaMarkerCount; index++)
            {
                var angle = index / (float)arenaMarkerCount * Mathf.PI * 2f;
                CreateSpriteObject(
                    $"ArenaMarker_{index + 1}",
                    context.Environment,
                    new Vector2(Mathf.Cos(angle), Mathf.Sin(angle))
                        * (
                            Mathf.Min(context.Blueprint.scene_width, context.Blueprint.scene_height)
                                * 0.42f
                            + BlueprintNoise(context, index + 180, 0.8f)
                        ),
                    Vector2.one * 0.2f,
                    new Color(0.3f, 0.35f, 0.45f),
                    "arena-marker"
                );
            }
        }

        private static bool IsAgentHarnessProject()
        {
            const string designPath = "Assets/GameTemplate/Generated/GameLogicDesign.json";
            return File.Exists(designPath)
                && File.ReadAllText(designPath)
                    .Contains("\"agent_harness_mode\"", StringComparison.Ordinal);
        }

        private static ChaseAgent2D CreateSurvivorEnemyPrefab(AssemblyContext context)
        {
            var source = CreateSpriteObject(
                "SurvivorEnemy",
                null,
                Vector2.zero,
                Vector2.one,
                new Color(1f, 0.3f, 0.35f),
                "survivor-enemy"
            );
            source.layer = 8;
            source.AddComponent<CircleCollider2D>();
            var body = source.AddComponent<Rigidbody2D>();
            body.gravityScale = 0f;
            body.freezeRotation = true;
            body.bodyType = RigidbodyType2D.Kinematic;
            var health = source.AddComponent<HealthComponent>();
            SetBool(health, "destroyOnDeath", true);
            source.AddComponent<PrototypeExperienceReward>();
            source.AddComponent<ChaseAgent2D>();
            var path = $"{GeneratedPrefabRoot}/SurvivorEnemy.prefab";
            var prefab = SavePrefab<ChaseAgent2D>(source, path, context);
            UnityEngine.Object.DestroyImmediate(source);
            return prefab;
        }

        private static PathFollower2D CreateTowerEnemyPrefab(AssemblyContext context)
        {
            var source = CreateSpriteObject(
                "TowerEnemy",
                null,
                Vector2.zero,
                Vector2.one,
                new Color(1f, 0.38f, 0.3f),
                "tower-enemy"
            );
            source.layer = 8;
            source.AddComponent<CircleCollider2D>();
            var health = source.AddComponent<HealthComponent>();
            SetBool(health, "destroyOnDeath", true);
            source.AddComponent<PrototypeTowerEndpoint>();
            source.AddComponent<PrototypeTowerReward>();
            source.AddComponent<PathFollower2D>();
            var path = $"{GeneratedPrefabRoot}/TowerEnemy.prefab";
            var prefab = SavePrefab<PathFollower2D>(source, path, context);
            UnityEngine.Object.DestroyImmediate(source);
            return prefab;
        }

        private static Projectile2D CreateProjectilePrefab(
            AssemblyContext context,
            string name,
            Color color
        )
        {
            var source = CreateSpriteObject(
                name,
                null,
                Vector2.zero,
                new Vector2(0.45f, 0.18f),
                color,
                "projectile"
            );
            var collider = source.AddComponent<CircleCollider2D>();
            collider.isTrigger = true;
            var body = source.AddComponent<Rigidbody2D>();
            body.gravityScale = 0f;
            body.freezeRotation = true;
            body.collisionDetectionMode = CollisionDetectionMode2D.Continuous;
            body.bodyType = RigidbodyType2D.Dynamic;
            source.AddComponent<Projectile2D>();
            var path = $"{GeneratedPrefabRoot}/{name}.prefab";
            var prefab = SavePrefab<Projectile2D>(source, path, context);
            UnityEngine.Object.DestroyImmediate(source);
            return prefab;
        }

        private static T SavePrefab<T>(GameObject source, string path, AssemblyContext context)
            where T : Component
        {
            var saved = PrefabUtility.SaveAsPrefabAsset(source, path);
            if (saved == null)
            {
                throw new InvalidOperationException($"Failed to save generated prefab: {path}");
            }

            AssetDatabase.SaveAssets();
            AssetDatabase.ImportAsset(path, ImportAssetOptions.ForceSynchronousImport);
            var reloaded = AssetDatabase.LoadAssetAtPath<GameObject>(path);
            var component = reloaded != null ? reloaded.GetComponent<T>() : null;
            if (component == null)
            {
                throw new InvalidOperationException(
                    $"Generated prefab did not preserve {typeof(T).Name}: {path}. "
                        + "Attachable MonoBehaviours must be declared in a matching .cs file."
                );
            }

            if (
                component is MonoBehaviour behaviour
                && MonoScript.FromMonoBehaviour(behaviour) == null
            )
            {
                throw new InvalidOperationException(
                    $"Generated prefab contains an unresolved script for {typeof(T).Name}: {path}"
                );
            }

            context.Report.generatedPrefabs.Add(path);
            return component;
        }

        private static void ConfigureUpgradePool(
            UpgradeSelectionSystemModule upgrades,
            GameBlueprint blueprint,
            bool agentHarnessMode
        )
        {
            if (upgrades == null)
            {
                return;
            }

            var entries =
                new List<(
                    string Id,
                    string Name,
                    string Description,
                    string ObservableStatId,
                    string ExpectedStatChange
                )>();
            foreach (var option in blueprint.progression_options)
            {
                if (agentHarnessMode && string.IsNullOrWhiteSpace(option.observable_stat_id))
                {
                    continue;
                }
                entries.Add(
                    (
                        option.option_id,
                        option.display_name,
                        option.description,
                        option.observable_stat_id,
                        string.IsNullOrWhiteSpace(option.expected_stat_change)
                            ? "change"
                            : option.expected_stat_change
                    )
                );
            }
            if (entries.Count == 0 && !agentHarnessMode)
            {
                entries.Add(
                    ("wing-power", "Stronger Wings", "Increase feather attack power.", "", "change")
                );
                entries.Add(
                    ("wing-speed", "Swift Wings", "Increase movement speed.", "", "change")
                );
                entries.Add(
                    ("attack-speed", "Rapid Feathers", "Increase attack speed.", "", "change")
                );
                entries.Add(
                    ("feather-count", "Many Feathers", "Fire one additional feather.", "", "change")
                );
            }
            var serialized = new SerializedObject(upgrades);
            var pool = serialized.FindProperty("upgradePool");
            pool.arraySize = entries.Count;
            for (var index = 0; index < entries.Count; index++)
            {
                var entry = pool.GetArrayElementAtIndex(index);
                entry.FindPropertyRelative("upgradeId").stringValue = entries[index].Item1;
                entry.FindPropertyRelative("displayName").stringValue = entries[index].Item2;
                entry.FindPropertyRelative("description").stringValue = entries[index].Item3;
                entry.FindPropertyRelative("observableStatId").stringValue = entries[index].Item4;
                entry.FindPropertyRelative("expectedStatChange").stringValue = entries[index].Item5;
            }

            serialized.ApplyModifiedPropertiesWithoutUndo();
        }

        private static Vector2 PlatformerRoutePosition(
            AssemblyContext context,
            int index,
            int platformCount
        )
        {
            var stageWidth = Mathf.Max(30f, context.Blueprint.scene_width);
            var spacing = (stageWidth - 9.5f) / Mathf.Max(1, platformCount - 1);
            var routeLevels = new[] { -2.15f, -1.05f, 0.05f, -1.05f, -2.15f };
            return new Vector2(
                -stageWidth * 0.5f + 5f + spacing * index,
                routeLevels[index % routeLevels.Length] + BlueprintNoise(context, index + 20, 0.04f)
            );
        }

        private static float PlatformerLandingWidth(
            AssemblyContext context,
            int platformCount,
            int index
        )
        {
            var stageWidth = Mathf.Max(30f, context.Blueprint.scene_width);
            var spacing = (stageWidth - 9.5f) / Mathf.Max(1, platformCount - 1);
            var variation = BlueprintNoise(context, index, 0.16f);
            return Mathf.Max(
                PlatformerMinimumLandingWidth,
                spacing - PlatformerMaximumHorizontalGap + variation
            );
        }

        private static Vector2 ResolvePlatformerSpawn(LevelPlan levelPlan)
        {
            var spawn = new Vector2(levelPlan.player_spawn.x, levelPlan.player_spawn.y);
            var safeY = spawn.y;
            foreach (var zone in levelPlan.zones)
            {
                foreach (var platform in zone.platforms)
                {
                    var halfWidth = platform.width * 0.5f;
                    if (spawn.x < platform.x - halfWidth || spawn.x > platform.x + halfWidth)
                    {
                        continue;
                    }

                    var platformTop = platform.y + platform.height * 0.5f;
                    safeY = Mathf.Max(safeY, platformTop + PlatformerPlayerHeight * 0.5f + 0.05f);
                }
            }

            return new Vector2(spawn.x, safeY);
        }

        private static Vector2 ResolvePlatformerGoal(LevelPlan levelPlan)
        {
            var finalZone = levelPlan.zones[^1];
            var platform = finalZone.platforms.Find(item => item.role == "goal");
            platform ??= finalZone.platforms[^1];
            var halfWidth = platform.width * 0.5f;
            var goalX = Mathf.Clamp(
                levelPlan.goal.x,
                platform.x - halfWidth + 0.5f,
                platform.x + halfWidth - 0.5f
            );
            foreach (var collectible in finalZone.collectibles)
            {
                if (Mathf.Abs(goalX - collectible.x) >= 1f)
                {
                    continue;
                }

                goalX = platform.x + halfWidth - 0.5f;
                if (Mathf.Abs(goalX - collectible.x) < 1f)
                {
                    goalX = platform.x - halfWidth + 0.5f;
                }
            }

            var platformTop = platform.y + platform.height * 0.5f;
            return new Vector2(goalX, Mathf.Max(levelPlan.goal.y, platformTop + 1f));
        }

        private static Vector2 ResolvePlatformerCameraYBounds(LevelPlan levelPlan)
        {
            var minimumY = levelPlan.player_spawn.y;
            var maximumY = levelPlan.player_spawn.y;
            foreach (var zone in levelPlan.zones)
            {
                foreach (var platform in zone.platforms)
                {
                    minimumY = Mathf.Min(minimumY, platform.y);
                    maximumY = Mathf.Max(
                        maximumY,
                        platform.y + platform.height * 0.5f + PlatformerPlayerHeight
                    );
                }

                foreach (var collectible in zone.collectibles)
                {
                    minimumY = Mathf.Min(minimumY, collectible.y);
                    maximumY = Mathf.Max(maximumY, collectible.y);
                }

                foreach (var hazard in zone.hazards)
                {
                    minimumY = Mathf.Min(minimumY, hazard.y);
                    maximumY = Mathf.Max(maximumY, hazard.y);
                }

                foreach (var enemy in zone.enemies)
                {
                    minimumY = Mathf.Min(minimumY, enemy.y);
                    maximumY = Mathf.Max(maximumY, enemy.y);
                }

                if (zone.checkpoint != null)
                {
                    minimumY = Mathf.Min(minimumY, zone.checkpoint.y);
                    maximumY = Mathf.Max(maximumY, zone.checkpoint.y);
                }
            }

            minimumY = Mathf.Min(minimumY, levelPlan.goal.y) - 1f;
            maximumY = Mathf.Max(maximumY, levelPlan.goal.y) + 1f;
            return new Vector2(minimumY, maximumY);
        }

        private static void ValidatePlatformerTraversal(
            Transform generatedRoot,
            LevelPlan levelPlan,
            ContentPlan contentPlan,
            BalancePlan balancePlan
        )
        {
            Physics2D.SyncTransforms();
            var player = FindChildByName(generatedRoot, "Player");
            var playerCollider = player == null ? null : player.GetComponent<BoxCollider2D>();
            RequireObject(playerCollider, "Player BoxCollider2D");

            foreach (var hazard in generatedRoot.GetComponentsInChildren<PrototypeHazard>(true))
            {
                var hazardCollider = hazard.GetComponent<Collider2D>();
                if (
                    hazardCollider != null
                    && hazardCollider.bounds.Intersects(playerCollider.bounds)
                )
                {
                    throw new InvalidOperationException(
                        $"Platformer spawn overlaps hazard: {hazard.name}"
                    );
                }
            }

            foreach (var collider in generatedRoot.GetComponentsInChildren<Collider2D>(true))
            {
                if (
                    collider == playerCollider
                    || collider.isTrigger
                    || !collider.bounds.Intersects(playerCollider.bounds)
                )
                {
                    continue;
                }

                throw new InvalidOperationException(
                    $"Platformer spawn overlaps solid collider: {collider.name}"
                );
            }

            var platforms = new List<BoxCollider2D>();
            foreach (var collider in generatedRoot.GetComponentsInChildren<BoxCollider2D>(true))
            {
                if (collider.name.StartsWith("Platform_", StringComparison.Ordinal))
                {
                    platforms.Add(collider);
                }
            }

            platforms.Sort((left, right) => left.bounds.center.x.CompareTo(right.bounds.center.x));
            if (platforms.Count < 2)
            {
                throw new InvalidOperationException(
                    "Platformer route needs at least two platforms."
                );
            }

            foreach (var zone in levelPlan.zones)
            {
                RequireObject(FindChildByName(generatedRoot, $"Zone_{zone.zone_id}"), zone.zone_id);
                if (zone.required_mechanics.Count == 0)
                {
                    throw new InvalidOperationException(
                        $"Platformer zone {zone.zone_id} does not require any gameplay mechanic."
                    );
                }
            }

            var expectedCollectibles = 0;
            var expectedHazards = 0;
            var expectedEnemies = 0;
            var expectedCheckpoints = 0;
            foreach (var zone in levelPlan.zones)
            {
                expectedCollectibles += zone.collectibles.Count;
                expectedHazards += zone.hazards.Count;
                expectedEnemies += zone.enemies.Count;
                expectedCheckpoints += zone.checkpoint == null ? 0 : 1;
            }

            RequireCount<PrototypeCollectible>(generatedRoot, expectedCollectibles, "collectibles");
            RequireCount<PrototypeHazard>(generatedRoot, expectedHazards, "hazards");
            RequireCount<PrototypePatrolEnemy>(generatedRoot, expectedEnemies, "enemies");
            RequireCount<PrototypeCheckpoint>(generatedRoot, expectedCheckpoints, "checkpoints");
            var stageGoal = FindChildByName(generatedRoot, "StageGoal");
            RequireObject(stageGoal, "StageGoal");
            var goalCollider = stageGoal.GetComponent<Collider2D>();
            RequireObject(goalCollider, "StageGoal Collider2D");
            var cameraFollow = UnityEngine.Object.FindFirstObjectByType<PrototypeCameraFollow>();
            RequireObject(cameraFollow, "PrototypeCameraFollow");
            if (cameraFollow.Target != player)
            {
                throw new InvalidOperationException(
                    "Platformer camera follow target is not the generated player."
                );
            }
            var requiredCameraMinimumX = Mathf.Min(levelPlan.zones[0].start_x, player.position.x);
            var requiredCameraMaximumX = Mathf.Max(levelPlan.zones[^1].end_x, stageGoal.position.x);
            if (
                cameraFollow.Minimum.x > requiredCameraMinimumX + 0.01f
                || cameraFollow.Maximum.x < requiredCameraMaximumX - 0.01f
            )
            {
                throw new InvalidOperationException(
                    $"Platformer camera bounds do not cover the route: "
                        + $"camera={cameraFollow.Minimum.x:F2}..{cameraFollow.Maximum.x:F2}, "
                        + $"route={requiredCameraMinimumX:F2}..{requiredCameraMaximumX:F2}."
                );
            }
            var expectedScore = 0;
            foreach (
                var collectible in generatedRoot.GetComponentsInChildren<PrototypeCollectible>(true)
            )
            {
                expectedScore += collectible.Amount;
                var collectibleCollider = collectible.GetComponent<Collider2D>();
                if (
                    collectibleCollider != null
                    && goalCollider.bounds.Intersects(collectibleCollider.bounds)
                )
                {
                    throw new InvalidOperationException(
                        $"StageGoal overlaps collectible: {collectible.name}"
                    );
                }
            }
            var collectibleSystem =
                UnityEngine.Object.FindFirstObjectByType<CollectibleSystemModule>();
            RequireObject(collectibleSystem, "CollectibleSystemModule");
            if (collectibleSystem.RequiredCount != expectedCollectibles)
            {
                throw new InvalidOperationException(
                    $"Collectible item target mismatch: expected {expectedCollectibles}, "
                        + $"found {collectibleSystem.RequiredCount}."
                );
            }
            if (collectibleSystem.RequiredScore != expectedScore)
            {
                throw new InvalidOperationException(
                    $"Collectible score target mismatch: expected {expectedScore}, "
                        + $"found {collectibleSystem.RequiredScore}."
                );
            }
            ValidatePlatformerTuning(generatedRoot, contentPlan, balancePlan);

            var minimumLandingWidth = Mathf.Max(
                levelPlan.minimum_landing_width,
                playerCollider.bounds.size.x * 2.5f
            );
            for (var index = 0; index < platforms.Count; index++)
            {
                var current = platforms[index].bounds;
                if (current.size.x < minimumLandingWidth)
                {
                    throw new InvalidOperationException(
                        $"Platform_{index + 1} is narrower than the player-safe landing width."
                    );
                }

                if (index == 0)
                {
                    continue;
                }

                var previous = platforms[index - 1].bounds;
                var horizontalGap = current.min.x - previous.max.x;
                var stepUp = current.max.y - previous.max.y;
                if (horizontalGap > levelPlan.max_horizontal_gap)
                {
                    throw new InvalidOperationException(
                        $"Platformer route gap {index} is too wide: {horizontalGap:F2}."
                    );
                }

                if (stepUp > levelPlan.max_step_up)
                {
                    throw new InvalidOperationException(
                        $"Platformer route step {index} is too high: {stepUp:F2}."
                    );
                }
            }

            Debug.Log(
                $"UNITY_PLATFORMER_TRAVERSAL_OK:{platforms.Count}:"
                    + $"{playerCollider.bounds.size.x:F2}x{playerCollider.bounds.size.y:F2}"
            );
        }

        internal static void EnsurePlatformerSpawnClearance(Transform generatedRoot)
        {
            var player = FindChildByName(generatedRoot, "Player");
            var playerCollider = player == null ? null : player.GetComponent<BoxCollider2D>();
            RequireObject(playerCollider, "Player BoxCollider2D");
            Physics2D.SyncTransforms();

            // Imported sprites can change the effective collider bounds after the plan's
            // nominal spawn was calculated. Resolve against the assembled scene geometry.
            for (var attempt = 0; attempt < 8; attempt++)
            {
                var upwardShift = 0f;
                foreach (var collider in generatedRoot.GetComponentsInChildren<Collider2D>(true))
                {
                    if (
                        collider == playerCollider
                        || collider.transform.IsChildOf(player.transform)
                        || (collider.isTrigger && collider.GetComponent<PrototypeHazard>() == null)
                        || !collider.bounds.Intersects(playerCollider.bounds)
                    )
                    {
                        continue;
                    }

                    upwardShift = Mathf.Max(
                        upwardShift,
                        collider.bounds.max.y - playerCollider.bounds.min.y + 0.1f
                    );
                }

                if (upwardShift <= 0f)
                {
                    var stage =
                        generatedRoot.GetComponentInChildren<PrototypePlatformerStageController>(
                            true
                        );
                    if (stage != null)
                    {
                        stage.Bind(player);
                    }
                    return;
                }

                player.position += Vector3.up * upwardShift;
                Physics2D.SyncTransforms();
            }

            throw new InvalidOperationException(
                "Platformer spawn could not be cleared after asset binding."
            );
        }

        private static void ValidatePlatformerTuning(
            Transform generatedRoot,
            ContentPlan contentPlan,
            BalancePlan balancePlan
        )
        {
            var player = FindChildByName(generatedRoot, "Player");
            var playerHealth = player.GetComponent<HealthComponent>();
            RequireApproximately(
                playerHealth.Maximum,
                balancePlan.Initial("player_health", 3f),
                "player health"
            );

            var movement = UnityEngine.Object.FindFirstObjectByType<PlatformerMovementModule>();
            RequireObject(movement, "PlatformerMovementModule");
            RequireApproximately(
                movement.MoveSpeed,
                balancePlan.Initial("move_speed", 7f),
                "move speed"
            );

            foreach (var enemy in generatedRoot.GetComponentsInChildren<PrototypePatrolEnemy>(true))
            {
                var enemyDefinition = contentPlan.Find(enemy.Archetype);
                RequireApproximately(
                    enemy.Speed,
                    enemyDefinition.Stat("speed", 1.5f),
                    "enemy speed"
                );
                RequireApproximately(
                    enemy.ContactDamage,
                    enemyDefinition.Stat("contact_damage", 1f),
                    "enemy contact damage"
                );
                RequireApproximately(
                    enemy.GetComponent<HealthComponent>().Maximum,
                    enemyDefinition.Stat("health", 1f),
                    "enemy health"
                );
            }

            foreach (var hazard in generatedRoot.GetComponentsInChildren<PrototypeHazard>(true))
            {
                var hazardDefinition = contentPlan.Find(hazard.Archetype);
                RequireApproximately(
                    hazard.Damage,
                    hazardDefinition.Stat("damage", 1f),
                    "hazard damage"
                );
            }

            foreach (
                var collectible in generatedRoot.GetComponentsInChildren<PrototypeCollectible>(true)
            )
            {
                var rewardDefinition = contentPlan.Find(collectible.Archetype);
                var rewardAmount = Mathf.RoundToInt(rewardDefinition.Stat("score", 1f));
                if (collectible.Amount != rewardAmount)
                {
                    throw new InvalidOperationException(
                        $"Collectible reward mismatch: expected {rewardAmount}, found {collectible.Amount}."
                    );
                }
            }
        }

        private static void RequireApproximately(float actual, float expected, string label)
        {
            if (!Mathf.Approximately(actual, expected))
            {
                throw new InvalidOperationException(
                    $"Platformer {label} mismatch: expected {expected:F2}, found {actual:F2}."
                );
            }
        }

        private static void RequireCount<T>(Transform root, int expected, string label)
            where T : Component
        {
            var actual = root.GetComponentsInChildren<T>(true).Length;
            if (actual != expected)
            {
                throw new InvalidOperationException(
                    $"Platformer {label} placement mismatch: expected {expected}, found {actual}."
                );
            }
        }

        private static float BlueprintNoise(AssemblyContext context, int sample, float amplitude)
        {
            unchecked
            {
                uint hash = 2166136261;
                foreach (var character in context.Blueprint.blueprint_id)
                {
                    hash = (hash ^ character) * 16777619;
                }
                hash = (hash ^ (uint)sample) * 16777619;
                var normalized = (hash & 0xFFFF) / 65535f;
                return (normalized * 2f - 1f) * amplitude;
            }
        }

        private static void SetDialogueLine(
            SerializedProperty property,
            string id,
            string speaker,
            string text
        )
        {
            property.FindPropertyRelative("lineId").stringValue = id;
            property.FindPropertyRelative("speaker").stringValue = speaker;
            property.FindPropertyRelative("text").stringValue = text;
        }

        private static void CreateBackground(AssemblyContext context, Color color)
        {
            CreateSpriteObject(
                "Background",
                context.Environment,
                Vector2.zero,
                new Vector2(
                    Mathf.Max(30f, context.Blueprint.scene_width),
                    Mathf.Max(20f, context.Blueprint.scene_height)
                ),
                color,
                "background",
                -100
            );
        }

        private static void CreatePlatform(
            AssemblyContext context,
            string name,
            Vector2 position,
            Vector2 size,
            Transform parent = null
        )
        {
            var platform = CreateSpriteObject(
                name,
                parent == null ? context.Environment : parent,
                position,
                size,
                new Color(0.28f, 0.34f, 0.42f),
                "platform",
                PlatformSortingOrder
            );
            platform.AddComponent<BoxCollider2D>();
        }

        private static GameObject CreateSpriteObject(
            string name,
            Transform parent,
            Vector2 position,
            Vector2 scale,
            Color color,
            string spriteId,
            int sortingOrder = 0
        )
        {
            var gameObject = new GameObject(name);
            if (parent != null)
            {
                gameObject.transform.SetParent(parent, false);
            }

            gameObject.transform.position = position;
            gameObject.transform.localScale = new Vector3(scale.x, scale.y, 1f);
            var renderer = gameObject.AddComponent<SpriteRenderer>();
            renderer.sprite = GetOrCreateSprite(spriteId, color);
            renderer.sortingOrder = sortingOrder;
            return gameObject;
        }

        private static Sprite GetOrCreateSprite(string spriteId, Color color)
        {
            var safeId = spriteId.Replace(' ', '-').ToLowerInvariant();
            var assetPath = $"{GeneratedVisualRoot}/{safeId}.png";
            if (!File.Exists(assetPath))
            {
                var texture = new Texture2D(16, 16, TextureFormat.RGBA32, false);
                var pixels = new Color[16 * 16];
                for (var index = 0; index < pixels.Length; index++)
                {
                    pixels[index] = color;
                }

                texture.SetPixels(pixels);
                texture.Apply();
                File.WriteAllBytes(assetPath, texture.EncodeToPNG());
                UnityEngine.Object.DestroyImmediate(texture);
                AssetDatabase.ImportAsset(assetPath, ImportAssetOptions.ForceSynchronousImport);
                var importer = (TextureImporter)AssetImporter.GetAtPath(assetPath);
                importer.textureType = TextureImporterType.Sprite;
                importer.spritePixelsPerUnit = 16f;
                importer.filterMode = FilterMode.Point;
                importer.mipmapEnabled = false;
                importer.alphaIsTransparency = true;
                importer.SaveAndReimport();
            }

            return AssetDatabase.LoadAssetAtPath<Sprite>(assetPath);
        }

        private static Transform CreateRoot(string name, Transform parent)
        {
            var root = new GameObject(name).transform;
            root.SetParent(parent, false);
            return root;
        }

        private static T GetModule<T>(AssemblyContext context)
            where T : Component
        {
            return context.Modules.GetComponent<T>();
        }

        private static void SetObject(
            UnityEngine.Object target,
            string propertyName,
            UnityEngine.Object value
        )
        {
            if (target == null)
            {
                return;
            }

            var serialized = new SerializedObject(target);
            serialized.FindProperty(propertyName).objectReferenceValue = value;
            serialized.ApplyModifiedPropertiesWithoutUndo();
        }

        private static void SetObjectList<T>(
            UnityEngine.Object target,
            string propertyName,
            IReadOnlyList<T> values
        )
            where T : UnityEngine.Object
        {
            if (target == null)
            {
                return;
            }

            var serialized = new SerializedObject(target);
            var property = serialized.FindProperty(propertyName);
            property.arraySize = values.Count;
            for (var index = 0; index < values.Count; index++)
            {
                property.GetArrayElementAtIndex(index).objectReferenceValue = values[index];
            }

            serialized.ApplyModifiedPropertiesWithoutUndo();
        }

        private static void SetInt(UnityEngine.Object target, string propertyName, int value)
        {
            SetValue(target, propertyName, property => property.intValue = value);
        }

        private static void SetFloat(UnityEngine.Object target, string propertyName, float value)
        {
            SetValue(target, propertyName, property => property.floatValue = value);
        }

        private static void SetBool(UnityEngine.Object target, string propertyName, bool value)
        {
            SetValue(target, propertyName, property => property.boolValue = value);
        }

        private static void SetValue(
            UnityEngine.Object target,
            string propertyName,
            Action<SerializedProperty> setter
        )
        {
            if (target == null)
            {
                return;
            }

            var serialized = new SerializedObject(target);
            setter(serialized.FindProperty(propertyName));
            serialized.ApplyModifiedPropertiesWithoutUndo();
        }

        private static void DeleteGeneratedAssets()
        {
            foreach (
                var path in AssetDatabase.FindAssets(string.Empty, new[] { GeneratedPrefabRoot })
            )
            {
                AssetDatabase.DeleteAsset(AssetDatabase.GUIDToAssetPath(path));
            }

            foreach (
                var path in AssetDatabase.FindAssets(string.Empty, new[] { GeneratedVisualRoot })
            )
            {
                AssetDatabase.DeleteAsset(AssetDatabase.GUIDToAssetPath(path));
            }

            AssetDatabase.DeleteAsset(ReportPath);
        }

        private static void EnsureAssetFolder(string assetPath)
        {
            Directory.CreateDirectory(Path.Combine(Directory.GetCurrentDirectory(), assetPath));
            AssetDatabase.Refresh();
        }

        private static Transform FindChildByName(Transform root, string name)
        {
            foreach (var child in root.GetComponentsInChildren<Transform>(true))
            {
                if (child.name == name)
                {
                    return child;
                }
            }

            return null;
        }

        private static void RequireObject(UnityEngine.Object value, string description)
        {
            if (value == null)
            {
                throw new InvalidOperationException(
                    $"Required generated scene object is missing: {description}"
                );
            }
        }
    }
}
