from pathlib import Path

from game_pipeline.unity_project_validator import _attachable_component_filename_mismatches


def test_attached_component_requires_matching_source_filename(tmp_path: Path) -> None:
    assets = tmp_path / "Assets"
    assets.mkdir()
    (assets / "Spawner.cs").write_text(
        "class ExperienceGem2D : MonoBehaviour {}\n"
        "class Spawner : MonoBehaviour { void Build() { gameObject.AddComponent<ExperienceGem2D>(); } }",
        encoding="utf-8",
    )
    assert "ExperienceGem2D.cs" in _attachable_component_filename_mismatches(tmp_path)[0]
    (assets / "Spawner.cs").write_text(
        "class Spawner : MonoBehaviour { void Build() { gameObject.AddComponent<ExperienceGem2D>(); } }",
        encoding="utf-8",
    )
    (assets / "ExperienceGem2D.cs").write_text(
        "class ExperienceGem2D : MonoBehaviour {}", encoding="utf-8"
    )
    assert _attachable_component_filename_mismatches(tmp_path) == []


def test_existing_template_components_are_not_reported() -> None:
    template = Path(__file__).resolve().parents[1] / "unity_template"
    assert _attachable_component_filename_mismatches(template) == []
