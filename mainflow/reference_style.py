"""Describe the art style of a user-attached reference image for asset generation.

When a reference image is attached, its art style takes priority over the selected
image style. One vision request turns the image into a short, reusable style brief
(rendering, palette, line work, shading, pixel art or not) that every generated asset
prompt shares, so all assets match each other and backends that cannot receive the
image (the local image server) still follow the style. Pixel art references also turn
on the pixel art post-processing and Unity's point filtering.

The analysis is best effort: without ``OPENAI_API_KEY`` or when the request fails the
caller falls back to the selected image style, as before this feature.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from mainflow.contracts import ImageStyle

REFERENCE_STYLE_NODE = "reference_style"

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


def analyze_reference_style(
    content: bytes,
    media_type: str,
    client: VisionJsonClient | None = None,
) -> ReferenceStyle:
    """Ask a vision model for the reference image's art style."""

    if client is None:
        from game_pipeline.gemini_feature_generator import OpenAIJsonClient

        client = OpenAIJsonClient.from_environment(node_name=REFERENCE_STYLE_NODE)
    response = client.generate_json(
        REFERENCE_STYLE_PROMPT,
        REFERENCE_STYLE_SCHEMA,
        images=((content, media_type),),
    )
    return parse_reference_style(response)


def reference_style_analysis_available() -> bool:
    return bool(os.environ.get("OPENAI_API_KEY", "").strip())
