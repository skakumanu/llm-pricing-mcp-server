"""Which model and effort level to start with: one rule for every way of asking (v1.120.0).

The npm ``pick`` command, ``GET /pick``, ``recommend_model``, ``POST /router/recommend``,
``POST /v1/chat/completions`` and the website chat all answer from here, so the same words get the same
model whichever way they are asked.

For coding it uses the published cost and score of one attempt at each effort level, one test at a time,
because figures from two tests can't be compared. For other work there are no such figures, so it compares
price and quality score and says so: demanding work starts with quality, everyday work with cost, and
anything else shows both ends. For 3D models and for making pictures, video or sound it picks nothing.
"""
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Callable, Dict, Iterable, List, Optional

from src.services.model_access import is_restricted
from src.services.model_names import strip_host
from src.services.pick_words import Reading

# Without limits, the pick is the cheapest option that scores at least this share of the top score.
NEAR_TOP = 0.9
PRICES_SHOWN = 10

# Where people can see results for this kind of work. Nothing is copied from these pages.
BOARDS = {
    "research": {"name": "Arena, search", "how": "people vote between two answers that used web search",
                 "url": "https://arena.ai/leaderboard/chat/search"},
    "writing": {"name": "Arena, creative writing", "how": "people vote between two texts",
                "url": "https://arena.ai/leaderboard/text/creative-writing"},
    "documents": {"name": "Arena, documents", "how": "people vote between two answers about a document",
                  "url": "https://arena.ai/leaderboard/document"},
}
BOARDS_3D = [
    {"name": "Design Arena, Blender", "good_for": "Blender models and scenes", "how": "people vote between two results",
     "url": "https://intelligence.ai/leaderboard/code/blender"},
    {"name": "BenchCAD", "good_for": "Exact parts from drawings", "how": "measured; makers report some of the scores themselves",
     "url": "https://benchcad.com/leaderboard.html"},
]
TRY_GENERAL = "npx -y llm-pricing-mcp pick general"
ASK = ("For an answer about your own task, an AI model can help. This sends your question to the server:\n"
       'npx -y llm-pricing-mcp ask "your question"')
# The chat adds its own sentence about missing tests unless an answer holds these words (agent/coverage_note.py)
RESTS_ON = "rests on price and a general quality score"


def order(items: Iterable, *, cost: Callable, score: Callable, capped: bool = False, floored: bool = False,
          demanding: bool = False) -> List:
    """The rule itself: every item, best first. The items must already meet the limits.

    With a lowest score, the cheapest comes first. With a highest cost, or for demanding work, the
    highest score does. With neither, the items within 10% of the top score come first, cheapest first.
    """
    if floored:
        return sorted(items, key=lambda i: (cost(i), -score(i)))
    ranked = sorted(items, key=lambda i: (-score(i), cost(i)))
    if capped or demanding or not ranked:
        return ranked
    bar = score(ranked[0]) * NEAR_TOP
    near = [i for i in ranked if score(i) >= bar]
    return sorted(near, key=lambda i: (cost(i), -score(i))) + ranked[len(near):]


@dataclass(frozen=True)
class Option:
    """Something to choose: a model, at one effort level when a test measured it there."""

    model: str
    provider: str
    cost: float   # USD for one attempt (coding) or average USD per 1M tokens
    score: float
    entry: Any = field(compare=False, repr=False)   # the catalogue entry
    effort: Optional[str] = None
    input: Optional[float] = None
    output: Optional[float] = None
    billions: Optional[float] = None

    def as_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"model": self.model, "provider": self.provider}
        if self.effort is not None:
            out["effort"] = self.effort
        for name in ("input", "output", "billions"):
            if getattr(self, name) is not None:
                out[name] = getattr(self, name)
        return {**out, "cost": self.cost, "score": self.score}


