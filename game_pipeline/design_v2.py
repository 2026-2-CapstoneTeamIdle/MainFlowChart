"""Vertical-slice game design contracts and safe deterministic fallbacks.

The v2 documents deliberately separate direction, systems, content, level,
balance, presentation, and validation.  A small local model can improve one
document at a time without being asked to invent a complete Unity game in one
response.  The deterministic platformer plan remains the safety net and is
always traversable under the movement limits recorded in the plan.
"""

from __future__ import annotations

import hashlib
import random
from collections import Counter
from itertools import pairwise

from mainflow.contracts import (
    BalancePlan,
    ContentPlan,
    DesignV2Bundle,
    GameDirectorDesign,
    GameSpec,
    LevelPlacement,
    LevelPlan,
    LevelPlatform,
    LevelZone,
    PresentationPlan,
    StatTuning,
    SystemDesign,
    ValidationPlan,
)

from game_pipeline.gameplay_contracts import (
    checkpoint_respawn_requested,
    compact_platformer_requested,
    requested_collectible_count,
    requested_play_minutes,
    requested_platform_count,
    requested_zone_count,
)
from game_pipeline.presentation_sound_assets import feedback_sound_asset_id


def _feedback_sound_id(sound_ids: list[str], cue_id: str) -> str:
    specific = feedback_sound_asset_id(cue_id)
    return specific if specific in sound_ids else (sound_ids[-1] if sound_ids else "")


def build_design_v2(
    game_spec: GameSpec,
    design_intent: str,
    *,
    variation_seed: str = "",
) -> DesignV2Bundle:
    """Build a complete, executable design bundle.

    Platformer is the first vertical-slice profile. Other genres receive a
    conservative one-zone plan so the shared contract can be extended without
    changing downstream file names.
    """

    intent = design_intent.strip() or "장르의 핵심 루프를 체험하는 게임"
    image_ids = [
        item["asset_id"]
        for item in game_spec["asset_requirements"]
        if item["asset_type"] == "image"
    ]
    sound_ids = [
        item["asset_id"]
        for item in game_spec["asset_requirements"]
        if item["asset_type"] == "sound"
    ]
    game_design = _game_design(game_spec, intent)
    system_design = _system_design(game_spec, intent)
    if game_spec["genre"] == "Platformer":
        level_plan = _platformer_level_plan(game_spec, intent, variation_seed=variation_seed)
    elif game_spec["genre"] == "TowerDefense":
        level_plan = _tower_level_plan(game_spec)
    elif game_spec["genre"] == "SurvivorLike":
        level_plan = _survivor_level_plan(game_spec)
    else:
        level_plan = _generic_level_plan(game_spec)
    content_plan = _content_plan(game_spec, level_plan, intent)
    balance_plan = _balance_plan(game_spec, intent)
    presentation_plan = _presentation_plan(game_spec, image_ids, sound_ids, intent)
    validation_plan = _validation_plan(game_spec, level_plan, intent)
    return {
        "game_design": game_design,
        "system_design": system_design,
        "content_plan": content_plan,
        "level_plan": level_plan,
        "balance_plan": balance_plan,
        "presentation_plan": presentation_plan,
        "validation_plan": validation_plan,
    }


