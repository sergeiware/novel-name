"""Public Markdown rendering contract for callers with or without storage."""

import pytest

from naming_engine.review_doc import render_review_markdown


def test_render_review_markdown_uses_reasoning_then_meaning() -> None:
    # This public entry point accepts generated metadata without a CLI or database.
    project = {"slug": "demo"}
    survivors = [
        {
            "name": "beacon",
            "generation_meta": {"reasoning": "Guides people to the next step.", "meaning": "Light"},
            "dictation": {"status": "passed"},
        },
        {
            "name": "relay",
            "generation_meta": {"reasoning": "  ", "meaning": "Passing work between tools"},
            "dictation": {"status": "passed"},
        },
    ]
    markdown = render_review_markdown(project, survivors, [], [], require_reasoning=True)
    assert "| Light | Guides people to the next step. |" in markdown
    assert "| Passing work between tools | Passing work between tools |" in markdown

    for row in survivors:
        row["generation_meta"] = {"definition": "A word definition", "reasoning": "\n "}
    with pytest.raises(ValueError, match="missing-reasoning: beacon, relay"):
        render_review_markdown(project, survivors, [], [], require_reasoning=True)
