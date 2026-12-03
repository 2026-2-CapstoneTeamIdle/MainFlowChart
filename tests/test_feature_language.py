from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

from game_pipeline.feature_language import (
    contains_unexpected_script,
    repair_generated_feature_language,
    text_fingerprint,
)


class SequenceClient:
    def __init__(self, responses: list[Mapping[str, Any]]) -> None:
        self.responses = responses
        self.prompts: list[str] = []

    def generate_json(self, prompt: str, schema: Mapping[str, Any]) -> Mapping[str, Any]:
        self.prompts.append(prompt)
        return self.responses.pop(0)


def test_language_detection_preserves_korean_and_english_terms() -> None:
    assert not contains_unexpected_script("플레이어 HP가 감소한다")
    assert contains_unexpected_script("敵人生命减少")
    assert contains_unexpected_script("プレイヤーが移動する")
    assert contains_unexpected_script("Игрок движется")


def test_fingerprint_keeps_distinct_han_and_kana_text() -> None:
    assert text_fingerprint("敵人受擊") != text_fingerprint("敵人死亡")
    assert text_fingerprint("ジャンプ") != text_fingerprint("ダッシュ")


def test_nested_checklist_prose_is_repaired_without_changing_identifiers() -> None:
    original = {
        "features": [
            {
                "name": "적 피격",
                "checklist": {"steps": ["点击敌人"]},
                "target_mechanics": ["health_damage"],
            }
        ]
    }
    repaired = {
        "features": [
            {
                "name": "적 피격",
                "checklist": {"steps": ["적을 클릭한다"]},
                "target_mechanics": ["health_damage"],
            }
        ]
    }
    client = SequenceClient([repaired])
    result = repair_generated_feature_language(
        client,
        original,
        {},
        fields=frozenset({"name", "checklist"}),
    )
    assert result == repaired
    assert len(client.prompts) == 1
    assert "PREVIOUS_JSON=" in client.prompts[0]


def test_persistent_foreign_prose_is_not_published() -> None:
    response = {"features": [{"name": "敵人死亡"}]}
    with pytest.raises(ValueError, match="non-Korean"):
        repair_generated_feature_language(
            SequenceClient([response]),
            response,
            {},
            fields=frozenset({"name"}),
        )