def _presentation_plan(
    game_spec: GameSpec, image_ids: list[str], sound_ids: list[str], intent: str
) -> PresentationPlan:
    if game_spec["genre"] == "Platformer" and compact_platformer_requested(intent):
        return {
            "plan_version": "2.0.0",
            "ui_screens": ["hud", "stage_result"],
            "state_transitions": ["ready -> playing", "playing -> cleared", "cleared -> playing"],
            "feedback_cues": [
                {
                    "cue_id": "jump",
                    "trigger": "player jump accepted",
                    "visual_feedback": "player jump animation",
                    "audio_asset_id": _feedback_sound_id(sound_ids, "jump"),
                }
            ],
            "camera_effects": ["player follow"],
            "particle_requests": [],
            "animation_requests": ["idle", "run", "jump"],
            "required_image_asset_ids": image_ids,
            "required_sound_asset_ids": sound_ids,
            "ui_theme": {
                "visual_direction": "simple readable platformer",
                "palette": ["#111827", "#3B82F6", "#22C55E", "#FBBF24"],
                "typography": "readable sans serif",
                "panel_style": "compact controls and clear result",
            },
            "hud_layout": [
                {
                    "region_id": "controls",
                    "anchor": "top-left",
                    "purpose": "show movement and jump controls",
                    "visible_data": ["movement controls", "jump controls"],
                }
            ],
            "screen_requirements": [
                {
                    "screen_id": "hud",
                    "purpose": "show controls without obscuring the route",
                    "required_elements": ["movement controls", "jump controls"],
                    "activation_condition": "playing",
                },
                {
                    "screen_id": "stage_result",
                    "purpose": "confirm clear and offer replay",
                    "required_elements": ["clear title", "restart action"],
                    "activation_condition": "goal touched",
                },
            ],
        }
    if game_spec["genre"] == "TowerDefense":
        return {
            "plan_version": "2.0.0",
            "ui_screens": ["hud", "build_menu", "pause", "stage_result", "failure"],
            "state_transitions": [
                "preparation -> wave",
                "wave -> preparation",
                "wave -> cleared",
                "base_destroyed -> failed",
            ],
            "feedback_cues": [
                {
                    "cue_id": event,
                    "trigger": trigger,
                    "visual_feedback": feedback,
                    "audio_asset_id": _feedback_sound_id(sound_ids, event),
                }
                for event, trigger, feedback in (
                    ("tower_built", "tower construction succeeds", "show cost and new tower"),
                    ("tower_upgraded", "tower upgrade succeeds", "show upgraded stats and range"),
                    ("enemy_defeated", "enemy health reaches zero", "show reward and hit feedback"),
                    ("base_damaged", "enemy reaches base", "update base health and flash base"),
                    ("wave_started", "preparation expires", "show wave announcement"),
                    ("boss_arrived", "boss wave begins", "show boss warning"),
                )
            ],
            "camera_effects": ["show entire route and build points", "hit shake"],
            "particle_requests": ["tower impact", "enemy defeat", "base hit"],
            "animation_requests": ["enemy movement", "tower fire", "boss arrival"],
            "required_image_asset_ids": image_ids,
            "required_sound_asset_ids": sound_ids,
            "ui_theme": {
                "visual_direction": "clear tactical map with readable tower and enemy silhouettes",
                "palette": ["#101827", "#52D695", "#F6C453", "#E94F64", "#F4F7FB"],
                "typography": "high-contrast numeric HUD",
                "panel_style": "compact panels that do not cover build points",
            },
            "hud_layout": [
                {
                    "region_id": "defense_status",
                    "anchor": "top",
                    "purpose": "show live defense state",
                    "visible_data": [
                        "gold",
                        "base health",
                        "wave",
                        "remaining enemies",
                        "next wave timer",
                    ],
                },
                {
                    "region_id": "tower_selection",
                    "anchor": "bottom-right",
                    "purpose": "choose and upgrade a tower",
                    "visible_data": ["tower costs", "selected tower stats", "range indicator"],
                },
                {
                    "region_id": "wave_feedback",
                    "anchor": "top-center",
                    "purpose": "announce waves, boss arrival, and base damage",
                    "visible_data": ["status banner", "boss warning"],
                },
            ],
            "screen_requirements": [
                {
                    "screen_id": "hud",
                    "purpose": "continuous economy and wave readability",
                    "required_elements": ["gold", "base health", "wave", "enemy count", "timer"],
                    "activation_condition": "playing",
                },
                {
                    "screen_id": "build_menu",
                    "purpose": "choose a tower before paying its cost",
                    "required_elements": [
                        "three tower choices",
                        "costs",
                        "upgrade",
                        "range indicator",
                    ],
                    "activation_condition": "build point or tower selected",
                },
                {
                    "screen_id": "stage_result",
                    "purpose": "report successful defense",
                    "required_elements": ["wave count", "defeated enemies", "restart"],
                    "activation_condition": "final wave cleared",
                },
                {
                    "screen_id": "failure",
                    "purpose": "report base destruction",
                    "required_elements": ["base health", "wave count", "retry"],
                    "activation_condition": "base health reaches zero",
                },
            ],
        }
    if game_spec["genre"] == "SurvivorLike":
        return {
            "plan_version": "2.0.0",
            "ui_screens": ["hud", "pause", "level_up_choice", "stage_result", "failure"],
            "state_transitions": [
                "ready -> playing",
                "playing -> level_up_choice -> playing",
                "playing -> failed",
                "playing -> boss -> cleared",
            ],
            "feedback_cues": [
                {
                    "cue_id": "player_hit",
                    "trigger": "enemy contact damage accepted",
                    "visual_feedback": "HP 감소, 적색 플래시와 카메라 흔들림",
                    "audio_asset_id": _feedback_sound_id(sound_ids, "player_hit"),
                },
                {
                    "cue_id": "xp_pickup",
                    "trigger": "experience gem collected",
                    "visual_feedback": "경험치 바 증가와 획득 위치 팝",
                    "audio_asset_id": _feedback_sound_id(sound_ids, "xp_pickup"),
                },
                {
                    "cue_id": "level_up",
                    "trigger": "experience threshold reached",
                    "visual_feedback": "시간 정지 후 무작위 특전 3개 표시",
                    "audio_asset_id": _feedback_sound_id(sound_ids, "level_up"),
                },
                {
                    "cue_id": "boss_spawn",
                    "trigger": "survival timer reaches boss threshold",
                    "visual_feedback": "보스 경고와 카메라 강조",
                    "audio_asset_id": _feedback_sound_id(sound_ids, "boss_spawn"),
                },
            ],
            "camera_effects": ["player follow", "hit shake", "boss emphasis"],
            "particle_requests": ["weapon hit burst", "experience pickup", "level up aura"],
            "animation_requests": ["idle", "run", "attack", "hit", "death"],
            "required_image_asset_ids": image_ids,
            "required_sound_asset_ids": sound_ids,
            "ui_theme": {
                "visual_direction": "compact survival HUD with strong danger and reward contrast",
                "palette": ["#101827", "#E94F64", "#55D6BE", "#F6C453", "#F4F7FB"],
                "typography": "high-contrast sans serif with large numeric counters",
                "panel_style": "dark cards with colored progress fills",
            },
            "hud_layout": [
                {
                    "region_id": "survival_status",
                    "anchor": "top-left",
                    "purpose": "keep survival state readable during dense combat",
                    "visible_data": ["health bar", "level", "experience bar", "kill count"],
                },
                {
                    "region_id": "encounter_status",
                    "anchor": "top-center",
                    "purpose": "communicate time pressure and boss timing",
                    "visible_data": ["survival timer", "boss warning"],
                },
                {
                    "region_id": "build_summary",
                    "anchor": "bottom-left",
                    "purpose": "show the current weapon build without blocking play",
                    "visible_data": ["weapon icons", "upgrade levels"],
                },
            ],
            "screen_requirements": [
                {
                    "screen_id": "hud",
                    "purpose": "continuous combat and progression readability",
                    "required_elements": [
                        "health bar",
                        "experience bar",
                        "level",
                        "timer",
                        "kill count",
                    ],
                    "activation_condition": "playing",
                },
                {
                    "screen_id": "level_up_choice",
                    "purpose": "choose one of three readable upgrades",
                    "required_elements": ["three upgrade cards", "title", "selection feedback"],
                    "activation_condition": "level threshold reached",
                },
                {
                    "screen_id": "stage_result",
                    "purpose": "summarize a successful run",
                    "required_elements": ["result title", "run statistics", "restart action"],
                    "activation_condition": "boss defeated",
                },
                {
                    "screen_id": "failure",
                    "purpose": "explain defeat and offer a retry",
                    "required_elements": ["defeat title", "run statistics", "retry action"],
                    "activation_condition": "player health reaches zero",
                },
            ],
        }
    plan: PresentationPlan = {
        "plan_version": "2.0.0",
        "ui_screens": ["hud", "pause", "stage_result", "failure"],
        "state_transitions": [
            "ready -> playing",
            "playing -> checkpoint",
            "playing -> failed",
            "playing -> cleared",
        ],
        "feedback_cues": [
            {
                "cue_id": "player_hit",
                "trigger": "player damaged",
                "visual_feedback": "짧은 적색 플래시와 카메라 흔들림",
                "audio_asset_id": _feedback_sound_id(sound_ids, "player_hit"),
            },
            {
                "cue_id": "collectible_pickup",
                "trigger": "collectible acquired",
                "visual_feedback": "획득 위치 팝과 HUD 수치 갱신",
                "audio_asset_id": _feedback_sound_id(sound_ids, "collectible_pickup"),
            },
            {
                "cue_id": "checkpoint_reached",
                "trigger": "checkpoint activated",
                "visual_feedback": "체크포인트 색상 변화와 안내 문구",
                "audio_asset_id": _feedback_sound_id(sound_ids, "checkpoint_reached"),
            },
        ],
        "camera_effects": ["player follow", "hit shake", "goal emphasis"],
        "particle_requests": ["landing dust", "pickup burst", "checkpoint pulse"],
        "animation_requests": ["idle", "run", "jump", "fall", "hit"],
        "required_image_asset_ids": image_ids,
        "required_sound_asset_ids": sound_ids,
        "ui_theme": {
            "visual_direction": "adventure HUD with clear objective and traversal feedback",
            "palette": ["#111827", "#3B82F6", "#22C55E", "#FBBF24", "#F8FAFC"],
            "typography": "bold readable sans serif with compact supporting labels",
            "panel_style": "layered opaque cards, rounded visual rhythm, bright progress fills",
        },
        "hud_layout": [
            {
                "region_id": "player_status",
                "anchor": "top-left",
                "purpose": "show survivability without covering the route",
                "visible_data": ["health bar", "current ability state"],
            },
            {
                "region_id": "objective_status",
                "anchor": "top-right",
                "purpose": "make collection and goal conditions continuously clear",
                "visible_data": ["objective text", "collectible progress", "score"],
            },
            {
                "region_id": "context_feedback",
                "anchor": "center",
                "purpose": "briefly communicate checkpoints, damage, and completion",
                "visible_data": ["status banner", "interaction prompt"],
            },
        ],
        "screen_requirements": [
            {
                "screen_id": "hud",
                "purpose": "continuous health and objective readability",
                "required_elements": ["health bar", "objective tracker", "collectible counter"],
                "activation_condition": "playing",
            },
            {
                "screen_id": "pause",
                "purpose": "pause safely and expose core actions",
                "required_elements": ["resume", "restart", "controls summary"],
                "activation_condition": "pause input",
            },
            {
                "screen_id": "stage_result",
                "purpose": "confirm completion and summarize performance",
                "required_elements": ["clear title", "score summary", "restart action"],
                "activation_condition": "goal completed",
            },
            {
                "screen_id": "failure",
                "purpose": "communicate defeat and enable retry",
                "required_elements": ["failure reason", "retry action"],
                "activation_condition": "player health reaches zero",
            },
        ],
    }
    if checkpoint_respawn_requested(intent):
        plan["ui_screens"] = [screen for screen in plan["ui_screens"] if screen != "failure"]
        plan["screen_requirements"] = [
            screen for screen in plan["screen_requirements"] if screen["screen_id"] != "failure"
        ]
        plan["state_transitions"] = [
            transition
            for transition in plan["state_transitions"]
            if transition != "playing -> failed"
        ]
    if not any(word in intent.lower() for word in ("pause", "일시 정지", "일시정지", "정지 메뉴")):
        plan["ui_screens"] = [screen for screen in plan["ui_screens"] if screen != "pause"]
        plan["screen_requirements"] = [
            screen for screen in plan["screen_requirements"] if screen["screen_id"] != "pause"
        ]
    if not any(word in intent.lower() for word in ("score", "점수", "스코어")):
        for region in plan["hud_layout"]:
            region["visible_data"] = [value for value in region["visible_data"] if value != "score"]
        for screen in plan["screen_requirements"]:
            screen["required_elements"] = [
                value for value in screen["required_elements"] if value != "score summary"
            ]
    if not any(word in intent.lower() for word in ("ability", "능력", "스킬", "대시", "dash")):
        for region in plan["hud_layout"]:
            region["visible_data"] = [
                value for value in region["visible_data"] if value != "current ability state"
            ]
    return plan


