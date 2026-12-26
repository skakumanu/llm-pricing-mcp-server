"""Makers' own descriptions for models that arrive without one (v1.105.0)."""
import sys
from pathlib import Path
from types import SimpleNamespace

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from src.services.model_notes import _NOTES, _SOURCES, attach_model_notes  # noqa: E402


def _model(provider, name, best_for=None):
    return SimpleNamespace(provider=provider, model_name=name, best_for=best_for, use_cases=None)


def test_a_note_names_its_maker_source_and_date():
    models = [_model(*key) for key in _NOTES]
    attach_model_notes(models)
    for m in models:
        maker, read_on, url = _SOURCES[m.provider]
        assert f"{maker}'s own description, {url}, read {read_on}" in m.best_for
        assert m.use_cases is None  # the router drops models by use case


def test_it_never_replaces_a_description_or_reaches_another_seller():
    mine = _model("Anthropic", "claude-opus-5-6", "Ours")
    resold, unknown = _model("OpenRouter", "claude-opus-5-6"), _model("OpenAI", "gpt-99")
    attach_model_notes([mine, resold, unknown])
    assert mine.best_for == "Ours" and resold.best_for is None and unknown.best_for is None
