"""Assemble the MainFlowChart LangGraph without embedding Node implementations."""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from mainflow.contracts import WorkflowState
from mainflow.nodes.optional_generation import (
    compile_without_feature_checks,
    skip_image_generation,
    skip_image_validation,
    skip_sound_generation,
    skip_sound_validation,
)
from mainflow.nodes import (
    analysis_node,
    apply_assets_to_game_node,
    design_game_logic_node,
    final_validation_node,
    game_quality_validator_node,
    generate_image_node,
    generate_sound_node,
    logic_analysis_node,
    parse_input_node,
    user_input_node,
    validate_game_node,
    validate_image_node,
    validate_sound_node,
    visual_validation_node,
)
from MCP import bind_mcp_tools


def build_graph():
    """Register workflow Nodes and preserve the authoritative Edge topology."""
    graph = StateGraph(WorkflowState)

    def add_node(name, node):
        graph.add_node(name, bind_mcp_tools(name, node))

    # Nodes
    add_node("user_input", user_input_node)
    add_node("parse_input", parse_input_node)

    add_node("analysis", analysis_node)
    add_node("logic_analysis", logic_analysis_node)

    add_node("generate_image", generate_image_node)
    add_node("design_game_logic", design_game_logic_node)
    add_node("generate_sound", generate_sound_node)

    add_node("validate_game", validate_game_node)

    add_node("validate_image", validate_image_node)
    add_node("validate_sound", validate_sound_node)

    add_node(
        "apply_assets_to_game",
        apply_assets_to_game_node,
    )

    add_node(
        "visual_validation",
        visual_validation_node,
    )
    add_node(
        "final_validation",
        final_validation_node,
    )
    add_node("game_quality_validator", game_quality_validator_node)

    # --------------------------------------------------------
    # Flow
    # --------------------------------------------------------
    graph.add_edge(START, "user_input")
    graph.add_edge("user_input", "parse_input")

    # Parse the one-sentence condition before the parallel generation branches.
    graph.add_edge("parse_input", "analysis")
    graph.add_edge("analysis", "logic_analysis")

    # 1. Design the Unity project and its explicit image/sound request JSON first.
    graph.add_edge(
        "logic_analysis",
        "design_game_logic",
    )

    # 2. The implementation returns before Unity validation. Complete the game gate
    # before spending external image/sound API calls.
    graph.add_edge(
        "design_game_logic",
        "validate_game",
    )
    graph.add_edge("validate_game", "generate_image")
    graph.add_edge("validate_game", "generate_sound")
    # Asset criteria are static and no longer wait for game validation.
    graph.add_edge("generate_image", "validate_image")
    graph.add_edge("generate_sound", "validate_sound")

    # 5. Do not mutate the Unity project while the draft Unity validator is running.
    graph.add_edge(
        [
            "validate_image",
            "validate_sound",
        ],
        "apply_assets_to_game",
    )

    # 6. Optional screenshot/VLM review may repair the generated project.
    graph.add_edge(
        "apply_assets_to_game",
        "visual_validation",
    )

    # 7. Final validation packages the post-visual-repair project.
    graph.add_edge(
        "visual_validation",
        "final_validation",
    )

    graph.add_edge("final_validation", "game_quality_validator")
    graph.add_edge("game_quality_validator", END)

    return graph.compile()


def build_game_test_graph():
    """Build the asset-free game test route without changing production edges.

    The route composes the Unity modules, runs compilation and feature checklist
    validation, then performs the visual checklist. Image/sound generation,
    validation, and application nodes are deliberately absent.
    """

    graph = StateGraph(WorkflowState)

    def add_node(name, node):
        graph.add_node(name, bind_mcp_tools(name, node))

    add_node("user_input", user_input_node)
    add_node("parse_input", parse_input_node)
    add_node("analysis", analysis_node)
    add_node("logic_analysis", logic_analysis_node)
    add_node("design_game_logic", design_game_logic_node)
    add_node("validate_game", validate_game_node)
    add_node("visual_validation", visual_validation_node)

    graph.add_edge(START, "user_input")
    graph.add_edge("user_input", "parse_input")
    graph.add_edge("parse_input", "analysis")
    graph.add_edge("analysis", "logic_analysis")
    graph.add_edge("logic_analysis", "design_game_logic")
    graph.add_edge("design_game_logic", "validate_game")
    graph.add_edge("validate_game", "visual_validation")
    graph.add_edge("visual_validation", END)

    return graph.compile()