def validate_design_v2(bundle: DesignV2Bundle) -> None:
    """Reject plans that cannot produce the promised vertical slice."""

    compact = bundle["level_plan"]["genre"] == "Platformer" and compact_platformer_requested(
        bundle["game_design"]["player_experience"]
    )
    requested_minutes = requested_play_minutes(bundle["game_design"]["player_experience"])
    if bundle["game_design"]["target_play_minutes"] != requested_minutes:
        raise ValueError("target_play_minutes must match the explicitly requested playtime")
    stats = {item["stat_id"]: item for item in bundle["balance_plan"]["stats"]}
    genre = bundle["level_plan"]["genre"]
    player_health = stats.get("base_health" if genre == "TowerDefense" else "player_health")
    if player_health is None and not compact:
        raise ValueError(
            "balance_plan requires base_health"
            if genre == "TowerDefense"
            else "balance_plan requires player_health"
        )
    if player_health is not None and (
        player_health["minimum"] <= 0
        or player_health["initial"] <= 0
        or player_health["maximum"] < player_health["initial"]
    ):
        raise ValueError(
            "base_health must start positive and within its valid range"
            if genre == "TowerDefense"
            else "player_health must start positive and within its valid range"
        )
    move_speed = stats.get("move_speed")
    if genre != "TowerDefense" and (move_speed is None or move_speed["initial"] <= 0):
        raise ValueError("balance_plan requires a positive initial move_speed")
    level = bundle["level_plan"]
    required_zone_fields = {
        "zone_id",
        "title",
        "purpose",
        "challenge",
        "reward",
        "difficulty",
        "required_mechanics",
        "start_x",
        "end_x",
        "checkpoint",
        "platforms",
        "hazards",
        "enemies",
        "collectibles",
    }
    zone_ids: set[str] = set()
    for index, zone in enumerate(level["zones"]):
        missing = required_zone_fields - set(zone)
        if missing:
            raise ValueError(f"level_plan zone {index} is missing fields: {sorted(missing)}")
        zone_id = zone["zone_id"].strip()
        if not zone_id or zone_id in zone_ids:
            raise ValueError(f"level_plan zone {index} has an empty or duplicate zone_id")
        zone_ids.add(zone_id)
    if level["genre"] == "Platformer":
        if compact:
            if len(level["zones"]) != 1 or level["zones"][0]["purpose"] != "mastery":
                raise ValueError("Compact Platformer requires one playable stage")
        else:
            if len(level["zones"]) < 3:
                raise ValueError("Platformer level_plan requires at least three zones")
            if {zone["purpose"] for zone in level["zones"]} != {
                "tutorial",
                "challenge",
                "mastery",
            }:
                raise ValueError("Platformer zones must cover tutorial, challenge, and mastery")
        _validate_platformer_route(
            level, bundle["game_design"]["target_play_minutes"], compact=compact
        )
        if compact:
            zone = level["zones"][0]
            requested_rewards = requested_collectible_count(
                bundle["game_design"]["player_experience"]
            )
            if (
                zone["hazards"]
                or zone["enemies"]
                or zone["checkpoint"] is not None
                or any(bundle["content_plan"][category] for category in ("enemies", "obstacles"))
                or (
                    requested_rewards is None
                    and (zone["collectibles"] or bundle["content_plan"]["rewards"])
                )
            ):
                raise ValueError("Compact Platformer must not add excluded world content")
            platform_count = requested_platform_count(bundle["game_design"]["player_experience"])
            if platform_count is not None and len(zone["platforms"]) != platform_count:
                raise ValueError("Compact Platformer changed the requested platform count")
        requested_rewards = requested_collectible_count(bundle["game_design"]["player_experience"])
        if requested_rewards is not None:
            actual_rewards = sum(len(zone["collectibles"]) for zone in level["zones"])
            if actual_rewards != requested_rewards:
                raise ValueError(
                    f"Platformer requires {requested_rewards} collectibles, found {actual_rewards}"
                )
        content = bundle["content_plan"]
        for category, collection in (
            ("enemies", "enemies"),
            ("obstacles", "hazards"),
            ("rewards", "collectibles"),
        ):
            for definition in content[category]:  # type: ignore[literal-required]
                actual = _count_placements(level, collection, definition["content_id"])
                if actual != definition["count"]:
                    raise ValueError(
                        f"{definition['content_id']} expects {definition['count']} placements, "
                        f"found {actual}"
                    )
    if level["genre"] == "Platformer":
        scenario_ids = {
            scenario["scenario_id"] for scenario in bundle["validation_plan"]["scenarios"]
        }
        required_scenarios = {"start_to_goal", "checkpoint_recovery", "feature_binding"}
        if scenario_ids != required_scenarios:
            raise ValueError(
                "validation_plan must contain exactly the executable platformer scenarios"
            )
    elif level["genre"] == "SurvivorLike":
        scenario_ids = {
            scenario["scenario_id"] for scenario in bundle["validation_plan"]["scenarios"]
        }
        if "survivor_spawn_chase_attack_progression" not in scenario_ids:
            raise ValueError("SurvivorLike validation requires its executable runtime scenario")
        if len(level["zones"]) < 3:
            raise ValueError(
                "SurvivorLike level_plan requires opening, escalation, and boss phases"
            )
        if not bundle["content_plan"]["enemies"] or not bundle["content_plan"]["rewards"]:
            raise ValueError("SurvivorLike content requires enemies and progression rewards")
    elif level["genre"] == "TowerDefense":
        content = bundle["content_plan"]
        system = bundle["system_design"]
        if not {"gold", "base_health", "wave"} <= set(system["resources"]):
            raise ValueError("TowerDefense system requires gold, base health, and waves")
        if not {"tower_built", "enemy_defeated", "base_damaged", "wave_started"} <= {
            event["event_id"] for event in system["event_connections"]
        }:
            raise ValueError("TowerDefense system lacks gameplay event connections")
        if len({enemy["content_id"] for enemy in content["enemies"]}) < 5:
            raise ValueError("TowerDefense requires five distinct enemy definitions")
        if len(level["zones"]) < 5 or not all(zone["enemies"] for zone in level["zones"]):
            raise ValueError("TowerDefense requires five waves with planned enemy types")
        enemy_ids = {enemy["content_id"] for enemy in content["enemies"]}
        if any(
            not enemy["behaviors"]
            or not {"health", "speed", "base_damage", "gold_reward"}
            <= {stat["stat_id"] for stat in enemy["stats"]}
            for enemy in content["enemies"]
        ):
            raise ValueError("TowerDefense enemies need behavior and combat/economy stats")
        if any(
            placement["archetype"] not in enemy_ids
            for zone in level["zones"]
            for placement in zone["enemies"]
        ):
            raise ValueError("TowerDefense wave references an undefined enemy type")
        if not {"gold", "tower_damage", "tower_range"} <= stats.keys():
            raise ValueError("TowerDefense balance requires economy and tower combat stats")
        if not {"hud", "build_menu"} <= set(bundle["presentation_plan"]["ui_screens"]):
            raise ValueError("TowerDefense presentation requires HUD and build menu")
        scenario_ids = {
            scenario["scenario_id"] for scenario in bundle["validation_plan"]["scenarios"]
        }
        required_scenarios = {
            "tower_build_and_spend",
            "tower_spawn_and_path",
            "tower_kill_reward",
        }
        if scenario_ids != required_scenarios:
            raise ValueError(
                "validation_plan must contain exactly the executable tower-defense scenarios"
            )
    elif not bundle["validation_plan"]["scenarios"]:
        raise ValueError("validation_plan requires at least one executable scenario")
    presentation = bundle["presentation_plan"]
    if "hud" not in presentation["ui_screens"]:
        raise ValueError("presentation_plan requires a HUD")
    if len(presentation["ui_theme"]["palette"]) < 4:
        raise ValueError("presentation_plan UI theme requires at least four palette colors")
    if len(presentation["hud_layout"]) < (1 if compact else 3):
        raise ValueError("presentation_plan requires intentional HUD regions")
    screen_ids = {item["screen_id"] for item in presentation["screen_requirements"]}
    checkpoint_respawn = checkpoint_respawn_requested(bundle["game_design"]["player_experience"])
    required_screen_ids = {"hud", "stage_result"}
    if not checkpoint_respawn and not compact:
        required_screen_ids.add("failure")
    if not screen_ids.issuperset(required_screen_ids):
        raise ValueError("presentation_plan is missing required state screen specifications")
    if checkpoint_respawn and "failure" in screen_ids:
        raise ValueError("checkpoint respawn must not require a health-zero failure screen")
    for screen in presentation["screen_requirements"]:
        if not screen["required_elements"]:
            raise ValueError(
                f"presentation screen {screen['screen_id']} requires concrete UI elements"
            )
    cue_ids = {cue["cue_id"] for cue in presentation["feedback_cues"]}
    if level["genre"] == "SurvivorLike":
        required_cues = {"player_hit", "xp_pickup", "level_up", "boss_spawn"}
    elif level["genre"] == "TowerDefense":
        required_cues = {
            "tower_built",
            "tower_upgraded",
            "enemy_defeated",
            "base_damaged",
            "wave_started",
            "boss_arrived",
        }
    else:
        required_cues = {"player_hit", "collectible_pickup", "checkpoint_reached"}
    if not compact and not cue_ids.issuperset(required_cues):
        raise ValueError("presentation_plan is missing required gameplay feedback cues")
    if not compact and "hit shake" not in presentation["camera_effects"]:
        raise ValueError("presentation_plan requires hit shake feedback")


