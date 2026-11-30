from __future__ import annotations

import base64
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from unittest.mock import MagicMock

from PIL import Image

from game_pipeline.gemini_feature_generator import OpenAIJsonClient
from game_pipeline.unity_asset_applicator import UnityAssetApplicator
from mainflow.ArtifactManager import ArtifactManager
from mainflow.image_backends import REFERENCE_USAGE_PROMPT, OpenAIImageGenerator
from mainflow.image_generation import (
    STYLE_PROMPTS,
    ImageRequest,
    ReferenceImage,
    build_prompt,
    plan_assets,
)
from mainflow.nodes import generate_image_node
from mainflow.reference_style import (
    REFERENCE_STYLE_SCHEMA,
    ReferenceStyle,
    analyze_reference_style,
    parse_reference_style,
)
from tests.image_fixtures import image_asset_request, write_image_inputs
from tests.test_image_backends import FakeImagesClient

PIXEL_STYLE = ReferenceStyle(
    description="chunky 16-bit pixel art with dark outlines and soft dithering",
    pixel_art=True,
    palette=("#1A1C2C", "#5D275D"),
)
PAINTED_STYLE = ReferenceStyle(
    description="soft watercolor painting with loose ink lines",
    pixel_art=False,
    palette=(),
)


def _png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), (200, 100, 50)).save(buffer, format="PNG")
    return buffer.getvalue()


class ReferenceStyleParsingTest(unittest.TestCase):
    def test_answer_is_normalized(self) -> None:
        style = parse_reference_style(
            {
                "style_description": "  flat   vector  art  ",
                "pixel_art": False,
                "palette": ["#aabbcc", "#AABBCC", "red", "#123", " #00ff00 "],
            }
        )

        self.assertEqual(style.description, "flat vector art")
        self.assertEqual(style.palette, ("#AABBCC", "#00FF00"))
        self.assertEqual(style.image_style, "Custom")
        self.assertIn("#AABBCC", style.prompt)

    def test_pixel_art_reference_uses_the_pixel_art_pipeline(self) -> None:
        self.assertEqual(PIXEL_STYLE.image_style, "Pixel Art")
        self.assertIn("crisp square pixels", PIXEL_STYLE.prompt)

    def test_empty_description_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            parse_reference_style({"style_description": " ", "pixel_art": True, "palette": []})

    def test_analysis_sends_the_image_with_the_style_schema(self) -> None:
        client = MagicMock()
        client.generate_json.return_value = {
            "style_description": "ink sketch",
            "pixel_art": False,
            "palette": [],
        }

        style = analyze_reference_style(b"png-bytes", "image/png", client)

        prompt, schema = client.generate_json.call_args.args
        self.assertIs(schema, REFERENCE_STYLE_SCHEMA)
        self.assertIn("do not describe the subject", prompt.lower())
        self.assertEqual(
            client.generate_json.call_args.kwargs["images"], ((b"png-bytes", "image/png"),)
        )
        self.assertEqual(style.description, "ink sketch")


RESPONSES_USAGE = {
    "input_tokens": 900,
    "input_tokens_details": {"cached_tokens": 100},
    "output_tokens": 250,
    "output_tokens_details": {"reasoning_tokens": 80},
    "total_tokens": 1150,
}