def build_fast_track_graph():
    """Generate from approved features/checklists without Unity gameplay validators."""
    graph = StateGraph(WorkflowState)

    def add_node(name, node):
        graph.add_node(name, bind_mcp_tools(name, node))

    for name, node in (
        ("user_input", user_input_node),
        ("parse_input", parse_input_node),
        ("analysis", analysis_node),
        ("logic_analysis", logic_analysis_node),
        ("design_game_logic", design_game_logic_node),
        ("generate_image", generate_image_node),
        ("generate_sound", generate_sound_node),
        ("validate_image", validate_image_node),
        ("validate_sound", validate_sound_node),
        ("apply_assets_to_game", apply_assets_to_game_node),
    ):
        add_node(name, node)

    graph.add_edge(START, "user_input")
    graph.add_edge("user_input", "parse_input")
    graph.add_edge("parse_input", "analysis")
    graph.add_edge("analysis", "logic_analysis")
    graph.add_edge("logic_analysis", "design_game_logic")
    graph.add_edge("design_game_logic", "generate_image")
    graph.add_edge("design_game_logic", "generate_sound")
    graph.add_edge("generate_image", "validate_image")
    graph.add_edge("generate_sound", "validate_sound")
    graph.add_edge(["validate_image", "validate_sound"], "apply_assets_to_game")
    graph.add_edge("apply_assets_to_game", END)
    return graph.compile()


def build_configurable_graph(*, image: bool, sound: bool, feature_validation: bool):
    """Keep the normal stages while allowing each asset and feature gate to be omitted."""
    graph = StateGraph(WorkflowState)

    def add_node(name, node):
        graph.add_node(name, bind_mcp_tools(name, node))

    for name, node in (
        ("user_input", user_input_node),
        ("parse_input", parse_input_node),
        ("analysis", analysis_node),
        ("logic_analysis", logic_analysis_node),
        ("design_game_logic", design_game_logic_node),
        (
            "validate_game",
            validate_game_node if feature_validation else compile_without_feature_checks,
        ),
        ("generate_image", generate_image_node if image else skip_image_generation),
        ("generate_sound", generate_sound_node if sound else skip_sound_generation),
        ("validate_image", validate_image_node if image else skip_image_validation),
        ("validate_sound", validate_sound_node if sound else skip_sound_validation),
        ("apply_assets_to_game", apply_assets_to_game_node),
        ("visual_validation", visual_validation_node),
    ):
        add_node(name, node)

    graph.add_edge(START, "user_input")
    graph.add_edge("user_input", "parse_input")
    graph.add_edge("parse_input", "analysis")
    graph.add_edge("analysis", "logic_analysis")
    graph.add_edge("logic_analysis", "design_game_logic")
    graph.add_edge("design_game_logic", "validate_game")
    graph.add_edge("validate_game", "generate_image")
    graph.add_edge("validate_game", "generate_sound")
    graph.add_edge("generate_image", "validate_image")
    graph.add_edge("generate_sound", "validate_sound")
    graph.add_edge(["validate_image", "validate_sound"], "apply_assets_to_game")
    graph.add_edge("apply_assets_to_game", "visual_validation")
    if image and sound and feature_validation:
        add_node("final_validation", final_validation_node)
        add_node("game_quality_validator", game_quality_validator_node)
        graph.add_edge("visual_validation", "final_validation")
        graph.add_edge("final_validation", "game_quality_validator")
        graph.add_edge("game_quality_validator", END)
    else:
        graph.add_edge("visual_validation", END)
    return graph.compile()


if __name__ == "__main__":
    app = build_graph()

    print("\n=== Game Agent Flow 시작 ===\n")

    final_state = app.invoke({})

    print("\n=== Game Agent Flow 종료 ===")
    print("최종 State:")
    print(final_state)

    # app = build_graph()
    # png_data = app.get_graph().draw_mermaid_png()
    # with open("docs/assets/langgraph_flow.png", "wb") as file:
    #     file.write(png_data)