def _game_design(game_spec: GameSpec, intent: str) -> GameDirectorDesign:
    target_minutes = requested_play_minutes(intent)
    if game_spec["genre"] == "Platformer" and compact_platformer_requested(intent):
        return {
            "design_version": "2.0.0",
            "title": game_spec["title"],
            "player_experience": intent,
            "target_play_minutes": 0,
            "differentiators": ["one short traversable route", "generated player and stage art"],
            "experience_curve": {
                "opening": "move and jump from the safe start",
                "midgame": "cross two short gaps on fixed platforms",
                "endgame": "touch the exit and restart from the result screen",
            },
            "win_conditions": list(game_spec["win_conditions"]),
            "lose_conditions": [],
        }
    if game_spec["genre"] == "TowerDefense":
        return {
            "design_version": "2.0.0",
            "title": game_spec["title"],
            "player_experience": intent,
            "target_play_minutes": target_minutes,
            "differentiators": [
                "route-aware tower placement",
                "distinct enemy counterplay",
                "economic upgrade choices",
            ],
            "experience_curve": {
                "opening": "prepare defenses and learn tower costs before wave one",
                "midgame": "adapt placements to fast, armored, and ranged enemies",
                "endgame": "upgrade the defense and survive the boss wave",
            },
            "win_conditions": list(game_spec["win_conditions"]),
            "lose_conditions": list(game_spec["lose_conditions"]),
        }
    return {
        "design_version": "2.0.0",
        "title": game_spec["title"],
        "player_experience": intent,
        "target_play_minutes": target_minutes,
        "differentiators": [
            "요청 기능을 진행 필수 동작으로 사용",
            "구역마다 새 규칙을 소개하고 마지막에 조합",
            "실패 지점과 보상을 가까이 배치해 즉시 재도전",
        ],
        "experience_curve": {
            "opening": "안전한 공간에서 이동과 핵심 기능을 한 번씩 학습",
            "midgame": "적·함정·수집물을 섞어 기능을 응용",
            "endgame": "앞서 배운 기능을 연속 사용해 목표에 도달",
        },
        "win_conditions": list(game_spec["win_conditions"]),
        "lose_conditions": (
            [] if checkpoint_respawn_requested(intent) else list(game_spec["lose_conditions"])
        ),
    }


def _system_design(game_spec: GameSpec, intent: str) -> SystemDesign:
    abilities = [feature["description"] for feature in game_spec["features"]]
    if game_spec["genre"] == "Platformer" and compact_platformer_requested(intent):
        return {
            "design_version": "2.0.0",
            "player_states": ["ready", "moving", "airborne", "falling", "cleared"],
            "player_abilities": abilities,
            "enemy_states": [],
            "combat_formulas": [],
            "resources": ["collectibles"] if requested_collectible_count(intent) else [],
            "progression": (
                ["cross fixed platforms", "collect requested rewards", "unlock exit", "restart"]
                if requested_collectible_count(intent)
                else ["cross fixed platforms", "touch exit", "restart"]
            ),
            "save_data": [],
            "event_connections": [
                {
                    "event_id": event_id,
                    "producer": producer,
                    "consumers": consumers,
                    "payload": payload,
                }
                for event_id, producer, consumers, payload in (
                    ("player_jumped", "movement", ["jump animation", "jump sound"], []),
                    ("player_fell", "fall boundary", ["spawn recovery"], []),
                    ("goal_reached", "exit trigger", ["clear UI"], []),
                )
            ],
            "stats": [
                {
                    "stat_id": "player_health",
                    "initial": 3,
                    "minimum": 1,
                    "maximum": 8,
                    "unit": "hit",
                },
                {
                    "stat_id": "move_speed",
                    "initial": 7,
                    "minimum": 4,
                    "maximum": 12,
                    "unit": "units/s",
                },
                {
                    "stat_id": "jump_height",
                    "initial": 2.4,
                    "minimum": 1.8,
                    "maximum": 3.5,
                    "unit": "units",
                },
            ],
        }
    if game_spec["genre"] == "TowerDefense":
        return {
            "design_version": "2.0.0",
            "player_states": [
                "preparing",
                "selecting_build_point",
                "building",
                "upgrading",
                "paused",
                "victory",
                "defeat",
            ],
            "player_abilities": abilities,
            "enemy_states": [
                "spawn",
                "follow_route",
                "ranged_attack",
                "damaged",
                "defeated",
                "base_reached",
            ],
            "combat_formulas": [
                "projectile_damage = tower_damage",
                "cannon impact damages every enemy within splash_radius",
                "base_health_after_leak = max(0, base_health - enemy_base_damage)",
            ],
            "resources": ["gold", "base_health", "wave", "remaining_enemies", "wave_timer"],
            "progression": [
                "build tower -> defeat enemy -> earn gold -> upgrade tower",
                "defend five increasingly difficult waves -> defeat boss -> victory",
            ],
            "save_data": ["highest_wave", "best_clear_time", "towers_built", "enemies_defeated"],
            "event_connections": [
                {
                    "event_id": event,
                    "producer": producer,
                    "consumers": consumers,
                    "payload": payload,
                }
                for event, producer, consumers, payload in (
                    (
                        "tower_built",
                        "build controller",
                        ["gold hud", "tower visual", "build sound"],
                        ["tower_type", "cost"],
                    ),
                    (
                        "tower_upgraded",
                        "upgrade controller",
                        ["tower stats", "range visual", "upgrade sound"],
                        ["tower_id", "new_level"],
                    ),
                    (
                        "enemy_defeated",
                        "enemy health",
                        ["gold reward", "enemy counter", "defeat sound"],
                        ["enemy_type", "reward"],
                    ),
                    (
                        "base_damaged",
                        "path endpoint",
                        ["base health hud", "hit feedback", "defeat check"],
                        ["damage", "remaining_health"],
                    ),
                    (
                        "wave_started",
                        "wave spawner",
                        ["wave hud", "wave announcement", "wave sound"],
                        ["wave_number"],
                    ),
                    ("boss_arrived", "wave spawner", ["boss warning", "boss sound"], ["enemy_id"]),
                )
            ],
            "stats": [
                {
                    "stat_id": "base_health",
                    "initial": 20,
                    "minimum": 1,
                    "maximum": 100,
                    "unit": "hp",
                },
                {"stat_id": "gold", "initial": 120, "minimum": 0, "maximum": 9999, "unit": "gold"},
                {
                    "stat_id": "tower_damage",
                    "initial": 12,
                    "minimum": 1,
                    "maximum": 100,
                    "unit": "hp",
                },
                {
                    "stat_id": "tower_range",
                    "initial": 4,
                    "minimum": 1,
                    "maximum": 12,
                    "unit": "world units",
                },
            ],
        }
    if game_spec["genre"] == "SurvivorLike":
        return {
            "design_version": "2.0.0",
            "player_states": ["ready", "moving", "hurt", "level_up_choice", "dead", "victory"],
            "player_abilities": abilities,
            "enemy_states": ["spawn", "chase", "contact_attack", "defeated", "boss"],
            "combat_formulas": [
                "accepted_damage = max(1, contact_damage - defense)",
                "one enemy can damage the player at most once per invulnerability interval",
            ],
            "resources": ["health", "experience", "level", "survival_time"],
            "progression": [
                "defeated enemy -> experience gem -> level up -> choose one of three upgrades",
                "survival time -> stronger spawn wave -> boss -> victory",
            ],
            "save_data": ["best survival time", "highest level", "boss defeats"],
            "event_connections": [
                {
                    "event_id": "enemy_defeated",
                    "producer": "enemy health",
                    "consumers": ["experience gem spawn", "score", "audio feedback"],
                    "payload": ["enemy_id", "experience_value", "world_position"],
                },
                {
                    "event_id": "player_damaged",
                    "producer": "contact damage",
                    "consumers": ["health hud", "invulnerability", "hit feedback"],
                    "payload": ["remaining_health", "maximum_health"],
                },
                {
                    "event_id": "level_up",
                    "producer": "experience system",
                    "consumers": ["time pause", "upgrade selection", "hud"],
                    "payload": ["level", "three_upgrade_choices"],
                },
            ],
            "stats": _survivor_stats(),
        }
    return {
        "design_version": "2.0.0",
        "player_states": ["ready", "moving", "airborne", "hurt", "dead", "cleared"],
        "player_abilities": abilities,
        "enemy_states": ["idle", "patrol", "chase", "attack", "defeated"],
        "combat_formulas": [
            "final_damage = max(1, attack - defense)",
            "invulnerability_seconds = 0.75 after player damage",
        ],
        "resources": ["health", "collectibles", "checkpoint progress"],
        "progression": ["zone completion", "checkpoint activation", "goal unlock"],
        "save_data": ["last checkpoint", "collected ids", "best clear time"],
        "event_connections": [
            {
                "event_id": "collectible_acquired",
                "producer": "collectible",
                "consumers": ["hud", "goal_rule", "feedback"],
                "payload": ["collectible_id", "current_count"],
            },
            {
                "event_id": "checkpoint_activated",
                "producer": "checkpoint",
                "consumers": ["respawn", "hud", "save"],
                "payload": ["checkpoint_id", "position"],
            },
        ],
        "stats": [
            {"stat_id": "player_health", "initial": 3, "minimum": 1, "maximum": 8, "unit": "hit"},
            {"stat_id": "move_speed", "initial": 7, "minimum": 4, "maximum": 12, "unit": "units/s"},
            {
                "stat_id": "jump_height",
                "initial": 2.4,
                "minimum": 1.8,
                "maximum": 3.5,
                "unit": "units",
            },
        ],
    }