@dataclass
class Answer:
    """What to say, as short text, as the npm command's full text, and as figures."""

    kind: str
    answer: str
    text: str
    pick: Optional[Option] = None
    strongest: Optional[Option] = None
    reason: Optional[str] = None
    results: List[Dict[str, Any]] = field(default_factory=list)
    ranked: List[Option] = field(default_factory=list)

    def pick_dict(self) -> Optional[Dict[str, Any]]:
        if self.pick is None:
            return None
        unit = "one attempt" if self.kind == "coding" else "1M tokens, average of input and output"
        return {**self.pick.as_dict(), "cost_unit": f"USD for {unit}", "reason": self.reason}


@dataclass(frozen=True)
class _Limits:
    max_cost: Optional[float] = None
    min_score: Optional[float] = None
    demanding: bool = False
    weight: Callable[[Any], float] = lambda entry: 1.0
    narrowed: bool = False   # the models were filtered before they came here


def usd(n: float) -> str:
    return f"${n:.2f}" if n >= 0.1 or n == 0 else f"${Decimal(f'{n:.2g}').normalize():f}"


def _priced(m) -> bool:
    return m.cost_per_input_token > 0 and m.cost_per_output_token > 0


def _is_small(m) -> bool:
    return bool(m.size is not None and m.size.is_small)


def _general_option(m) -> Option:
    return Option(
        model=m.model_name, provider=m.provider, entry=m,
        # Five digits, so that 2e-6 + 1e-5 is not a hair above the limit someone types, and a host that
        # lists its maker's price as $19.99998 is not called cheaper
        cost=float(f"{(m.cost_per_input_token + m.cost_per_output_token) / 2 * 1e6:.5g}"),
        score=m.quality_score, input=m.cost_per_input_token * 1e6, output=m.cost_per_output_token * 1e6,
        billions=m.size.billion_parameters if _is_small(m) else None,
    )


def _general_options(models: Iterable) -> List[Option]:
    # The same model at the same price can be listed by its maker and by hosts: the maker's plain name goes first
    return sorted((_general_option(m) for m in models if _priced(m) and m.quality_score),
                  key=lambda o: (strip_host(o.model) != o.model.lower(), len(o.model)))


def _coding_tests(models: Iterable) -> List[Dict[str, Any]]:
    tests: Dict[str, Dict[str, Any]] = {}
    for m in models:
        for t in m.task_costs or []:
            test = tests.setdefault(t.test, {"about": t, "models": set(), "options": []})
            test["models"].add(m.model_name)
            test["options"] += [Option(m.model_name, m.provider, level.cost_usd, level.score, m, effort=level.effort)
                                for level in t.levels]
    return list(tests.values())


def _steps(options: List[Option]) -> List[Option]:
    """Options worth considering: cheapest first, each one scoring higher than every cheaper one."""
    steps: List[Option] = []
    for o in sorted(options, key=lambda o: (o.cost, -o.score)):
        if not steps or o.score > steps[-1].score:
            steps.append(o)
    return steps


def _choose(options: List[Option], limits: _Limits) -> List[Option]:
    fitting = [o for o in options
               if (limits.max_cost is None or o.cost <= limits.max_cost)
               and (limits.min_score is None or o.score >= limits.min_score)]
    return order(fitting, cost=lambda o: o.cost / limits.weight(o.entry), score=lambda o: o.score * limits.weight(o.entry),
                 capped=limits.max_cost is not None, floored=limits.min_score is not None, demanding=limits.demanding)


def _reason(limits: _Limits, is_top: bool) -> str:
    if limits.min_score is not None and limits.max_cost is not None:
        why = "the cheapest that meets both limits"
    elif limits.min_score is not None:
        why = f"the cheapest that scores {limits.min_score:g} or more"
    elif limits.max_cost is not None:
        why = f"the highest score for {usd(limits.max_cost)} or less"
    else:
        why = "the highest score" if is_top else "the cheapest within 10% of the top score"
    return f"{why} among the models that fit your request" if limits.narrowed else why


