from pathlib import Path

from src.prompts.loader import PromptLoader


def test_render_substitutes_placeholders(tmp_path):
    (tmp_path / "greeting.txt").write_text(
        "Hello {{NAME}}, rule {{RULE}}.", encoding="utf-8"
    )
    loader = PromptLoader(directory=Path(tmp_path))
    rendered = loader.render("greeting", NAME="vendor", RULE="one")
    assert rendered == "Hello vendor, rule one."
    assert "{{" not in rendered


def test_missing_template_renders_empty(tmp_path):
    loader = PromptLoader(directory=Path(tmp_path))
    assert loader.render("missing") == ""