def _content_plan(game_spec: GameSpec, level_plan: LevelPlan, intent: str) -> ContentPlan:
    if game_spec["genre"] == "TowerDefense":
        enemy_profiles = (
            (
                "infantry",
                "basic route pressure",
                14,
                1.2,
                1,
                10,
                ["follow route", "damage base at endpoint"],
            ),
            (
                "fast",
                "speed challenge",
                8,
                2.0,
                1,
                14,
                ["follow route quickly", "damage base at endpoint"],
            ),
            (
                "heavy",
                "high-health priority target",
                55,
                0.7,
                2,
                24,
                ["follow route slowly", "absorb multiple hits"],
            ),
            (
                "ranged",
                "attacks the defense from distance",
                25,
                1.0,
                1,
                20,
                ["follow route", "fire at a target within attack range"],
            ),
            (
                "boss",
                "final wave objective",
                240,
                0.6,
                5,
                100,
                ["follow route", "distinct boss attack", "victory when defeated"],
            ),
        )
        return {
            "plan_version": "2.0.0",
            "enemies": [
                {
                    "content_id": enemy_id,
                    "role": role,
                    "count": sum(
                        placement["archetype"] == enemy_id
                        for zone in level_plan["zones"]
                        for placement in zone["enemies"]
                    ),
                    "stats": [
                        {"stat_id": "health", "value": health},
                        {"stat_id": "speed", "value": speed},
                        {"stat_id": "base_damage", "value": damage},
                        {"stat_id": "gold_reward", "value": reward},
                    ],
                    "behaviors": behaviors,
                }
                for enemy_id, role, health, speed, damage, reward, behaviors in enemy_profiles
            ],
            "obstacles": [],
            "rewards": [
                {
                    "content_id": "kill_gold",
                    "role": "fund construction and upgrades through combat",
                    "count": sum(len(zone["enemies"]) for zone in level_plan["zones"]),
                    "stats": [{"stat_id": "gold", "value": 10}],
                    "behaviors": ["grant exactly once on enemy death", "update gold hud"],
                }
            ],
            "stages": [zone["title"] for zone in level_plan["zones"]],
            "final_goal": "defend the base through five waves and defeat the boss",
        }
    if game_spec["genre"] == "Platformer":
        enemy_counts = _placement_counts(level_plan, "enemies")
        obstacle_counts = _placement_counts(level_plan, "hazards")
        reward_counts = _placement_counts(level_plan, "collectibles")
        enemy_profiles = {
            "patrol_enemy": (1, 1.8, 1, 1.5, "이동 타이밍 학습"),
            "fast_patrol_enemy": (1, 3.0, 1, 2.0, "빠른 대응과 이동 기능 사용 유도"),
            "armored_patrol_enemy": (3, 1.1, 2, 1.2, "응용 구간의 회피 경로 압박"),
        }
        obstacle_profiles = {
            "floor_spike": (1, 0.3, "점프 정확도 검사"),
            "timed_spike": (1, 0.2, "이동 타이밍과 정지 판단 검사"),
            "damage_orb": (2, 0.1, "공중 이동 경로 제한"),
        }
        reward_profiles = {
            "route_collectible": (1, "주 진행 경로 유도"),
            "bonus_collectible": (3, "위험한 선택 경로에 추가 보상 제공"),
        }
        return {
            "plan_version": "2.0.0",
            "enemies": [
                {
                    "content_id": content_id,
                    "role": f"{role}: {intent[:36]}",
                    "count": count,
                    "stats": [
                        {"stat_id": "health", "value": profile[0]},
                        {"stat_id": "speed", "value": profile[1]},
                        {"stat_id": "contact_damage", "value": profile[2]},
                        {"stat_id": "patrol_range", "value": profile[3]},
                    ],
                    "behaviors": ["patrol platform", "turn at edge", "damage on contact"],
                }
                for content_id, count in enemy_counts.items()
                for profile in [enemy_profiles[content_id]]
                for role in [profile[4]]
            ],
            "obstacles": [
                {
                    "content_id": content_id,
                    "role": role,
                    "count": count,
                    "stats": [
                        {"stat_id": "damage", "value": profile[0]},
                        {"stat_id": "reset_delay", "value": profile[1]},
                    ],
                    "behaviors": ["damage on contact", "respawn at checkpoint"],
                }
                for content_id, count in obstacle_counts.items()
                for profile in [obstacle_profiles[content_id]]
                for role in [profile[2]]
            ],
            "rewards": [
                {
                    "content_id": content_id,
                    "role": profile[1],
                    "count": count,
                    "stats": [{"stat_id": "score", "value": profile[0]}],
                    "behaviors": ["pickup", "bonus feedback", "update hud"],
                }
                for content_id, count in reward_counts.items()
                for profile in [reward_profiles[content_id]]
            ],
            "stages": [zone["title"] for zone in level_plan["zones"]],
            "final_goal": f"필수 보상을 획득하고 {intent[:48]}의 최종 목표에 도달",
        }
    if game_spec["genre"] == "SurvivorLike":
        return {
            "plan_version": "2.0.0",
            "enemies": [
                {
                    "content_id": "swarm_enemy",
                    "role": "빠르게 접근하는 기본 추적 적",
                    "count": 12,
                    "stats": [
                        {"stat_id": "health", "value": 1},
                        {"stat_id": "speed", "value": 2.4},
                    ],
                    "behaviors": ["spawn outside camera", "chase player", "contact damage"],
                },
                {
                    "content_id": "armored_enemy",
                    "role": "여러 번 공격해야 쓰러지는 압박 적",
                    "count": 5,
                    "stats": [
                        {"stat_id": "health", "value": 5},
                        {"stat_id": "speed", "value": 1.4},
                    ],
                    "behaviors": ["chase player", "resist one hit", "drop larger experience gem"],
                },
                {
                    "content_id": "survival_boss",
                    "role": "최종 생존 목표",
                    "count": 1,
                    "stats": [
                        {"stat_id": "health", "value": 60},
                        {"stat_id": "speed", "value": 1.1},
                    ],
                    "behaviors": ["spawn at time threshold", "chase player", "victory on defeat"],
                },
            ],
            "obstacles": [
                {
                    "content_id": "arena_pressure_zone",
                    "role": "안전한 이동 경로를 주기적으로 제한",
                    "count": 2,
                    "stats": [{"stat_id": "damage", "value": 1}],
                    "behaviors": ["telegraph before activation", "damage on contact"],
                }
            ],
            "rewards": [
                {
                    "content_id": "experience_gem",
                    "role": "적 처치 위치에 생성되는 수동 수집 성장 자원",
                    "count": 17,
                    "stats": [{"stat_id": "experience", "value": 1}],
                    "behaviors": [
                        "drop on enemy defeat",
                        "collect on player overlap",
                        "update experience bar",
                    ],
                },
                {
                    "content_id": "three_choice_upgrade",
                    "role": "레벨업마다 전투를 정지하고 하나를 선택",
                    "count": 3,
                    "stats": [{"stat_id": "choice_count", "value": 3}],
                    "behaviors": [
                        "pause simulation",
                        "offer three distinct upgrades",
                        "resume after choice",
                    ],
                },
            ],
            "stages": [zone["title"] for zone in level_plan["zones"]],
            "final_goal": "시간이 지날수록 강화되는 적 무리를 버티고 보스를 처치한다.",
        }
    return {
        "plan_version": "2.0.0",
        "enemies": [],
        "obstacles": [],
        "rewards": [],
        "stages": ["introduction", "core challenge", "result"],
        "final_goal": game_spec["win_conditions"][0],
    }


def _platform(
    platform_id: str,
    x: float,
    y: float,
    width: float,
    role: str = "landing",
) -> LevelPlatform:
    return {
        "platform_id": platform_id,
        "role": role,  # type: ignore[typeddict-item]
        "x": x,
        "y": y,
        "width": width,
        "height": 0.5,
    }


def _placement(placement_id: str, archetype: str, x: float, y: float) -> LevelPlacement:
    return {
        "placement_id": placement_id,
        "archetype": archetype,
        "x": x,
        "y": y,
    }


