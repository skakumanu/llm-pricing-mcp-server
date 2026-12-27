"""Makes the website chat answer "which model for this work" like the npm ``pick`` command (v1.120.0).

A plain question of that kind, such as "which model for legal contracts?" or just "fix a python bug", needs
no AI model: ``recommend_model`` already returns the same short answer as ``GET /pick`` and the command. So
the chat gives that answer directly, at once and at no cost. A question with anything more in it, such as a
price, a maker or a comparison, still goes to the AI model, which is told to start with the same answer.
When it named another model all the same, the shared answer is added at the end.

The words are English. Other questions go to the AI model.
"""
import re
from typing import Any, Dict, List, Optional

from src.services.pick_words import read_words

_MAX_CHARS = 300

# Words that ask for more than a model for some work, or that point back to something said before
_MORE = frozenset("""
    price prices priced pricing cost costs cheap cheaper cheapest expensive affordable budget budgets free token tokens
    dollar dollars usd bill billing spend spending subscription subscriptions plans compare compared comparison versus vs
    than difference latency speed fast faster fastest slow context window vision multimodal reasoning function calling
    open source weights small smaller local self-host host run running provider providers maker makers client account key keys
    alert alerts usage session history trend trends month monthly year limit limits quality score scores under below above
    openai anthropic google gemini claude gpt opus sonnet haiku fable mythos mistral llama meta deepseek qwen grok xai cohere
    nova azure aws amazon bedrock vertex databricks groq fireworks perplexity copilot cursor windsurf cline codex
    not without except besides instead other others else alternative alternatives same previous earlier them they those these it
    one ones both mcp npm npx server
""".split())
_ASKS = re.compile(
    r"\b(?:(?:which|what|best|good|right|ideal|top|a|pick|choose|recommend|suggest)\W+(?:\w+\W+){0,2}(?:models?|llms?|ai))\b"
    r"|\b(?:which|what)\b.*\bshould i use\b")
_WORK = re.compile(r"\b(?:for|to|with)\b\W+\w+")
_LEAD = re.compile(r"^(?:(?:please|pick|for|help me(?: to)?|i (?:want|need|would like) to|i'd like to|to)\s+)+")
_TASK = re.compile(
    r"^(?:analy[sz]e|brainstorm|build|classify|code|compose|create|debug|deploy|design|develop|draft|draw|edit|extract|fix|generate|"
    r"implement|make|plan|prepare|produce|proofread|refactor|research|review|rewrite|summari[sz]e|transcribe|translate|write|"
    r"\w+ing)\b")
_WORDS = re.compile(r"[a-z][a-z\-]*")


def asks_only_for_a_pick(message: str, first_turn: bool) -> bool:
    """Whether the shared answer is all that this message asks for."""
    text = " ".join(message.lower().split())
    if not text or len(text) > _MAX_CHARS or re.search(r"\d(?!d\b)", text) or not _MORE.isdisjoint(_WORDS.findall(text)):
        return False
    reading = read_words(message)
    if reading.has_limit:
        return False
    if _ASKS.search(text):
        return bool(reading.because or _WORK.search(text))
    # Words like those typed after `pick`. Later in a conversation they are more likely about what was said before
    return first_turn and "?" not in text and bool(reading.because) and bool(_TASK.search(_LEAD.sub("", text)))


def _plain(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _shared_answer(tool_calls: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The one recommendation behind a reply, or None when there is none or several."""
    found = [c["result"] for c in tool_calls if c.get("tool") == "recommend_model" and isinstance(c.get("result"), dict)
             and c["result"].get("success") and c["result"].get("pick") and c["result"].get("answer")]
    return found[0] if len(found) == 1 else None


def with_shared_answer(reply: str, tool_calls: List[Dict[str, Any]]) -> str:
    """The reply, with the shared answer at its end when the reply never names the model that it picks."""
    shared = _shared_answer(tool_calls)
    if not reply or shared is None or _plain(shared["pick"]["model"]) in _plain(reply):
        return reply
    return f"{reply.rstrip()}\n\nThe pick command, the API and assistants answer this with:\n{shared['answer']}"
