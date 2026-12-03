"""Keep generated feature descriptions readable in the Korean Web UI."""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Mapping
from typing import Any

from game_pipeline.gemini_feature_generator import StructuredJsonClient

_HANGUL_RANGES = (
    (0x1100, 0x11FF),
    (0x3130, 0x318F),
    (0xA960, 0xA97F),
    (0xAC00, 0xD7AF),
    (0xD7B0, 0xD7FF),
)


def contains_unexpected_script(value: str) -> bool:
    """Accept Korean and English letters while rejecting other generated scripts."""
    return any(
        character.isalpha()
        and not character.isascii()
        and not any(start <= ord(character) <= end for start, end in _HANGUL_RANGES)
        for character in value
    )


def text_fingerprint(value: str) -> str:
    """Normalize punctuation without discarding non-Latin text."""
    return "".join(
        character
        for character in unicodedata.normalize("NFKC", value).casefold()
        if character.isalnum()
    )


def repair_generated_feature_language(
    client: StructuredJsonClient,
    response: Mapping[str, Any],
    schema: Mapping[str, Any],
    *,
    fields: frozenset[str],
) -> Mapping[str, Any]:
    """Retry one response in Korean before accepting model-authored prose."""
    if not _has_foreign_prose(response, fields):
        return response
    repaired = client.generate_json(
        "The previous JSON contains non-Korean, non-English text in user-facing fields. "
        "Return the same JSON schema with ALL user-facing prose translated into natural "
        "Korean. Preserve feature count, meaning, numeric rules, IDs, enum values, "
        "target_mechanics, source_text quotations, and English technical terms. "
        "Do not add or remove gameplay requirements. Return JSON only.\n"
        f"PREVIOUS_JSON={json.dumps(response, ensure_ascii=False, separators=(',', ':'))}",
        schema,
    )
    if _has_foreign_prose(repaired, fields):
        raise ValueError("Generated feature prose still contains non-Korean text")
    return repaired


def _has_foreign_prose(value: object, fields: frozenset[str]) -> bool:
    if not isinstance(value, Mapping):
        return False
    for key, child in value.items():
        if key in fields and _contains_foreign_text(child):
            return True
        if isinstance(child, Mapping) and _has_foreign_prose(child, fields):
            return True
        if isinstance(child, list) and any(
            isinstance(item, Mapping) and _has_foreign_prose(item, fields) for item in child
        ):
            return True
    return False


def _contains_foreign_text(value: object) -> bool:
    if isinstance(value, str):
        return contains_unexpected_script(value)
    if isinstance(value, Mapping):
        return any(_contains_foreign_text(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_foreign_text(item) for item in value)
    return False