def _table(rows: List[List[str]]) -> str:
    widths = [max(len(r[c]) for r in rows) for c in range(len(rows[0]))]
    return "\n".join(("  " + "  ".join(cell.ljust(w) for cell, w in zip(r, widths))).rstrip() for r in rows)


def _nothing_fits(steps: List[Option], what: str) -> str:
    return (f"Nothing fits those limits. The cheapest {what} is {usd(steps[0].cost)} "
            f"and the top score is {steps[-1].score:g}.")


def _with_effort(o: Option) -> str:
    return f"{o.model} at {o.effort} effort: {usd(o.cost)} an attempt, score {o.score:.1f}"


def _with_prices(o: Option) -> str:
    return f"{o.model} from {o.provider}: {usd(o.input)} in and {usd(o.output)} out per 1M tokens, quality {o.score:.1f}"


def _coding(models: List, limits: _Limits) -> Optional[Answer]:
    texts, first = [], None
    for test in _coding_tests(models):
        options, a = test["options"], test["about"]
        steps, ranked = _steps(options), _choose(options, limits)
        pick, top = ranked[0] if ranked else None, steps[-1]
        why = _reason(limits, pick == top) if pick else None
        # The publisher is not a neutral party when it tested its own models
        makers = [p for p in dict.fromkeys(o.provider for o in options) if p in a.credit]
        head = f"Start with {_with_effort(pick)}" if pick else _nothing_fits(steps, "attempt")
        text = ["For a coding task", "", f"  {head}", *([f"  ({why})"] if pick else []), "",
                "Paying more only helps in these steps:", "",
                _table([["", "COST", "SCORE", "MODEL", "EFFORT"],
                        *([">" if o == pick else "", usd(o.cost), f"{o.score:.1f}", o.model, o.effort] for o in steps)]), "",
                f"The other {len(options) - len(steps)} of {len(options)} combinations cost as much or more without "
                "scoring higher.", "",
                f"Source: {a.test}, {a.measures}. {a.credit}, {a.published_on}.", a.url,
                f"One test, {len(test['models'])} models. Cost is one attempt, finished or not; score is out of 100.",
                *([f"{' and '.join(makers)} makes some of the models in this test."] if makers else []),
                "Your own tasks will cost something else, and other kinds of work may rank differently."]
        texts.append("\n".join(text))
        result = {"kind": "coding", "test": a.test, "cost": "USD for one attempt", "credit": a.credit, "url": a.url,
                  "published_on": a.published_on, "pick": {**pick.as_dict(), "reason": why} if pick else None,
                  "steps": [o.as_dict() for o in steps], "options": [o.as_dict() for o in options]}
        if first is None:
            short = [f"{head} ({why})." if pick else head]
            if pick and pick.score < top.score:
                short.append(f"Paying more gets you up to {_with_effort(top)}.")
            elif pick:
                short.append("Paying more gains nothing in this test.")
            short.append(f"This rests on one published coding test, {a.test}. Your own tasks will cost something else.")
            first = Answer("coding", "\n".join(short), "", pick, None, why, [result], ranked)
        else:
            first.results.append(result)
    if first is not None:
        first.text = "\n\n".join(texts)
    return first


def _source(steps: List[Option]):
    return next((o.entry.quality_source for o in steps if o.entry.quality_source), None)


def _quality_note(steps: List[Option]) -> str:
    source = _source(steps)
    where = f", from the {source.name} ({source.url}), read {source.as_of}" if source else ""
    return f"Quality is out of 100{where}. Prices are per 1M tokens in USD."


