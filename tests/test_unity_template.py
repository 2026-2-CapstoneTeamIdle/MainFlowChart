from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from mainflow.contracts import CONTRACT_VERSION

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_ROOT = REPOSITORY_ROOT / "unity_template"


class UnityTemplateTest(unittest.TestCase):
    def test_sound_mixer_groups_match_runtime_mixer_constants(self) -> None:
        from game_pipeline.asset_specs import build_sound_generation_spec

        planned = {
            build_sound_generation_spec("x", "x", kind_override=kind)["mixer_group"]
            for kind in ("bgm", "sfx", "ui", "voice", "ambience")
        }
        source = (TEMPLATE_ROOT / "Assets/GameTemplate/Runtime/Core/GameAudioMixer.cs").read_text(
            encoding="utf-8"
        )
        runtime = set(re.findall(r'public const string \w+ = "([^"]+)";', source))
        self.assertEqual(planned, runtime)
        binder = (TEMPLATE_ROOT / "Assets/GameTemplate/Editor/GeneratedAssetBinder.cs").read_text(
            encoding="utf-8"
        )
        self.assertIn("entry.mixer_group", binder)

    def test_game_audio_cues_include_tower_defense_events(self) -> None:
        source = (TEMPLATE_ROOT / "Assets/GameTemplate/Runtime/Core/GameAudioCues.cs").read_text(
            encoding="utf-8"
        )

        for cue in (
            "tower_built",
            "tower_upgraded",
            "enemy_defeated",
            "base_damaged",
            "wave_started",
            "boss_arrived",
            "boss_spawn",
        ):
            with self.subTest(cue=cue):
                self.assertIn(f'"{cue}"', source)

    def test_feature_checklist_resets_persistent_bootstrap_between_tests(self) -> None:
        checklist_tests = (
            TEMPLATE_ROOT / "Assets/Tests/PlayMode/FeatureChecklistTests.cs"
        ).read_text(encoding="utf-8")

        self.assertIn("yield return DestroyPersistentBootstrap();", checklist_tests)
        self.assertIn("bootstrap.gameObject.SetActive(false);", checklist_tests)
        self.assertIn("Object.Destroy(bootstrap.gameObject);", checklist_tests)
        self.assertIn("GameBootstrap.Instance", checklist_tests)

    def test_bootstrap_restores_generated_modules_that_unity_did_not_deserialize(self):
        source = (TEMPLATE_ROOT / "Assets/GameTemplate/Runtime/Core/GameBootstrap.cs").read_text(
            encoding="utf-8"
        )

        self.assertIn("RestoreGeneratedModules(root);", source)
        self.assertIn('validationProbe.Pass("template.module_restored", moduleId);', source)

    def test_agent_harness_runtime_requires_player_facing_ugui(self) -> None:
        source = (TEMPLATE_ROOT / "Assets/GameTemplate/Editor/RuntimeSmokeValidator.cs").read_text(
            encoding="utf-8"
        )

        self.assertIn("ValidateAgentHarnessUi", source)
        self.assertIn("CanvasScaler.ScaleMode.ScaleWithScreenSize", source)
        self.assertIn("PrototypeSceneController IMGUI debug panel", source)
        self.assertIn('GetMethod(\n                        "OnGUI",', source)
        self.assertIn("BindingFlags.DeclaredOnly", source)
        self.assertIn("legacyDebugUi.enabled && hasLegacyOnGui", source)
        self.assertIn("UNITY_UI_QUALITY_OK", source)
        self.assertIn("layoutIssues.Add(", source)
        self.assertNotIn("must have an opaque backing", source)
        self.assertNotIn("alpha={image.color.a:0.###}, required=1", source)
        self.assertIn("HUD content '{graphic.name}' escapes decorated panel", source)

    def test_compact_platformer_does_not_require_unrequested_collectibles(self) -> None:
        assembler = (
            TEMPLATE_ROOT / "Assets/GameTemplate/Editor/PrefabSceneAssembler.cs"
        ).read_text(encoding="utf-8")
        smoke = (TEMPLATE_ROOT / "Assets/GameTemplate/Editor/RuntimeSmokeValidator.cs").read_text(
            encoding="utf-8"
        )

        level_plan = (TEMPLATE_ROOT / "Assets/GameTemplate/Editor/LevelPlan.cs").read_text(
            encoding="utf-8"
        )
        self.assertIn('plan.zones.Count == 1 && plan.zones[0].purpose == "mastery"', level_plan)
        self.assertIn("levelPlan.zones.Any(zone => zone.collectibles.Count > 0)", assembler)
        self.assertIn("compactPlatformer =", smoke)
        self.assertIn("runtime.fall_respawn:", smoke)
        self.assertIn('MarkScenarioPassed("checkpoint_recovery")', smoke)

    def test_template_metadata_matches_pipeline_contract(self) -> None:
        metadata = json.loads((TEMPLATE_ROOT / "template.json").read_text(encoding="utf-8"))

        self.assertEqual(metadata["pipeline_contract_version"], CONTRACT_VERSION)
        self.assertEqual(metadata["unity_version"], "6000.0.71f1")
        self.assertEqual(metadata["entry_scene"], "Assets/Scenes/Bootstrap.unity")
        self.assertEqual(
            metadata["bootstrap_modules"],
            ["game_bootstrap", "validation_probe"],
        )

    def test_required_project_and_runtime_files_exist(self) -> None:
        required_paths = [
            "Packages/manifest.json",
            "ProjectSettings/ProjectVersion.txt",
            "Assets/GameTemplate/Runtime/TeamIdle.GameTemplate.Runtime.asmdef",
            "Assets/GameTemplate/Runtime/Core/GameBootstrap.cs",
            "Assets/GameTemplate/Runtime/Core/GameTemplateConfig.cs",
            "Assets/GameTemplate/Runtime/Core/IGeneratedFeatureModule.cs",
            "Assets/GameTemplate/Runtime/Core/IGameModule.cs",
            "Assets/GameTemplate/Runtime/Core/ValidationProbe.cs",
            "Assets/GameTemplate/Editor/TemplateProjectBuilder.cs",
            "Assets/GameTemplate/Editor/ModuleComponentCatalog.cs",
            "Assets/GameTemplate/Editor/PrefabSceneAssembler.cs",
            "Assets/GameTemplate/Editor/GameBlueprint.cs",
            "Assets/GameTemplate/Editor/LevelPlan.cs",
            "Assets/GameTemplate/Editor/GameplayPlans.cs",
            "Assets/GameTemplate/Editor/PresentationSceneAssembler.cs",
            "Assets/GameTemplate/Editor/GeneratedAssetBinder.cs",
            "Assets/GameTemplate/Editor/GameImplementationPlan.cs",
            "Assets/GameTemplate/Runtime/Prototype/PrototypeSceneController.cs",
            "Assets/GameTemplate/Runtime/Prototype/PlatformerPrototypeActors.cs",
            "Assets/GameTemplate/Runtime/Prototype/PrototypePlatformerStageController.cs",
            "Assets/GameTemplate/Runtime/Prototype/PrototypePresentationController.cs",
            "Assets/GameTemplate/Runtime/Prototype/PrototypeCheckpoint.cs",
            "Assets/GameTemplate/Runtime/Prototype/PrototypeCollectible.cs",
            "Assets/GameTemplate/Runtime/Prototype/PrototypeGoal.cs",
            "Assets/GameTemplate/Runtime/Prototype/PrototypeHazard.cs",
            "Assets/GameTemplate/Runtime/Prototype/PrototypeExperienceReward.cs",
            "Assets/GameTemplate/Runtime/Prototype/PrototypeTowerEndpoint.cs",
            "Assets/GameTemplate/Runtime/Common/Projectile2D.cs",
            "Assets/GameTemplate/Runtime/Common/ProjectileSystemModule.cs",
            "Assets/GameTemplate/Runtime/SurvivorLike/ChaseAgent2D.cs",
            "Assets/GameTemplate/Runtime/Platformer/CollectibleSystemModule.cs",
            "Assets/GameTemplate/Runtime/Platformer/GoalSystemModule.cs",
            "Assets/GameTemplate/Runtime/Platformer/WallClimbModule.cs",
            "Assets/GameTemplate/Runtime/Platformer/AirDashModule.cs",
            "Assets/GameTemplate/Generated/GameTemplateConfig.asset",
            "Assets/Scenes/Bootstrap.unity",
        ]

        for relative_path in required_paths:
            with self.subTest(relative_path=relative_path):
                self.assertTrue((TEMPLATE_ROOT / relative_path).is_file())

    def test_builder_runs_prefab_scene_assembler_and_batch_validation(self) -> None:
        builder = (
            TEMPLATE_ROOT / "Assets/GameTemplate/Editor/TemplateProjectBuilder.cs"
        ).read_text(encoding="utf-8")
        assembler = (
            TEMPLATE_ROOT / "Assets/GameTemplate/Editor/PrefabSceneAssembler.cs"
        ).read_text(encoding="utf-8")
        asset_binder = (
            TEMPLATE_ROOT / "Assets/GameTemplate/Editor/GeneratedAssetBinder.cs"
        ).read_text(encoding="utf-8")
        runtime_smoke = (
            TEMPLATE_ROOT / "Assets/GameTemplate/Editor/RuntimeSmokeValidator.cs"
        ).read_text(encoding="utf-8")
        platformer_movement = (
            TEMPLATE_ROOT / "Assets/GameTemplate/Runtime/Platformer/PlatformerModules.cs"
        ).read_text(encoding="utf-8")
        level_plan = (TEMPLATE_ROOT / "Assets/GameTemplate/Editor/LevelPlan.cs").read_text(
            encoding="utf-8"
        )
        camera_follow = (
            TEMPLATE_ROOT / "Assets/GameTemplate/Runtime/Prototype/PlatformerPrototypeActors.cs"
        ).read_text(encoding="utf-8")

        self.assertIn("PrefabSceneAssembler.Assemble", builder)
        self.assertIn("GeneratedAssetBinder.ImportAndConfigureAssets", builder)
        self.assertIn("GeneratedAssetBinder.BindSceneAssets", builder)
        self.assertIn("ISpriteEditorDataProvider", asset_binder)
        self.assertIn("ISpriteNameFileIdDataProvider", asset_binder)
        self.assertIn("CreateAndDeleteSprite", asset_binder)
        self.assertNotIn(".meta", asset_binder)
        self.assertNotIn("AudioMixerController", asset_binder)
        self.assertIn('failureDetail = "runtime.exception: " + message', runtime_smoke)
        self.assertNotIn("runtime.exception: inspect Unity log", runtime_smoke)
        self.assertIn("IsIgnorableEditorInfrastructureLog(message, stack)", runtime_smoke)
        self.assertIn("UnityEditor.Search.SearchDatabase", runtime_smoke)
        self.assertIn("UnityEditor.Search.SearchInit.IndexationOnStartup", runtime_smoke)
        self.assertIn("ValidateCurrentSceneForBatch", builder)
        self.assertIn("ModuleComponentCatalog.ValidateForBatch", builder)
        self.assertIn("AttachGeneratedFeatureBinder", assembler)
        self.assertIn("IGeneratedFeatureModule", assembler)
        self.assertIn("GameImplementationPlan.Load()", assembler)
        self.assertIn("GameBlueprint.Load()", assembler)
        self.assertIn("LevelPlan.Load()", assembler)
        self.assertIn("ContentPlan.Load()", assembler)
        self.assertIn("BalancePlan.Load()", assembler)
        self.assertIn("PresentationPlan.Load()", assembler)
        self.assertIn("context.Level", assembler)
        self.assertIn("Zone_", assembler)
        self.assertIn("UNITY_LEVEL_PLAN_OK", assembler)
        self.assertIn("UNITY_GAMEPLAY_TUNING_OK", assembler)
        self.assertIn("UNITY_PRESENTATION_PLAN_OK", assembler)
        self.assertIn("UNITY_VALIDATION_PLAN_STATIC_OK", assembler)
        self.assertIn("ValidationPlan.Load()", assembler)
        self.assertIn("UNITY_VALIDATION_PLAN_OK", runtime_smoke)
        self.assertIn("UNITY_VALIDATION_SCENARIO_OK", runtime_smoke)
        self.assertIn("TickTowerDefenseScenario", runtime_smoke)
        self.assertIn("runtime.tower_spawn", runtime_smoke)
        self.assertIn("TickSurvivorLikeScenario", runtime_smoke)
        self.assertIn("runtime.survivor_chase", runtime_smoke)
        self.assertIn("routeTimeoutSeconds", runtime_smoke)
        self.assertIn("routeDistance / 3f + 10f", runtime_smoke)
        self.assertIn("runtime.route_no_progress", runtime_smoke)
        self.assertIn("hazardContactStarted", runtime_smoke)
        self.assertIn("hazardDamageObserved", runtime_smoke)
        self.assertIn("playerHealth.Changed += OnHazardHealthChanged", runtime_smoke)
        self.assertIn("Time.timeSinceLevelLoad - hazardTestStartedAt >= 6f", runtime_smoke)
        self.assertIn("playerHealth.Damage(playerHealth.Current)", runtime_smoke)
        self.assertIn("enemy.transform.position.x - enemy.Range", runtime_smoke)
        self.assertIn("platform.x - platform.width * 0.5f", runtime_smoke)
        self.assertIn("blockedJumpAvailable", platformer_movement)
        self.assertIn("HasForwardObstacle", platformer_movement)
        self.assertIn("groundedUntil", platformer_movement)
        self.assertIn("collectibles[collectibleIndex] == null", runtime_smoke)
        self.assertIn("PresentationSceneAssembler.AssemblePlatformer", assembler)
        self.assertIn("ApplyBlueprintEntities", assembler)
        self.assertIn("PlatformerRoutePosition", assembler)
        self.assertIn("PlatformerLandingWidth", assembler)
        self.assertIn("ResolvePlatformerSpawn", assembler)
        self.assertIn("EnsurePlatformerSpawnClearance", assembler)
        self.assertIn("PrefabSceneAssembler.EnsurePlatformerSpawnClearance", builder)
        self.assertIn("ResolvePlatformerGoal", assembler)
        self.assertIn("requiredCollectibleScore += rewardAmount", assembler)
        self.assertIn("StageGoal overlaps collectible", assembler)
        self.assertIn("Collectible item target mismatch", assembler)
        self.assertIn("Collectible score target mismatch", assembler)
        self.assertIn("cameraFollow.ConfigureBounds", assembler)
        self.assertIn("Platformer camera bounds do not cover the route", assembler)
        self.assertIn("public void ConfigureBounds", camera_follow)
        self.assertIn("public Transform Target => target", camera_follow)
        self.assertIn("ValidatePlatformerTraversal", assembler)
        self.assertIn("UNITY_PLATFORMER_TRAVERSAL_OK", assembler)
        self.assertIn("PlatformerMinimumLandingWidth", assembler)
        self.assertIn("levelPlan.player_spawn", assembler)
        self.assertIn("string.IsNullOrWhiteSpace(zone.checkpoint.placement_id)", level_plan)
        self.assertIn("foreach (var zone in levelPlan.zones)", assembler)
        self.assertIn("platformPlan.width", assembler)
        self.assertIn("BlueprintNoise", assembler)
        self.assertIn("ConfigureUpgradePool(", assembler)
        self.assertIn("cameraFollow.Bind(player.transform)", assembler)
        self.assertIn("Generated prefab did not preserve", assembler)
        self.assertIn("context.Blueprint", assembler)
        self.assertIn("UNITY_IMPLEMENTATION_PLAN_OK", assembler)
        self.assertIn("UNITY_GAME_BLUEPRINT_OK", assembler)
        for genre in (
            "Platformer",
            "TowerDefense",
            "CardGame",
            "VisualNovel",
            "RaisingSimulation",
            "SurvivorLike",
        ):
            with self.subTest(genre=genre):
                self.assertIn(f'case "{genre}"', assembler)

    def test_platformer_buffers_jump_input_before_fixed_update(self) -> None:
        movement = (
            TEMPLATE_ROOT / "Assets/GameTemplate/Runtime/Platformer/PlatformerModules.cs"
        ).read_text(encoding="utf-8")

        self.assertIn("private void Update()", movement)
        self.assertIn("jumpQueuedUntil = Time.time + jumpBufferSeconds", movement)
        self.assertIn("var bufferedJump = Time.time <= jumpQueuedUntil", movement)
        self.assertIn("var canUseGroundJump = Time.time <= groundedUntil", movement)
        self.assertIn("canUseGroundJump || canUseBlockedJump", movement)
        self.assertIn("Physics2D.OverlapCircleAll", movement)
        self.assertIn("overlap.attachedRigidbody == target", movement)
        fixed_update = movement.split("private void FixedUpdate()", maxsplit=1)[1]
        self.assertNotIn("input.ConfirmPressed", fixed_update)

    def test_feature_binding_aliases_match_design_catalog(self) -> None:
        catalog = (
            TEMPLATE_ROOT / "Assets/GameTemplate/Editor/ModuleComponentCatalog.cs"
        ).read_text(encoding="utf-8")
        alias_block = re.search(
            r"FeatureBindingModuleIds\s*=\s*new Dictionary<\s*string\s*,\s*string\s*>"
            r"\s*\(StringComparer\.Ordinal\)\s*\{(?P<body>.*?)\n\s*\};",
            catalog,
            re.DOTALL,
        )
        self.assertIsNotNone(alias_block)
        aliases = dict(
            re.findall(
                r'\["([a-z0-9_]+)"\]\s*=\s*"([a-z0-9_]+)"',
                alias_block.group("body"),
            )
        )

        from game_pipeline.design_catalog import MECHANIC_TO_MODULE

        expected_aliases = {
            feature_id: module_id
            for feature_id, module_id in MECHANIC_TO_MODULE.items()
            if feature_id != module_id
        }
        self.assertEqual(aliases, expected_aliases)

        validators = (
            "Assets/GameTemplate/Editor/PrefabSceneAssembler.cs",
            "Assets/GameTemplate/Editor/RuntimeSmokeValidator.cs",
        )

        for relative_path in validators:
            source = (TEMPLATE_ROOT / relative_path).read_text(encoding="utf-8")
            with self.subTest(relative_path=relative_path):
                self.assertIn(
                    "ModuleComponentCatalog.ResolveFeatureBindingModuleId(binding)",
                    source,
                )
                self.assertNotIn("aliases.TryGetValue(binding", source)

    def test_runtime_feature_ui_survives_scene_reload_with_bootstrap(self) -> None:
        runtime_ui = (
            TEMPLATE_ROOT / "Assets/GameTemplate/Runtime/Common/RuntimeFeatureUi.cs"
        ).read_text(encoding="utf-8")

        self.assertIn("DontDestroyOnLoad(canvasObject)", runtime_ui)
        self.assertIn("EnsureEventSystem();", runtime_ui)
        self.assertIn("DontDestroyOnLoad(eventSystem)", runtime_ui)

    def test_persistent_platformer_behaviours_use_matching_script_filenames(self) -> None:
        platformer_root = TEMPLATE_ROOT / "Assets/GameTemplate/Runtime/Platformer"
        for class_name in (
            "CollectibleSystemModule",
            "GoalSystemModule",
            "WallClimbModule",
            "AirDashModule",
        ):
            with self.subTest(class_name=class_name):
                source_path = platformer_root / f"{class_name}.cs"
                self.assertTrue(source_path.is_file())
                self.assertIn(
                    f"public sealed class {class_name}",
                    source_path.read_text(encoding="utf-8"),
                )

    def test_prefab_behaviours_use_dedicated_script_files(self) -> None:
        expected = {
            "Common/AssetRegistryModule.cs": "AssetRegistryModule",
            "Common/AudioManagerModule.cs": "AudioManagerModule",
            "Common/EconomySystemModule.cs": "EconomySystemModule",
            "Common/EventRuleEngineModule.cs": "EventRuleEngineModule",
            "Common/GameStateStoreModule.cs": "GameStateStoreModule",
            "Common/HealthComponent.cs": "HealthComponent",
            "Common/HealthDamageSystemModule.cs": "HealthDamageSystemModule",
            "Common/InputAdapterModule.cs": "InputAdapterModule",
            "Common/ItemCollectionSystemModule.cs": "ItemCollectionSystemModule",
            "Common/OptionsMenuModule.cs": "OptionsMenuModule",
            "Common/PlayerStatDisplayModule.cs": "PlayerStatDisplayModule",
            "Common/Projectile2D.cs": "Projectile2D",
            "Common/ProjectileSystemModule.cs": "ProjectileSystemModule",
            "Common/SaveSystemModule.cs": "SaveSystemModule",
            "Common/SceneFlowManagerModule.cs": "SceneFlowManagerModule",
            "Common/ScoreSystemModule.cs": "ScoreSystemModule",
            "Common/GameTimerModule.cs": "GameTimerModule",
            "Common/UiRouterModule.cs": "UiRouterModule",
            "SurvivorLike/ChaseAgent2D.cs": "ChaseAgent2D",
            "SurvivorLike/AutoTargetSystemModule.cs": "AutoTargetSystemModule",
            "SurvivorLike/EnemySpawnSystemModule.cs": "EnemySpawnSystemModule",
            "SurvivorLike/ExperienceSystemModule.cs": "ExperienceSystemModule",
            "SurvivorLike/RaritySystemModule.cs": "RaritySystemModule",
            "SurvivorLike/TopDownMovementModule.cs": "TopDownMovementModule",
            "SurvivorLike/UpgradeSelectionSystemModule.cs": "UpgradeSelectionSystemModule",
            "TowerDefense/BaseDefenseSystemModule.cs": "BaseDefenseSystemModule",
            "TowerDefense/PathFollower2D.cs": "PathFollower2D",
            "TowerDefense/TowerTargetingSystemModule.cs": "TowerTargetingSystemModule",
            "TowerDefense/TowerUpgradeSystemModule.cs": "TowerUpgradeSystemModule",
            "TowerDefense/WaveSpawnerModule.cs": "WaveSpawnerModule",
            "Prototype/PrototypeExperienceReward.cs": "PrototypeExperienceReward",
            "Prototype/PrototypeTowerEndpoint.cs": "PrototypeTowerEndpoint",
            "Prototype/PrototypeWingUpgradeApplier.cs": "PrototypeWingUpgradeApplier",
        }
        runtime_root = TEMPLATE_ROOT / "Assets/GameTemplate/Runtime"
        for relative_path, class_name in expected.items():
            with self.subTest(class_name=class_name):
                source_path = runtime_root / relative_path
                self.assertTrue(source_path.is_file())
                self.assertIn(
                    f"public sealed class {class_name}",
                    source_path.read_text(encoding="utf-8"),
                )

    def test_health_binding_and_survivor_smoke_guard_initial_state(self) -> None:
        health_system = (
            TEMPLATE_ROOT / "Assets/GameTemplate/Runtime/Common/HealthDamageSystemModule.cs"
        ).read_text(encoding="utf-8")
        assembler = (
            TEMPLATE_ROOT / "Assets/GameTemplate/Editor/PrefabSceneAssembler.cs"
        ).read_text(encoding="utf-8")
        smoke = (TEMPLATE_ROOT / "Assets/GameTemplate/Editor/RuntimeSmokeValidator.cs").read_text(
            encoding="utf-8"
        )

        self.assertIn("PlayerHealth.Current <= 0f", health_system)
        self.assertIn('Balance.Initial("player_health", 100f)', assembler)
        self.assertIn("runtime.initial_state_viable", smoke)
        self.assertIn("runtime.validation_probe_failed", smoke)
        self.assertIn("FindObjectsByType<ValidationProbe>", smoke)

    def test_runtime_smoke_phase_delays_ignore_game_time_scale(self) -> None:
        smoke = (TEMPLATE_ROOT / "Assets/GameTemplate/Editor/RuntimeSmokeValidator.cs").read_text(
            encoding="utf-8"
        )

        self.assertIn(
            "private static float PhaseElapsed => Time.realtimeSinceStartup - phaseStartedAt;",
            smoke,
        )
        self.assertNotIn("Time.timeSinceLevelLoad - phaseStartedAt", smoke)

    def test_runtime_smoke_records_genre_causal_chains(self) -> None:
        smoke = (TEMPLATE_ROOT / "Assets/GameTemplate/Editor/RuntimeSmokeValidator.cs").read_text(
            encoding="utf-8"
        )

        for transition_id in (
            "platformer.collectible_to_progress",
            "platformer.hazard_to_health",
            "platformer.requirements_to_clear",
            "tower.build_to_currency",
            "tower.spawn_to_path",
            "tower.attack_to_damage",
            "tower.death_to_reward",
            "survivor.spawn_to_chase",
            "survivor.attack_to_damage",
            "survivor.death_to_progression",
            "survivor.xp_to_choices",
            "survivor.choice_to_stat",
        ):
            self.assertIn(f'MarkCausalTransition("{transition_id}")', smoke)
        self.assertIn('"platformer.death_to_checkpoint"', smoke)
        self.assertIn('"platformer.fall_to_checkpoint"', smoke)
        self.assertIn('Debug.Log("UNITY_CAUSAL_TRANSITION_OK:" + transitionId)', smoke)

    def test_survivor_upgrade_smoke_uses_declared_live_stat_contract(self) -> None:
        smoke = (TEMPLATE_ROOT / "Assets/GameTemplate/Editor/RuntimeSmokeValidator.cs").read_text(
            encoding="utf-8"
        )
        contract = (
            TEMPLATE_ROOT / "Assets/GameTemplate/Runtime/Core/IGeneratedFeatureModule.cs"
        ).read_text(encoding="utf-8")
        assembler = (
            TEMPLATE_ROOT / "Assets/GameTemplate/Editor/PrefabSceneAssembler.cs"
        ).read_text(encoding="utf-8")

        self.assertIn("interface IGameplayStatSource", contract)
        self.assertIn("selectedUpgrade?.observableStatId", smoke)
        self.assertIn("TryFindGameplayStatSource(statId", smoke)
        self.assertIn("StatChangedInExpectedDirection", smoke)
        self.assertIn('FindPropertyRelative("observableStatId")', assembler)
        self.assertIn(
            "agentHarnessMode && string.IsNullOrWhiteSpace(option.observable_stat_id)", assembler
        )
        self.assertNotIn("SurvivorStatProperties", smoke)

    def test_template_meta_guids_are_unique(self) -> None:
        owners: dict[str, Path] = {}
        for meta_path in (TEMPLATE_ROOT / "Assets").rglob("*.meta"):
            match = re.search(
                r"(?m)^guid: ([0-9a-f]{32})$",
                meta_path.read_text(encoding="utf-8"),
            )
            self.assertIsNotNone(match, str(meta_path))
            guid = match.group(1)
            self.assertNotIn(guid, owners, f"{meta_path} duplicates {owners.get(guid)}")
            owners[guid] = meta_path

    def test_manifest_contains_required_2d_dependencies(self) -> None:
        manifest = json.loads(
            (TEMPLATE_ROOT / "Packages" / "manifest.json").read_text(encoding="utf-8")
        )
        dependencies = manifest["dependencies"]

        self.assertIn("com.unity.2d.sprite", dependencies)
        self.assertIn("com.unity.2d.tilemap", dependencies)
        self.assertIn("com.unity.modules.physics2d", dependencies)
        self.assertIn("com.unity.modules.particlesystem", dependencies)
        self.assertIn("com.unity.modules.animation", dependencies)
        self.assertIn("com.unity.ugui", dependencies)

    def test_bootstrap_scene_references_config_and_runtime_scripts(self) -> None:
        scene = (TEMPLATE_ROOT / "Assets" / "Scenes" / "Bootstrap.unity").read_text(
            encoding="utf-8"
        )
        build_settings = (
            TEMPLATE_ROOT / "ProjectSettings" / "EditorBuildSettings.asset"
        ).read_text(encoding="utf-8")

        self.assertIn("d0000000000000000000000000000001", scene)
        self.assertIn("a0000000000000000000000000000001", scene)
        self.assertIn("a0000000000000000000000000000002", scene)
        self.assertIn("Assets/Scenes/Bootstrap.unity", build_settings)

    def test_genre_module_sources_and_editor_catalog_exist(self) -> None:
        expected_sources = [
            "Assets/GameTemplate/Runtime/Common/GameStateAndRules.cs",
            "Assets/GameTemplate/Runtime/Common/PresentationAndFlow.cs",
            "Assets/GameTemplate/Runtime/Common/CombatAndEconomy.cs",
            "Assets/GameTemplate/Runtime/Platformer/PlatformerModules.cs",
            "Assets/GameTemplate/Runtime/TowerDefense/TowerDefenseModules.cs",
            "Assets/GameTemplate/Runtime/Card/CardGameModules.cs",
            "Assets/GameTemplate/Runtime/VisualNovel/VisualNovelModules.cs",
            "Assets/GameTemplate/Runtime/RaisingSimulation/RaisingSimulationModules.cs",
            "Assets/GameTemplate/Runtime/SurvivorLike/SurvivorLikeModules.cs",
            "Assets/GameTemplate/Editor/ModuleComponentCatalog.cs",
        ]

        for relative_path in expected_sources:
            with self.subTest(relative_path=relative_path):
                self.assertTrue((TEMPLATE_ROOT / relative_path).is_file())

    def test_every_planned_module_has_a_unity_component_mapping(self) -> None:
        catalog = (
            TEMPLATE_ROOT / "Assets/GameTemplate/Editor/ModuleComponentCatalog.cs"
        ).read_text(encoding="utf-8")
        mapped_ids = set(re.findall(r'\["([a-z0-9_]+)"\]\s*=\s*typeof', catalog))

        from game_pipeline.design_catalog import COMMON_MODULES, MECHANIC_TO_MODULE

        planned_ids = set(COMMON_MODULES) | set(MECHANIC_TO_MODULE.values())
        built_in_ids = {"game_bootstrap", "validation_probe"}
        self.assertEqual(planned_ids - built_in_ids, mapped_ids)


if __name__ == "__main__":
    unittest.main()
