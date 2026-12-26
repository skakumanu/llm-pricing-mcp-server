"""What the newest models are good for, from their makers' own pages (v1.105.0).

Models that arrive from the registry or a live model list carry a price but no description, so the
pricing chat and ``/use-cases`` knew the older models better than the current ones. Each note here is
our short wording of the maker's own description, named as such and dated: it is a claim by the maker,
not a test result.

Only ``best_for`` is set, never ``use_cases``. The router leaves out a model whose ``use_cases`` don't
match the task, and a maker's sentence is no reason to leave a model out.
"""
from typing import Dict, Iterable, Tuple

ANTHROPIC = ("Anthropic", "2026-12-26", "https://platform.claude.com/docs/en/models/overview")
OPENAI = ("OpenAI", "2026-12-12", "https://developers.openai.com/api/docs/models/all")
GOOGLE = ("Google", "2026-12-25",
          "https://blog.google/innovation-and-ai/models-and-research/gemini-models/introducing-gemini-4-neon/")

_NOTES: Dict[Tuple[str, str], str] = {
    ("Anthropic", "claude-fable-5-2"): "Demanding reasoning and long-running agent work",
    ("Anthropic", "claude-opus-5-6"): "Long-running agentic coding and knowledge work; the maker's starting point for most work",
    ("Anthropic", "claude-sonnet-5-6"): "A balance of speed and intelligence",
    ("Anthropic", "claude-haiku-5-5"): "High-volume work that needs quick answers, such as classification, extraction and routing",
    ("OpenAI", "gpt-6.3-astra"): "The hardest projects",
    ("OpenAI", "gpt-6.2-sol"): "Everyday work, from coding to running agents at scale",
    ("OpenAI", "gpt-6.1-terra"): "Reading images and charts, operating a computer, and clear writing",
    ("OpenAI", "gpt-6-luna"): "Focused, high-volume tasks",
    ("OpenAI", "gpt-6.2-astra"): "Coding, operating a computer and editing documents",
    ("OpenAI", "gpt-6-astra"): "Complex coding and professional work",
    ("OpenAI", "gpt-6.1-sol"): "Complex work at a lower cost than Astra models",
    ("OpenAI", "gpt-6-sol"): "Complex coding and agent workflows",
    ("Google", "gemini-4-neon"): "Complex coding and analysis at a lower cost",
    ("Google", "gemini-4-carbon"): "The hardest, longest-running projects",
    ("Google", "gemini-4-hydrogen"): "Fast everyday work",
}
_SOURCES = {source[0]: source for source in (ANTHROPIC, OPENAI, GOOGLE)}


def attach_model_notes(models: Iterable) -> None:
    """Give every listed model that has no description its maker's, on the maker's own listing only."""
    for m in models:
        note = _NOTES.get((m.provider, m.model_name))
        if note and not m.best_for:
            maker, read_on, url = _SOURCES[m.provider]
            m.best_for = f"{note} ({maker}'s own description, {url}, read {read_on})"
