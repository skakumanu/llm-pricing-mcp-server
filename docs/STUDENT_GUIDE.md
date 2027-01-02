# Student guide: your first change

This project answers one question: which AI model should I use, and what will it cost? Try it first with `npx -y llm-pricing-mcp pick`, which needs [Node.js](https://nodejs.org) 22.23.4 or newer. Working on it teaches you how a Python web service runs, how to keep data honest, how tests protect a project, and how a change is reviewed and released.

## Set up

You need Git, Python 3.11 and a free GitHub account, but no paid key and no `.env` file. Press **Fork** on the project's GitHub page to make your own copy, then run this with your GitHub name:

```bash
git clone https://github.com/YOUR-NAME/llm-pricing-mcp-server.git
cd llm-pricing-mcp-server
git remote add upstream https://github.com/skakumanu/llm-pricing-mcp-server.git
git fetch upstream
git switch --no-track -c my-first-change upstream/develop
python3.11 -m venv .venv            # Windows: py -3.11 -m venv .venv
source .venv/bin/activate           # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

- **See it run:** `uvicorn src.main:app --reload`, then open `http://localhost:8000/compare`.
- **Run one test file:** `pytest tests/test_widget.py -q`. All of them, `pytest tests/ -q`, take several minutes.
- **In VS Code:** use **File: Save without Formatting**, because a normal save can rewrite the whole file.

## Where things live

- `src/services/`: prices, cost sums and the rule that picks a model. `data/` holds the figures.
- `static/`: the website, one folder for each page. `src/main.py` answers every web address.
- `npm/llm-pricing-mcp/`: the terminal command, in JavaScript.
- `tests/`: the automatic tests. `docs/ARCHITECTURE.md` is the full map.

## Send your first change

1. Pick an open issue labelled `good first issue`, and comment that you are taking it.
2. Change only what it asks for, and run the tests it names.
3. Run `git add` with your files, `git commit -m "fix: what you changed"`, then `git push -u origin my-first-change`.
4. Open a pull request, which asks to add your change. **Choose `develop` as the base branch**, not `master`.
5. Write what you changed and how you checked it. The maintainer reads it, may ask for edits, and merges it.

Skip the release steps in the other guides: the version number, the What's New entry and the test count. Stuck? Ask in the issue.

## Keep it safe

- Never put a password, a key or a real person's details in your code, your tests or an issue.
- Found a security problem? Do not write it in an issue. Report it privately, as [SECURITY.md](../SECURITY.md) says.
- Send only work that you wrote or may share. It is published under the project's [MIT license](../LICENSE).