def _general(models: List, reading: Reading, limits: _Limits) -> Optional[Answer]:
    small = reading.kind == "small"
    options = _general_options([m for m in models if _is_small(m)] if small else models)
    if not options:
        return None
    steps, ranked = _steps(options), _choose(options, limits)
    pick, top = ranked[0] if ranked else None, steps[-1]
    why = _reason(limits, pick == top) if pick else None
    # Nothing says how hard the work is: a single pick would only show the rule, so both ends are given
    unsure = limits.max_cost is None and limits.min_score is None and not reading.level
    strongest = top if unsure and pick and pick.score < top.score else None
    board = BOARDS.get(reading.topic)
    advice = "Try the first for simple, repeated work and the second where a wrong answer is costly."

    head = ["Small language models, up to 15 billion parameters" if small
            else "General answer" if reading.kind in ("unclear", "coding") else "For work other than coding", ""]
    if strongest:
        head += [f"  Low cost:  {_with_prices(pick)}", f"  Strongest: {_with_prices(strongest)}",
                 *([] if small else [f"  {advice}"])]
    elif pick:
        head += [f"  Start with {_with_prices(pick)}", f"  ({why})"]
    else:
        head += [f"  {_nothing_fits(steps, 'average price per 1M tokens')}"]
    marked = (pick, strongest)
    rows = [["", "IN", "OUT", "QUALITY", *(["BILLIONS"] if small else []), "MODEL", "PROVIDER"]]
    rows += [[">" if o in marked else "", usd(o.input), usd(o.output), f"{o.score:.1f}",
              *([f"{o.billions:g}"] if small else []), o.model, o.provider] for o in steps]
    text = [*head, "", "Paying more only helps in these steps:", "", _table(rows), ""]

    result: Dict[str, Any] = {"kind": "small" if small else "general"}
    if small:
        unscored = sorted((_general_option(m) for m in models if _is_small(m) and _priced(m) and not m.quality_score),
                          key=lambda o: o.cost)
        if unscored:
            c = unscored[0]
            text.append(f"Not compared: {len(unscored)} more small {'listing has' if len(unscored) == 1 else 'listings have'} "
                        f"no quality score. The cheapest is {c.model} from {c.provider}, {usd(c.input)} in and {usd(c.output)} out.")
        text += ["Models without a recorded size are left out. BILLIONS is the total number of parameters.",
                 "Small models score lower than the largest ones: pick general compares them all."]
        result.update(max_billion_parameters=15, cost="average USD per 1M tokens", without_score=[
            {k: v for k, v in o.as_dict().items() if k != "score"} for o in unscored])
    else:
        if board:
            text += [f"See how people rate models at this work: {board['name']} ({board['how']})", board["url"], ""]
        text += ["No effort level here: no published test in this data covers other kinds of work.",
                 "A higher effort level means more thinking, and thinking is billed as output."]
        result.update({**({"level": reading.level} if reading.level else {}), **({"board": board} if board else {}),
                       "cost": "average USD per 1M tokens"})
    text += [_quality_note(steps), "", ASK]
    source = _source(steps)
    if source:
        result["source"] = {"name": source.name, "url": source.url, "as_of": source.as_of}
    result["pick"] = {**pick.as_dict(), "reason": why} if pick else None
    if strongest:
        result["strongest"] = strongest.as_dict()
    result["steps"] = [o.as_dict() for o in steps]

    if strongest:
        short = [f"Low cost: {_with_prices(pick)}.", f"Strongest: {_with_prices(strongest)}.", advice]
    elif pick:
        short = [f"Start with {_with_prices(pick)} ({why})."]
        if pick.score < top.score:
            short.append(f"Paying more gets you up to {_with_prices(top)}.")
    else:
        short = [_nothing_fits(steps, "average price per 1M tokens")]
    if reading.kind == "unclear":
        short.append("These words could mean writing code or other work, so this " + RESTS_ON + ".")
    elif reading.kind == "coding":
        short.append("The coding test here has no result for these models. "
                     f"This {RESTS_ON}, so there is no effort level.")
    else:
        short.append(f"No test here covers this kind of work. This {RESTS_ON}, so there is no effort level.")
    if board:
        short.append(f"See how people rate models at this work: {board['url']}")
    return Answer(result["kind"], "\n".join(short), "\n".join(text), pick, strongest, why, [result], ranked)


