#!/usr/bin/env python3
"""Keep the homepage's answer the same as `npx -y llm-pricing-mcp pick`.

The homepage runs the npm command's own code in the visitor's browser. This script copies
npm/llm-pricing-mcp/bin/words.js and pick.js, unchanged, into static/landing/index.html
between the two markers. tests/test_landing_ui.py fails when the copy is out of step.

    python scripts/sync_pick.py            # rewrite the homepage
    python scripts/sync_pick.py --check    # exit 1 if it is out of step
"""
from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
LANDING = PROJECT_ROOT / "static" / "landing" / "index.html"
BIN = PROJECT_ROOT / "npm" / "llm-pricing-mcp" / "bin"
START = "/* pick: copied from npm/llm-pricing-mcp/bin by scripts/sync_pick.py */\n"
END = "/* end of pick */\n"


def block() -> str:
    """Both files as functions, so that `module`, `require` and `fetch` can be given to them."""
    words, pick = ((BIN / name).read_text(encoding="utf-8") for name in ("words.js", "pick.js"))
    if "</script" in (words + pick).lower() or "<!--" in words + pick:
        raise ValueError("this code can't sit inside a <script> element")
    return f"{START}function pickWords(module) {{\n{words}}}\nfunction pickCommand(module, require, fetch) {{\n{pick}}}\n{END}"


def render(html: str) -> str:
    before, rest = html.split(START, 1)
    return before + block() + rest.split(END, 1)[1]


def main(argv: list[str]) -> int:
    html = LANDING.read_text(encoding="utf-8")
    new = render(html)
    if new == html:
        print("homepage in step")
        return 0
    if "--check" in argv:
        print("homepage out of step: run python scripts/sync_pick.py")
        return 1
    LANDING.write_text(new, encoding="utf-8")
    print("homepage updated")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
