"""Says when no test covers the work a chat question is about (v1.112.0).

The one published test with costs and scores per model is a coding test (``data/task_costs.json``), so a
model picked for research or contracts rests on price, a general quality score and descriptions. The
prompt asks the model to say that, and it doesn't always. So the server adds the sentence itself.

It is added when the question asks for a model for some work, nothing in it could mean coding, and the
answer names a model. When the words could mean coding, nothing is added: a missing sentence is better
than a false one. The words are English; for other languages only a call to ``recommend_model`` counts.
"""
import re
from typing import Any, Dict, List

from src.services.pick import RESTS_ON

NO_TEST_NOTE = (
    "Please note: no test here covers this kind of work. This answer rests on prices, a general quality "
    "score and descriptions by us or the makers."
)

# Words that name code, or may well do so
_CODE = frozenset("""
    code codes coding codebase programming programmer program programs refactor refactoring debug debugging bug bugs
    bugfix software developer developers development devops script scripts scripting app apps website websites webpage
    webapp frontend backend plugin plugins repo repos repository compiler regex api apis sdk endpoint endpoints database
    sql mysql postgres sqlite python javascript typescript java kotlin golang rust php ruby swift scala perl haskell c++
    c# html css react angular vue svelte django flask fastapi laravel rails node nodejs node.js next.js bash powershell
    shell terraform kubernetes docker dockerfile github gitlab git ide cursor copilot windsurf cline codex vscode
    unittest unittests swe swe-bench frontiercode autocomplete completion algorithm algorithms function functions
""".split())
_CODE_PHRASE = re.compile(r"\b(?:unit tests?|pull requests?|merge conflicts?|stack traces?|claude code|vs code|code review)\b")
_NOT_CODE = re.compile(
    r"\b(?:dress|zip|post|postal|area|promo|discount|building|tax|penal|legal|civil|medical|billing|diagnosis)"
    r" cod(?:e|es|ing)\b|\bcodes? of (?:conduct|ethics)\b")
_ABILITY = re.compile(r"\bfunction[- ]calling\b")

# Words that say nothing about the work: filler, prices, abilities, makers and model families
_EMPTY = frozenset("""
    a an the my our your me i we us you it its this that these those is are be am was can do does did which what who why
    how when and or but not no so if then there of for to at in on with about from by as into over per than via
    model models llm llms ai provider providers maker makers use uses using used should would could will want need
    needs like best better good great top ideal right suited suitable recommend recommended recommendation suggest
    suggestion choose choice pick option options most more less least lowest highest low high cheap cheapest cheaper
    price prices priced pricing cost costs expensive affordable budget budgets free token tokens input output million
    thousand month monthly day daily year week request requests call calls under below above between max maximum min
    minimum usd dollar dollars cent cents money value quality score scores ranking latency speed fast faster fastest
    slow throughput context window size large larger long small big now today currently latest new newest current work
    works working task tasks job jobs thing things something anything everything kind kinds type types else other
    last past since changed change changes history trend trends average difference re ve ll don doesn isn
    general generally overall all any every one ones two three case cases please tell give show list compare compared
    comparison versus vs instead same different alternative alternatives start get go make have has just only also
    reasoning vision multimodal function calling tool tools json mode streaming open source weights effort level
    openai anthropic google gemini claude gpt opus sonnet haiku fable mythos astra sol terra luna mistral llama meta
    deepseek qwen grok xai cohere nova azure aws amazon bedrock vertex databricks groq fireworks openrouter perplexity
    flash pro lite mini nano turbo neon carbon hydrogen helium argon
""".split())

_ASKS_FOR_A_PICK = re.compile(
    r"\b(?:(?:which|what)\W+(?:\w+\W+){0,2}(?:models?|llms?|ais?|one)|best|better|"
    r"recommend\w*|suggest\w*|should|suit\w*|good|ideal|right|pick|choose|top)\b")
_FOLLOWS_UP = re.compile(r"^\W*(?:ok(?:ay)?\W+)?(?:and|what about|how about)\b")
_AFTER = re.compile(r"\b(?:for|to|at|in|with|about|on)\b(.*)", re.S)
_NAMES_A_MODEL = re.compile(
    r"\b(?:gpt|claude|opus|sonnet|haiku|fable|gemini|gemma|llama|mistral|mixtral|ministral|deepseek|qwen|grok|command|nova|"
    r"kimi|glm|phi|minimax|jamba|sonar)\b|\bo\d\b", re.I)
_WORD = re.compile(r"[^\W_][\w+#.\-]*")


def _words(text: str) -> List[str]:
    return [w.rstrip(".-") for w in _WORD.findall(text)]


def _names_work(text: str) -> bool:
    """Whether a word is left that isn't filler, a price, a maker or a number. "3D" names work."""
    return any(w in ("2d", "3d") or (len(w) > 1 and w not in _EMPTY and not any(c.isdigit() for c in w)) for w in _words(text))


def no_test_covers(question: str, reply: str, tool_calls: List[Dict[str, Any]]) -> bool:
    """Whether the reply picks a model for work that no published test here covers."""
    text = _ABILITY.sub(" ", _NOT_CODE.sub(" paperwork ", question.lower()))
    if not _NAMES_A_MODEL.search(reply) or _CODE_PHRASE.search(text) or not _CODE.isdisjoint(_words(text)):
        return False
    if any(call.get("tool") == "recommend_model" for call in tool_calls):
        return _names_work(text)
    after = _AFTER.search(text)
    return bool(after and (_ASKS_FOR_A_PICK.search(text) or _FOLLOWS_UP.search(text)) and _names_work(after.group(1)))


def with_coverage_note(question: str, reply: str, tool_calls: List[Dict[str, Any]]) -> str:
    """The reply, with the sentence at its end when it applies and nothing there says it yet."""
    if not reply or NO_TEST_NOTE in reply or RESTS_ON in reply or not no_test_covers(question, reply, tool_calls):
        return reply
    return f"{reply.rstrip()}\n\n{NO_TEST_NOTE}"