def _platformer_level_plan(
    game_spec: GameSpec,
    intent: str,
    *,
    variation_seed: str = "",
) -> LevelPlan:
    """Create a stable but request-specific, traversable platformer route."""

    seed = int(
        hashlib.sha256(
            (
                f"platformer-v2|{game_spec['title']}|{intent}|"
                f"{'|'.join(game_spec['mechanics'])}|variation:{variation_seed}"
            ).encode()
        ).hexdigest()[:16],
        16,
    )
    rng = random.Random(seed)
    target_minutes = requested_play_minutes(intent)
    compact = compact_platformer_requested(intent)
    explicit_platforms = requested_platform_count(intent) if compact else None
    requested_rewards = requested_collectible_count(intent)
    mechanics = list(dict.fromkeys(game_spec["mechanics"]))
    if not mechanics:
        mechanics = ["move", "jump"]
    zone_count = requested_zone_count(intent, default=1 if compact else 3 + rng.randrange(3))
    purposes = (
        ["mastery"]
        if compact
        else ["tutorial", *("challenge" for _ in range(zone_count - 2)), "mastery"]
    )
    theme_words = [word for word in intent.replace(",", " ").split() if len(word) > 1]
    platform_groups: list[list[LevelPlatform]] = []
    cursor_x = -18.0
    previous_width = 3.2
    previous_y = -2.35
    platform_index = 0
    for zone_index in range(zone_count):
        group: list[LevelPlatform] = []
        minimum_platforms = max(target_minutes * 8, (requested_rewards or 0) + 1)
        count = (
            explicit_platforms or 6
            if compact
            else max(4 + rng.randrange(3), (minimum_platforms + zone_count - 1) // zone_count)
        )
        for local_index in range(count):
            width = round(rng.uniform(2.5, 3.6), 2)
            if platform_index == 0:
                x = cursor_x
            else:
                gap = rng.uniform(0.35, 1.05)
                x = cursor_x + previous_width / 2 + width / 2 + gap
            step = rng.uniform(-1.0, 0.9)
            y = round(max(-2.6, min(1.4, previous_y + step)), 2)
            role = (
                "goal" if zone_index == zone_count - 1 and local_index == count - 1 else "landing"
            )
            platform_index += 1
            group.append(_platform(f"route_{platform_index}", round(x, 2), y, width, role))
            cursor_x, previous_width, previous_y = x, width, y
        platform_groups.append(group)

    selected_reward_ids: set[str] | None = None
    if requested_rewards is not None:
        candidates = [platform for group in platform_groups for platform in group][:-1]
        if requested_rewards == 1:
            chosen_indices = [len(candidates) // 2]
        else:
            chosen_indices = [
                round(index * (len(candidates) - 1) / (requested_rewards - 1))
                for index in range(requested_rewards)
            ]
        selected_reward_ids = {candidates[index]["platform_id"] for index in chosen_indices}

    zones: list[LevelZone] = []
    hazard_index = 0
    enemy_index = 0
    collectible_index = 0
    checkpoint_index = 0
    for zone_index, (purpose, platforms) in enumerate(zip(purposes, platform_groups, strict=True)):
        introduced_count = max(1, round(len(mechanics) * (zone_index + 1) / zone_count))
        required_mechanics = mechanics if purpose == "mastery" else mechanics[:introduced_count]
        hazards: list[LevelPlacement] = []
        enemies: list[LevelPlacement] = []
        collectibles: list[LevelPlacement] = []
        danger_count = 0 if compact or purpose == "tutorial" else 1 + min(2, zone_index)
        for danger_offset in range(danger_count):
            target = platforms[min(len(platforms) - 1, danger_offset + 1)]
            hazard_index += 1
            hazard_kind = ("floor_spike", "timed_spike", "damage_orb")[
                (zone_index + danger_offset + seed) % 3
            ]
            hazard_y = -3.35 if hazard_kind != "damage_orb" else target["y"] + 1.15
            hazards.append(
                _placement(f"hazard_{hazard_index}", hazard_kind, target["x"] + 0.45, hazard_y)
            )
        enemy_count = 0 if compact or purpose == "tutorial" else 1 + (zone_index % 2)
        for enemy_offset in range(enemy_count):
            target = platforms[-(enemy_offset + 2)]
            enemy_index += 1
            enemy_kind = ("patrol_enemy", "fast_patrol_enemy", "armored_patrol_enemy")[
                min(2, zone_index + enemy_offset - 1)
            ]
            enemies.append(
                _placement(f"enemy_{enemy_index}", enemy_kind, target["x"], target["y"] + 0.65)
            )
        reward_targets = (
            [platform for platform in platforms if platform["platform_id"] in selected_reward_ids]
            if selected_reward_ids is not None
            else ([] if compact else platforms[::2])
        )
        if purpose == "mastery" and reward_targets and reward_targets[-1] is platforms[-1]:
            reward_targets = reward_targets[:-1]
        for reward_offset, target in enumerate(reward_targets):
            collectible_index += 1
            reward_kind = (
                "bonus_collectible"
                if reward_offset == len(reward_targets) - 1 and purpose != "tutorial"
                else "route_collectible"
            )
            collectibles.append(
                _placement(
                    f"collectible_{collectible_index}",
                    reward_kind,
                    target["x"],
                    target["y"] + 0.9,
                )
            )
        checkpoint = None
        if purpose != "mastery":
            checkpoint_index += 1
            checkpoint_platform = platforms[-1]
            checkpoint = _placement(
                f"checkpoint_{checkpoint_index}",
                "checkpoint",
                checkpoint_platform["x"],
                checkpoint_platform["y"] + 1.15,
            )
        title_word = theme_words[zone_index % len(theme_words)] if theme_words else "핵심"
        start_x = round(platforms[0]["x"] - platforms[0]["width"] / 2 - 0.8, 2)
        end_x = round(platforms[-1]["x"] + platforms[-1]["width"] / 2 + 0.8, 2)
        zones.append(
            {
                "zone_id": f"{purpose}_{zone_index + 1}",
                "title": f"{title_word} {purpose} 구역",
                "purpose": purpose,  # type: ignore[typeddict-item]
                "challenge": f"{', '.join(required_mechanics)}를 사용해 {title_word} 도전을 통과",
                "reward": "체크포인트와 진행 보상" if checkpoint else "목표 문 개방과 클리어",
                "difficulty": zone_index + 1,
                "required_mechanics": required_mechanics,
                "start_x": start_x,
                "end_x": end_x,
                "checkpoint": checkpoint,
                "platforms": platforms,
                "hazards": hazards,
                "enemies": enemies,
                "collectibles": collectibles,
            }
        )

    first_platform = platform_groups[0][0]
    final_platform = platform_groups[-1][-1]
    goal_x = final_platform["x"] + final_platform["width"] * 0.5 - 0.5
    return {
        "plan_version": "2.0.0",
        "genre": "Platformer",
        "player_spawn": _placement(
            "player_spawn", "player", first_platform["x"], first_platform["y"] + 0.95
        ),
        "goal": _placement("stage_goal", "goal", goal_x, final_platform["y"] + 1.25),
        "zones": zones,
        "safe_start_seconds": round(rng.uniform(5.0, 8.0), 2),
        "camera_orthographic_size": round(rng.uniform(5.0, 6.2), 2),
        "max_horizontal_gap": 1.35,
        "max_step_up": 1.15,
        "minimum_landing_width": 2.4,
    }


def _placement_counts(level_plan: LevelPlan, collection: str) -> Counter[str]:
    return Counter(
        placement["archetype"]
        for zone in level_plan["zones"]
        for placement in zone[collection]  # type: ignore[literal-required]
    )


def _generic_level_plan(game_spec: GameSpec) -> LevelPlan:
    return {
        "plan_version": "2.0.0",
        "genre": game_spec["genre"],
        "player_spawn": _placement("player_spawn", "player", 0, 0),
        "goal": _placement("stage_goal", "goal", 8, 0),
        "zones": [],
        "safe_start_seconds": 5.0,
        "camera_orthographic_size": 6.0,
        "max_horizontal_gap": 1.4,
        "max_step_up": 1.15,
        "minimum_landing_width": 2.4,
    }


def _tower_level_plan(game_spec: GameSpec) -> LevelPlan:
    waves = (
        ("opening", "infantry", "infantry", "infantry"),
        ("speed", "infantry", "fast", "fast"),
        ("armor", "infantry", "heavy", "fast"),
        ("ranged", "heavy", "ranged", "fast"),
        ("boss", "boss", "ranged", "heavy"),
    )
    zones: list[LevelZone] = []
    for index, (title, *enemy_types) in enumerate(waves, start=1):
        zones.append(
            {
                "zone_id": f"wave_{index}",
                "title": f"Wave {index}: {title}",
                "purpose": "tutorial" if index == 1 else ("mastery" if index == 5 else "challenge"),
                "challenge": f"defend the base against {', '.join(enemy_types)}",
                "reward": "gold for construction and upgrades" if index < 5 else "victory",
                "difficulty": index,
                "required_mechanics": list(dict.fromkeys(game_spec["mechanics"]))
                or ["tower_placement"],
                "start_x": float(index - 1),
                "end_x": float(index),
                "checkpoint": None,
                "platforms": [],
                "hazards": [],
                "enemies": [
                    _placement(f"wave_{index}_{kind}_{slot}", kind, -8, 2)
                    for slot, kind in enumerate(enemy_types, start=1)
                ],
                "collectibles": [],
            }
        )
    return {
        "plan_version": "2.0.0",
        "genre": "TowerDefense",
        "player_spawn": _placement("command_center", "command_center", 0, 0),
        "goal": _placement("base", "base", 8, 0),
        "zones": zones,
        "safe_start_seconds": 10.0,
        "camera_orthographic_size": 6.0,
        "max_horizontal_gap": 0.0,
        "max_step_up": 0.0,
        "minimum_landing_width": 0.0,
    }


def _survivor_level_plan(game_spec: GameSpec) -> LevelPlan:
    mechanics = list(dict.fromkeys(game_spec["mechanics"])) or ["top_down_movement"]
    phases = [
        ("tutorial_1", "초기 생존", "tutorial", 1, -12.0, -4.0, "이동과 자동 공격을 확인"),
        ("challenge_2", "군집 격화", "challenge", 2, -4.0, 4.0, "경험치를 모아 특전을 선택"),
        ("mastery_3", "보스 출현", "mastery", 3, 4.0, 12.0, "강화된 무리 속에서 보스를 처치"),
    ]
    zones: list[LevelZone] = []
    for zone_id, title, purpose, difficulty, start_x, end_x, challenge in phases:
        zones.append(
            {
                "zone_id": zone_id,
                "title": title,
                "purpose": purpose,  # type: ignore[typeddict-item]
                "challenge": challenge,
                "reward": "다음 생존 단계와 강화 선택 해금" if difficulty < 3 else "승리",
                "difficulty": difficulty,
                "required_mechanics": mechanics,
                "start_x": start_x,
                "end_x": end_x,
                "checkpoint": None,
                "platforms": [],
                "hazards": [
                    _placement(
                        f"pressure_{difficulty}", "arena_pressure_zone", end_x - 1, difficulty - 2
                    )
                ],
                "enemies": [
                    _placement(
                        f"enemy_phase_{difficulty}",
                        "survival_boss"
                        if difficulty == 3
                        else ("swarm_enemy" if difficulty == 1 else "armored_enemy"),
                        end_x - 2,
                        2 - difficulty,
                    )
                ],
                "collectibles": [
                    _placement(f"xp_phase_{difficulty}", "experience_gem", end_x - 3, 0)
                ],
            }
        )
    return {
        "plan_version": "2.0.0",
        "genre": "SurvivorLike",
        "player_spawn": _placement("player_spawn", "player", 0, 0),
        "goal": _placement("boss_victory", "survival_boss", 10, 0),
        "zones": zones,
        "safe_start_seconds": 4.0,
        "camera_orthographic_size": 7.0,
        "max_horizontal_gap": 0.0,
        "max_step_up": 0.0,
        "minimum_landing_width": 0.0,
    }


def _balance_plan(game_spec: GameSpec, intent: str) -> BalancePlan:
    if game_spec["genre"] == "Platformer" and compact_platformer_requested(intent):
        return {
            "plan_version": "2.0.0",
            "stats": [
                {
                    "stat_id": "move_speed",
                    "initial": 7,
                    "minimum": 4,
                    "maximum": 12,
                    "unit": "units/s",
                },
                {
                    "stat_id": "jump_height",
                    "initial": 2.4,
                    "minimum": 1.8,
                    "maximum": 3.5,
                    "unit": "units",
                },
            ],
            "formulas": ["jump range follows move speed and jump height"],
            "difficulty_curve": ["one short route with two reachable gaps"],
            "reward_costs": ["goal: reach the final platform"],
        }
    if game_spec["genre"] == "TowerDefense":
        return {
            "plan_version": "2.0.0",
            "stats": [
                {
                    "stat_id": "base_health",
                    "initial": 20,
                    "minimum": 1,
                    "maximum": 100,
                    "unit": "hp",
                },
                {"stat_id": "gold", "initial": 120, "minimum": 0, "maximum": 9999, "unit": "gold"},
                {
                    "stat_id": "tower_damage",
                    "initial": 12,
                    "minimum": 1,
                    "maximum": 100,
                    "unit": "hp",
                },
                {
                    "stat_id": "tower_range",
                    "initial": 4,
                    "minimum": 1,
                    "maximum": 12,
                    "unit": "world units",
                },
            ],
            "formulas": [
                "gold_after_build = gold_before_build - tower_cost",
                "gold_after_kill = gold_before_kill + enemy_reward",
                "cannon impact damages every enemy within splash_radius",
                "base_health_after_leak = max(0, base_health - enemy_base_damage)",
            ],
            "difficulty_curve": [
                "wave 1: basic infantry and preparation",
                "wave 2: faster enemies test placement coverage",
                "wave 3: armored enemies test sustained damage",
                "wave 4: ranged enemies threaten static defenses",
                "wave 5: boss combines earlier pressures",
            ],
            "reward_costs": [
                "basic tower: 40 gold",
                "rapid tower: 55 gold",
                "cannon tower: 75 gold",
                "upgrades require earned gold",
            ],
        }
    if game_spec["genre"] == "SurvivorLike":
        return {
            "plan_version": "2.0.0",
            "stats": _survivor_stats(),
            "formulas": [
                "accepted_damage = max(1, contact_damage - defense)",
                "experience_to_next_level = 5 + 3 * (level - 1)",
                "enemy_health = base_health * (1 + 0.12 * elapsed_minutes)",
            ],
            "difficulty_curve": [
                "0-60 seconds: sparse swarm enemies and safe movement space",
                "60-180 seconds: faster spawns plus armored enemies",
                "after 180 seconds: boss appears while regular waves continue",
            ],
            "reward_costs": [
                "level up: reach the experience threshold",
                "victory: defeat the timed boss before health reaches zero",
            ],
        }
    return {
        "plan_version": "2.0.0",
        "stats": [
            {"stat_id": "player_health", "initial": 3, "minimum": 1, "maximum": 8, "unit": "hit"},
            {"stat_id": "move_speed", "initial": 7, "minimum": 4, "maximum": 12, "unit": "units/s"},
            {
                "stat_id": "jump_height",
                "initial": 2.4,
                "minimum": 1.8,
                "maximum": 3.5,
                "unit": "units",
            },
            {"stat_id": "enemy_damage", "initial": 1, "minimum": 1, "maximum": 3, "unit": "hit"},
            {
                "stat_id": "checkpoint_spacing",
                "initial": 12,
                "minimum": 8,
                "maximum": 18,
                "unit": "units",
            },
        ],
        "formulas": ["damage = max(1, attack - defense)", "score = collectibles * 100"],
        "difficulty_curve": [
            "zone 1: movement only",
            "zone 2: one hazard family plus enemies",
            "zone 3: combined hazards with shorter recovery windows",
        ],
        "reward_costs": ["checkpoint: complete previous challenge", "goal: reach final platform"],
    }


def _survivor_stats() -> list[StatTuning]:
    return [
        {"stat_id": "player_health", "initial": 100, "minimum": 1, "maximum": 250, "unit": "hp"},
        {"stat_id": "move_speed", "initial": 5, "minimum": 2, "maximum": 10, "unit": "units/s"},
        {"stat_id": "weapon_damage", "initial": 2, "minimum": 1, "maximum": 30, "unit": "hp"},
        {"stat_id": "contact_damage", "initial": 10, "minimum": 1, "maximum": 40, "unit": "hp"},
        {
            "stat_id": "damage_interval",
            "initial": 0.75,
            "minimum": 0.2,
            "maximum": 2,
            "unit": "seconds",
        },
        {
            "stat_id": "spawn_interval",
            "initial": 1.2,
            "minimum": 0.15,
            "maximum": 3,
            "unit": "seconds",
        },
    ]


def _validation_plan(game_spec: GameSpec, level_plan: LevelPlan, intent: str) -> ValidationPlan:
    if level_plan["genre"] == "SurvivorLike":
        return {
            "plan_version": "2.0.0",
            "scenarios": [
                {
                    "scenario_id": "survivor_spawn_chase_attack_progression",
                    "title": "적 생성부터 성장·보스·승패까지 생존 루프",
                    "steps": [
                        "spawn player with positive health",
                        "spawn enemy outside camera and chase player",
                        "deal contact damage with an interval",
                        "defeat enemy and drop a collectable experience gem",
                        "collect enough gems and choose one of three upgrades",
                        "spawn and defeat boss at the survival threshold",
                    ],
                    "assertions": [
                        "health HUD reflects damage without immediate game over",
                        "requested attack delivery damages enemies",
                        "experience changes only after collecting a dropped gem",
                        "level-up choice pauses and resumes play",
                        "boss defeat enters victory state",
                    ],
                }
            ],
            "rules": [
                {
                    "rule_id": "initial-state-viable",
                    "description": "체력은 양수이고 첫 프레임에 패배하지 않음",
                    "required": True,
                },
                {
                    "rule_id": "spawn-safe-window",
                    "description": "초기 안전 시간 동안 적이 즉시 접촉하지 않음",
                    "required": True,
                },
                {
                    "rule_id": "combat-loop-connected",
                    "description": "공격·처치·드롭·수집·성장 순서가 실제 객체로 연결됨",
                    "required": True,
                },
                {
                    "rule_id": "hud-state-bound",
                    "description": "체력·경험치·레벨·시간이 실제 런타임 상태와 일치",
                    "required": True,
                },
                {
                    "rule_id": "boss-flow-reachable",
                    "description": "보스 출현과 처치 후 승리 상태가 도달 가능",
                    "required": True,
                },
            ],
            "required_scene_objects": ["Player", "GameHud", "EnemySpawnSystem"],
            "required_feature_bindings": list(game_spec["mechanics"]),
        }
    if level_plan["genre"] == "TowerDefense":
        return {
            "plan_version": "2.0.0",
            "scenarios": [
                {
                    "scenario_id": "tower_build_and_spend",
                    "title": "건설 지점에서 타워 건설",
                    "steps": [
                        "spawn with positive base health and currency",
                        "select build point",
                        "build tower",
                    ],
                    "assertions": [
                        "tower is created",
                        "currency decreases by build cost",
                        "HUD reflects currency",
                    ],
                },
                {
                    "scenario_id": "tower_spawn_and_path",
                    "title": "적 생성과 경로 이동",
                    "steps": ["start a wave", "spawn an enemy", "wait for waypoint movement"],
                    "assertions": [
                        "enemy follows the authored path",
                        "enemy remains a valid target",
                    ],
                },
                {
                    "scenario_id": "tower_kill_reward",
                    "title": "타워 공격과 처치 보상",
                    "steps": [
                        "bring an enemy into tower range",
                        "wait for tower damage",
                        "defeat enemy",
                    ],
                    "assertions": [
                        "enemy health decreases",
                        "enemy is removed once",
                        "currency reward is granted",
                    ],
                },
            ],
            "rules": [
                {
                    "rule_id": "initial-state-viable",
                    "description": "기지 체력과 골드가 유효한 양수 값으로 초기화되고 즉시 패배하지 않음",
                    "required": True,
                },
                {
                    "rule_id": "tower-loop-connected",
                    "description": "건설·경로·공격·처치·보상 흐름이 실제 객체로 연결됨",
                    "required": True,
                },
                {
                    "rule_id": "hud-state-bound",
                    "description": "골드·기지 체력·웨이브 상태가 실제 런타임 상태와 일치",
                    "required": True,
                },
                {
                    "rule_id": "victory-and-defeat-reachable",
                    "description": "모든 웨이브 방어 승리와 기지 체력 0 패배가 도달 가능",
                    "required": True,
                },
            ],
            "required_scene_objects": ["Base", "GameHud", "BuildPoint", "WaveSpawner"],
            "required_feature_bindings": list(game_spec["mechanics"]),
        }
    compact = level_plan["genre"] == "Platformer" and compact_platformer_requested(intent)
    scenarios = [
        {
            "scenario_id": "start_to_goal",
            "title": "시작부터 클리어까지 진행",
            "steps": ["spawn player", "traverse zones in order", "touch stage goal"],
            "assertions": ["no blocking overlap", "all zones reachable", "clear state entered"],
        },
        {
            "scenario_id": "checkpoint_recovery",
            "title": "낙사 후 시작점 복귀" if compact else "체크포인트 복구",
            "steps": (
                ["fall below stage", "respawn at stage start"]
                if compact
                else [
                    "activate checkpoint",
                    "take lethal damage"
                    if checkpoint_respawn_requested(intent)
                    else "fall below stage",
                    "respawn",
                ]
            ),
            "assertions": (
                ["respawn at stage start", "player control restored"]
                if compact
                else ["respawn at latest checkpoint", "player control restored"]
            ),
        },
        {
            "scenario_id": "feature_binding",
            "title": "요청 기능 연결",
            "steps": ["load scene", "bind selected modules", "exercise requested input"],
            "assertions": ["module bound", "player state changes", "feedback is visible"],
        },
    ]
    required_objects = ["Player", "StageGoal"]
    if level_plan["genre"] == "Platformer":
        required_objects += [f"Zone_{zone['zone_id']}" for zone in level_plan["zones"]]
    return {
        "plan_version": "2.0.0",
        "scenarios": scenarios,
        "rules": [
            {
                "rule_id": "initial-state-viable",
                "description": "첫 플레이 프레임에 체력·자원·입력이 유효하고 패배 상태가 아님",
                "required": True,
            },
            {
                "rule_id": "spawn-safe-window",
                "description": "초기 스폰 지점에 즉시 치명적인 적·함정·충돌이 없음",
                "required": True,
            },
            {
                "rule_id": "level-route-reachable",
                "description": "모든 필수 발판 간격과 높이가 플레이어 이동 한계 이내",
                "required": True,
            },
            {
                "rule_id": "scene-content-bound",
                "description": (
                    "요청한 고정 발판과 출구가 씬에 배치됨"
                    if compact
                    else "설계된 적·함정·보상·체크포인트가 씬에 배치됨"
                ),
                "required": True,
            },
            {
                "rule_id": "requested-feature-connected",
                "description": "요청 기능 모듈이 플레이어 또는 UI에 바인딩됨",
                "required": True,
            },
        ],
        "required_scene_objects": required_objects,
        "required_feature_bindings": list(game_spec["mechanics"]),
    }


def _validate_platformer_route(
    level: LevelPlan, target_minutes: int, *, compact: bool = False
) -> None:
    mechanics = {mechanic for zone in level["zones"] for mechanic in zone["required_mechanics"]}
    if not mechanics:
        raise ValueError("Platformer zones must require progression mechanics")
    if not set(level["zones"][-1]["required_mechanics"]).issuperset(mechanics):
        raise ValueError("Mastery zone must combine all introduced mechanics")

    platforms = [platform for zone in level["zones"] for platform in zone["platforms"]]
    if len(platforms) < (2 if compact else max(10, target_minutes * 6)):
        raise ValueError("Platformer route is too short for the planned playtime")
    ordered_zones = sorted(level["zones"], key=lambda item: item["start_x"])
    if ordered_zones != level["zones"]:
        raise ValueError("Platformer zones must be ordered from left to right")
    for zone in level["zones"]:
        if zone["start_x"] >= zone["end_x"]:
            raise ValueError(f"Zone {zone['zone_id']} has an invalid horizontal range")
        placements = [
            *zone["hazards"],
            *zone["enemies"],
            *zone["collectibles"],
        ]
        if zone["checkpoint"] is not None:
            placements.append(zone["checkpoint"])
        for item in [*zone["platforms"], *placements]:
            if not zone["start_x"] - 1 <= item["x"] <= zone["end_x"] + 1:
                raise ValueError(
                    f"{item.get('placement_id', item.get('platform_id'))} is outside "
                    f"zone {zone['zone_id']}"
                )

    ordered = sorted(platforms, key=lambda item: item["x"])
    for current in ordered:
        if current["width"] < level["minimum_landing_width"]:
            raise ValueError(f"Platform {current['platform_id']} is too narrow")
    for previous, current in pairwise(ordered):
        gap = current["x"] - current["width"] / 2 - (previous["x"] + previous["width"] / 2)
        if gap > level["max_horizontal_gap"]:
            raise ValueError(f"Route gap before {current['platform_id']} is too wide")
        if current["y"] - previous["y"] > level["max_step_up"]:
            raise ValueError(f"Route step before {current['platform_id']} is too high")

    # Zone bounds are not reachability evidence. A collectible can sit within its zone
    # while all platforms end several metres before it, making the advertised count false.
    reachable_points = [level["player_spawn"], level["goal"]]
    for zone in level["zones"]:
        reachable_points.extend(zone["collectibles"])
        if zone["checkpoint"] is not None:
            reachable_points.append(zone["checkpoint"])
    for point in reachable_points:
        supported = any(
            platform["x"] - platform["width"] / 2 - level["max_horizontal_gap"]
            <= point["x"]
            <= platform["x"] + platform["width"] / 2 + level["max_horizontal_gap"]
            and platform["y"] - 0.5 <= point["y"] <= platform["y"] + level["max_step_up"] + 1.5
            for platform in ordered
        )
        if not supported:
            raise ValueError(
                f"{point['placement_id']} is unreachable from the planned platform route"
            )


def _count_placements(level: LevelPlan, collection: str, archetype: str) -> int:
    return sum(
        1
        for zone in level["zones"]
        for placement in zone[collection]  # type: ignore[literal-required]
        if placement["archetype"] == archetype
    )
