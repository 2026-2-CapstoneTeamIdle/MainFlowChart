from game_pipeline.requirement_traceability import requirement_traceability


def test_user_feature_requires_plan_agent_input_and_game_criterion() -> None:
    feature = {
        "feature_id": "user-feature-01",
        "name": "회전 발판",
        "description": "회전 발판으로 이동",
        "source_text": "회전 발판을 건너간다",
        "origin": "user",
    }
    logic = {
        "features": [feature],
        "criteria": [
            {
                "criterion_id": "logic-user-feature-01",
                "target": "game",
                "required": True,
                "description": "회전 발판을 건넌다",
            }
        ],
    }
    design = {
        "game_spec": {"features": [{"feature_id": "user_feature_01"}]},
        "agent_harness_feature_requirements": [{"feature_id": "user_feature_01"}],
    }
    assert requirement_traceability(logic, design, agent_harness=True)["status"] == "passed"
    design["agent_harness_feature_requirements"] = []
    report = requirement_traceability(logic, design, agent_harness=True)
    assert report["status"] == "failed"
    assert report["missing_feature_ids"] == ["user-feature-01"]
