"""Describe the art style of a user-attached reference image for asset generation.

When a reference image is attached, its art style takes priority over the selected
image style. One vision request turns the image into a short, reusable style brief
(rendering, palette, line work, shading, pixel art or not) that every generated asset
prompt shares, so all assets match each other and backends that cannot receive the
image (the local image server) still follow the style. Pixel art references also turn
on the pixel art post-processing and Unity's point filtering.

The analysis is best effort: without ``OPENAI_API_KEY`` or when the request fails the
caller falls back to the selected image style, as before this feature.

Every analysis request is appended to the project's API usage ledger
``validation/api_usage/openai_reference_style.jsonl`` (status and token usage, never the
image or prompt), separately from ``openai_image.jsonl`` because it is billed at text
model rates, so experiment reports count its requests, tokens and cost.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from mainflow.contracts import ImageStyle

REFERENCE_STYLE_NODE = "reference_style"
USAGE_PROVIDER = "openai_reference_style"
UsageRecorder = Callable[[dict[str, Any]], None]

REFERENCE_STYLE_PROMPT = (
    "You are an art director preparing a style guide for a 2D game. Look at the attached "
    "reference image and describe ONLY its art style so that new, different game assets "
    "(characters, enemies, items, ground tiles, backgrounds) can be drawn to match it. "
    "Cover the rendering technique, line work, shading and lighting, level of detail, "
    "texture and the overall color palette. Do not describe the subject, characters, "
    "objects, composition or scene of the image, and do not name any artist, game, studio "
    "or franchise. Set pixel_art to true only if the image is clearly pixel art with "
    "visible square pixels. List the 4 to 8 most characteristic colors as #RRGGBB hex codes."
)

REFERENCE_STYLE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["style_description", "pixel_art", "palette"],
    "properties": {
        "style_description": {"type": "string"},
        "pixel_art": {"type": "boolean"},
        "palette": {"type": "array", "items": {"type": "string"}},
    },
}

_HEX_COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")
_MAX_DESCRIPTION_CHARACTERS = 600
_MAX_PALETTE_COLORS = 8


class VisionJsonClient(Protocol):
    def generate_json(
        self,
        prompt: str,
        schema: Mapping[str, Any],
        *,
        images: Sequence[tuple[bytes, str]] = (),
        on_usage: Callable[[Mapping[str, Any]], None] | None = None,
    ) -> Mapping[str, Any]: ...


@dataclass(frozen=True)
class ReferenceStyle:
    """Art style brief extracted from a reference image."""

    description: str
    pixel_art: bool
    palette: tuple[str, ...]

    @property
    def image_style(self) -> ImageStyle:
        """Post-processing and Unity import style that matches the reference."""

        return "Pixel Art" if self.pixel_art else "Custom"

    @property
    def prompt(self) -> str:
        """Text used as the "Art style" of every asset prompt."""

        parts = [self.description.rstrip(". ")]
        if self.pixel_art:
            parts.append("pixel art with crisp square pixels and a limited palette")
        if self.palette:
            parts.append("palette " + ", ".join(self.palette))
        return "; ".join(parts)

    def to_json(self) -> dict[str, Any]:
        return {
            "style_description": self.description,
            "pixel_art": self.pixel_art,
            "palette": list(self.palette),
            "image_style": self.image_style,
            "prompt": self.prompt,
        }


def parse_reference_style(payload: Mapping[str, Any]) -> ReferenceStyle:
    """Validate and normalize the model's answer."""

    description = " ".join(str(payload.get("style_description", "")).split())
    if not description:
        raise ValueError("reference style analysis returned an empty description")
    colors = [
        color.strip().upper()
        for color in payload.get("palette", [])
        if isinstance(color, str) and _HEX_COLOR.match(color.strip())
    ]
    palette = tuple(dict.fromkeys(colors))[:_MAX_PALETTE_COLORS]
    return ReferenceStyle(
        description=description[:_MAX_DESCRIPTION_CHARACTERS],
        pixel_art=bool(payload.get("pixel_art", False)),
        palette=palette,
    )


def normalize_usage(usage: Mapping[str, Any]) -> dict[str, int]:
    """Flatten a Responses API ``usage`` object into the ledger's token fields."""

    input_details = usage.get("input_tokens_details") or {}
    output_details = usage.get("output_tokens_details") or {}
    fields = {
        "input_tokens": usage.get("input_tokens"),
        "cached_input_tokens": input_details.get("cached_tokens", 0),
        "output_tokens": usage.get("output_tokens"),
        "reasoning_output_tokens": output_details.get("reasoning_tokens", 0),
        "total_tokens": usage.get("total_tokens"),
    }
    return {
        name: value
        for name, value in fields.items()
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0
    }


def analyze_reference_style(
    content: bytes,
    media_type: str,
    client: VisionJsonClient | None = None,
    usage_recorder: UsageRecorder | None = None,
) -> ReferenceStyle:
    """Ask a vision model for the reference image's art style.

    ``usage_recorder`` receives one ledger event per request, also when it fails.
    """

    if client is None:
        from game_pipeline.gemini_feature_generator import OpenAIJsonClient

        client = OpenAIJsonClient.from_environment(node_name=REFERENCE_STYLE_NODE)
    reported: dict[str, Any] = {}
    event: dict[str, Any] = {
        "provider": USAGE_PROVIDER,
        "endpoint": "responses",
        "model": str(getattr(client, "model", "")),
    }

    def finish(status: str, **extra: Any) -> None:
        if usage_recorder is None:
            return
        usage = normalize_usage(reported) if reported else {}
        event.update(
            status=status,
            usage_status="reported" if "total_tokens" in usage else "unknown",
            **({"usage": usage} if usage else {}),
            **extra,
        )
        usage_recorder(event)

    try:
        response = client.generate_json(
            REFERENCE_STYLE_PROMPT,
            REFERENCE_STYLE_SCHEMA,
            images=((content, media_type),),
            on_usage=reported.update,
        )
    except Exception as error:
        finish("error", error_type=type(error).__name__)
        raise
    finish("success")
    return parse_reference_style(response)


def reference_style_analysis_available() -> bool:
    return bool(os.environ.get("OPENAI_API_KEY", "").strip())