class ReferenceStyleUsageTest(unittest.TestCase):
    def _client(self, response=None, error=None, usage=None):
        def generate_json(prompt, schema, *, images=(), on_usage=None):
            if usage is not None and on_usage is not None:
                on_usage(usage)
            if error is not None:
                raise error
            return response

        client = MagicMock()
        client.model = "gpt-6.1-terra"
        client.generate_json.side_effect = generate_json
        return client

    def test_successful_analysis_records_token_usage(self) -> None:
        events: list[dict] = []
        client = self._client(
            {"style_description": "ink", "pixel_art": False, "palette": []}, usage=RESPONSES_USAGE
        )

        analyze_reference_style(b"png", "image/png", client, events.append)

        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertNotIn("event", event)
        self.assertEqual(event["provider"], "openai_reference_style")
        self.assertEqual(event["model"], "gpt-6.1-terra")
        self.assertEqual(event["status"], "success")
        self.assertEqual(event["usage_status"], "reported")
        self.assertEqual(
            event["usage"],
            {
                "input_tokens": 900,
                "cached_input_tokens": 100,
                "output_tokens": 250,
                "reasoning_output_tokens": 80,
                "total_tokens": 1150,
            },
        )

    def test_rejected_answer_still_records_the_billed_tokens(self) -> None:
        events: list[dict] = []
        client = self._client(error=ValueError("bad answer"), usage=RESPONSES_USAGE)

        with self.assertRaises(ValueError):
            analyze_reference_style(b"png", "image/png", client, events.append)

        self.assertEqual(events[0]["status"], "error")
        self.assertEqual(events[0]["usage"]["total_tokens"], 1150)

    def test_request_without_a_response_is_recorded_as_unknown_usage(self) -> None:
        events: list[dict] = []
        client = self._client(error=RuntimeError("network"))

        with self.assertRaises(RuntimeError):
            analyze_reference_style(b"png", "image/png", client, events.append)

        self.assertEqual(events[0]["usage_status"], "unknown")
        self.assertNotIn("usage", events[0])


class OpenAIJsonClientImageTest(unittest.TestCase):
    def _send(self, **kwargs) -> dict:
        response = MagicMock()
        response.read.return_value = json.dumps(
            {
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": json.dumps({"ok": True})}],
                    }
                ],
                "usage": {"total_tokens": 42},
            }
        ).encode("utf-8")
        context = MagicMock()
        context.__enter__.return_value = response
        schema = {
            "type": "object",
            "additionalProperties": False,
            "required": ["ok"],
            "properties": {"ok": {"type": "boolean"}},
        }
        with mock.patch(
            "game_pipeline.gemini_feature_generator.urllib.request.urlopen",
            return_value=context,
        ) as urlopen:
            OpenAIJsonClient(api_key="key").generate_json("describe", schema, **kwargs)
        return json.loads(urlopen.call_args.args[0].data.decode("utf-8"))

    def test_images_are_sent_as_input_images(self) -> None:
        payload = self._send(images=((b"\x89PNG", "image/png"),))

        content = payload["input"][0]["content"]
        self.assertEqual(content[0]["type"], "input_text")
        self.assertEqual(
            content[1],
            {
                "type": "input_image",
                "image_url": "data:image/png;base64," + base64.b64encode(b"\x89PNG").decode(),
            },
        )

    def test_text_only_requests_are_unchanged(self) -> None:
        payload = self._send()

        self.assertIsInstance(payload["input"][0]["content"], str)

    def test_usage_is_reported_to_the_caller(self) -> None:
        received: list[dict] = []

        self._send(on_usage=received.append)

        self.assertEqual(received, [{"total_tokens": 42}])


class ReferencePromptTest(unittest.TestCase):
    def test_reference_style_replaces_the_selected_style_text(self) -> None:
        request = image_asset_request(image_style="Anime")
        plan = plan_assets(request)[0]

        prompt = build_prompt(plan, request, PAINTED_STYLE.prompt)

        self.assertIn(f"Art style: {PAINTED_STYLE.prompt}.", prompt)
        self.assertNotIn(STYLE_PROMPTS["Anime"], prompt)

    def test_openai_is_told_to_use_the_reference_only_for_style(self) -> None:
        client = FakeImagesClient()
        generator = OpenAIImageGenerator("model", client=client, quality="low")
        request = image_asset_request()
        plan = plan_assets(request)[0]
        width, height = plan.size

        generator.generate(
            ImageRequest(
                plan=plan,
                style="Custom",
                mood_style="Fantasy",
                viewpoint="사이드뷰",
                genre="Platformer",
                width=width,
                height=height,
                prompt=build_prompt(plan, request, PAINTED_STYLE.prompt),
                reference=ReferenceImage(_png(), "image/png"),
                style_prompt=PAINTED_STYLE.prompt,
            )
        )

        self.assertEqual(client.calls[0]["endpoint"], "edit")
        self.assertTrue(client.calls[0]["prompt"].startswith(REFERENCE_USAGE_PROMPT))


class ReferenceStyleNodeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.environment = mock.patch.dict(
            os.environ,
            {
                "MAINFLOW_WORKSPACE": str(Path(self.temporary.name) / "workspace"),
                "MAINFLOW_IMAGE_SPRITE_SHEETS": "off",
                "OPENAI_API_KEY": "",
            },
        )
        self.environment.start()
        self.manager = ArtifactManager()
        self.project_id = self.manager.create_project()
        reference = self.manager.write_bytes(
            self.project_id,
            "image",
            "references/custom_style.png",
            _png(),
            producer="test",
            media_type="image/png",
        )
        self.state = write_image_inputs(
            self.manager,
            self.project_id,
            image_asset_request(image_style="Anime", reference_image=reference),
        )

    def tearDown(self) -> None:
        self.environment.stop()
        self.temporary.cleanup()

    def _run(self, analyzer=None, client=None):
        client = client or FakeImagesClient()
        generator = OpenAIImageGenerator("model", client=client, quality="low")
        reference = generate_image_node(self.state, generator, analyzer)["image_draft"]
        return self.manager.read_json(reference), client

    def test_reference_style_takes_priority_over_the_selected_style(self) -> None:
        draft, client = self._run(lambda content, media_type: PIXEL_STYLE)

        self.assertEqual(draft["effective_image_style"], "Pixel Art")
        self.assertIn("reference_style=Pixel Art", draft["notes"])
        for call in client.calls:
            self.assertIn(PIXEL_STYLE.description, call["prompt"])
            self.assertNotIn(STYLE_PROMPTS["Anime"], call["prompt"])
        saved = self.manager.read_project_file(
            self.project_id, "generated/images/references/reference_style.json"
        )
        self.assertTrue(json.loads(saved)["pixel_art"])

    def test_failed_analysis_falls_back_to_the_selected_style(self) -> None:
        def broken(content: bytes, media_type: str) -> ReferenceStyle:
            raise RuntimeError("vision model unavailable")

        draft, client = self._run(broken)

        self.assertEqual(draft["effective_image_style"], "Anime")
        self.assertTrue(any("analysis failed" in note for note in draft["notes"]))
        self.assertIn(STYLE_PROMPTS["Anime"], client.calls[0]["prompt"])

    def test_without_an_api_key_the_analysis_is_skipped(self) -> None:
        draft, _ = self._run()

        self.assertEqual(draft["effective_image_style"], "Anime")
        self.assertTrue(any("OPENAI_API_KEY" in note for note in draft["notes"]))
        self.assertEqual(
            self._ledger(), [{"event": "provider_skipped", "reason": "openai_api_key_missing"}]
        )

    def test_runs_without_a_reference_image_record_that_none_was_requested(self) -> None:
        self.project_id = self.manager.create_project()
        self.state = write_image_inputs(
            self.manager, self.project_id, image_asset_request(image_style="Anime")
        )

        self._run()

        self.assertEqual(
            self._ledger(), [{"event": "not_requested", "reason": "no_reference_image"}]
        )

    def _ledger(self) -> list[dict]:
        path = (
            self.manager.ensure_project(self.project_id)
            / "validation/api_usage/openai_reference_style.jsonl"
        )
        events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        return [
            {key: value for key, value in event.items() if key != "recorded_at"} for event in events
        ]


class AppliedStyleTest(unittest.TestCase):
    def test_unity_manifest_uses_the_style_the_images_were_drawn_in(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager = ArtifactManager(directory)
            project_id = manager.create_project()
            manager.write_project_file(
                project_id,
                "game/unity_project/ProjectSettings/ProjectVersion.txt",
                b"m_EditorVersion: 6000.0.71f1\n",
            )
            request = image_asset_request(image_style="Anime", assets=[])
            empty_draft = {
                "contract_version": request["contract_version"],
                "draft_id": "draft",
                "status": "generated",
                "assets": [],
                "missing_required_asset_ids": [],
                "notes": [],
            }
            validation = {
                "contract_version": request["contract_version"],
                "status": "passed",
                "checks": [],
                "issues": [],
                "validated_asset_ids": [],
            }
            sound_request = {**request, "asset_type": "sound"}

            result = UnityAssetApplicator(manager).apply(
                project_id,
                request,
                sound_request,
                {**empty_draft, "effective_image_style": "Pixel Art"},
                empty_draft,
                validation,
                validation,
            )

        self.assertEqual(result.manifest["image_style"], "Pixel Art")


if __name__ == "__main__":
    unittest.main()