def _three_d(models: List, limits: _Limits) -> Optional[Answer]:
    options = _general_options(models)
    if not options:
        return None
    no_pick = "No pick: price and general quality do not show which model is good at 3D."
    fitting = [o for o in options if (limits.max_cost is None or o.cost <= limits.max_cost)
               and (limits.min_score is None or o.score >= limits.min_score)]
    shown = sorted(sorted(fitting, key=lambda o: (-o.score, o.cost))[:PRICES_SHOWN], key=lambda o: (o.cost, -o.score))
    text = ["For 3D work", "", f"  {no_pick}", "", "See who leads on the board that fits your work:", ""]
    for b in BOARDS_3D:
        text += [f"  {b['good_for']}: {b['name']} ({b['how']})", f"  {b['url']}", ""]
    if shown:
        text += ["Then check what it costs, per 1M tokens in USD:", "",
                 _table([["IN", "OUT", "MODEL", "PROVIDER"],
                         *([usd(o.input), usd(o.output), o.model, o.provider] for o in shown)]), "",
                 f"Shown: up to {PRICES_SHOWN} models with the highest general quality scores here, cheapest first. "
                 "This is not a 3D ranking.",
                 "The boards are run by others and can change. Their results are not copied here.", "", ASK]
    else:
        text.append("No model here fits those limits.")
    short = [no_pick, "See who leads on the board that fits your work:",
             *(f"{b['good_for']}: {b['url']}" for b in BOARDS_3D)]
    result = {"kind": "3d", "pick": None, "why_no_pick": "no 3D test results in this data", "boards": BOARDS_3D,
              "cost": "average USD per 1M tokens", "prices": [o.as_dict() for o in shown]}
    return Answer("3d", "\n".join(short), "\n".join(text), results=[result])


def _media() -> Answer:
    text = ["No answer: this command covers models that write text. It has no prices or tests for this kind of work.",
            "If you want text about it, run: " + TRY_GENERAL]
    return Answer("media", "No pick: this covers models that write text. It has no prices or tests for making "
                           "images, video or sound.", "\n".join(text), results=[{"kind": "media", "pick": None}])


def answer(models: List, reading: Reading, *, max_cost: Optional[float] = None, min_score: Optional[float] = None,
           weight: Optional[Callable[[Any], float]] = None, narrowed: bool = False,
           include_restricted: bool = False, without_test: bool = False) -> Optional[Answer]:
    """The answer for this reading, or None when no model here has the figures it needs.

    ``models`` are catalogue entries with quality scores. ``max_cost`` is USD for one attempt for coding and
    average USD per 1M tokens otherwise. ``weight`` favours models (above 1) the way the router's preferences do.
    Models that only approved organizations can use are left out unless ``include_restricted``. With
    ``without_test``, coding gets the general figures, for when no fitting model is in the coding test.
    """
    models = [m for m in models if include_restricted or not is_restricted(m)]
    limits = _Limits(max_cost, min_score, reading.level == "demanding", weight or (lambda entry: 1.0), narrowed)
    if reading.kind == "media":
        return _media()
    if reading.kind == "3d":
        found = _three_d(models, limits)
    elif reading.kind == "coding" and not without_test:
        found = _coding(models, limits)
    else:
        found = _general(models, reading, limits)
    if found and reading.has_limit and max_cost is None and min_score is None:
        found.answer += "\nA limit in plain words is not applied. Set it as a number."
    return found


def no_figures(kind: str) -> str:
    """What to say when ``answer`` returns None."""
    what = {"coding": "published costs by effort level", "small": "priced small models with a quality score"}.get(
        kind, "priced models with a quality score")
    return f"The server has no {what} right now."


def reading_for(kind: str, level: Optional[str] = None, topic: Optional[str] = None) -> Reading:
    """A reading made elsewhere, such as on the computer that runs the npm command."""
    return Reading(kind, level, topic)
