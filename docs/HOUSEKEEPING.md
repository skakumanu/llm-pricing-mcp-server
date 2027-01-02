# Housekeeping

Repo-specific operating procedures. The per-commit **Release Checklist** (version bump,
architecture/README updates, secret scan, data-accuracy check, version test, what's-new)
lives in [CLAUDE.md](../CLAUDE.md) and is not repeated here.

## Branch model

| Branch | Created by | Merges into | Notes |
|---|---|---|---|
| `feature/<topic>-v<version>` | you, from `develop` | `develop` (PR) | The only hand-made branch type; fixes and docs too |
| `release/promote-develop-v<version>`, `promote-*` | `scripts/release.py`, or by hand with `scripts/promote_branch_content.sh` | `master` (PR) | Ships `develop`'s content |
| `ci/sync-develop-*` | `sync-develop.yml` | `develop` (PR) | Back-syncs `master` after a push |
| `ci/weekly-price-update-<date>-<run>` | `price-audit.yml` | `develop` (PR) | The one weekly data PR |
| `develop` / `master` | — | — | Protected; never commit directly |

- No `hotfix/*`, `fix/*` or hand-made `release/*`. Urgent and security fixes take the same path.
- **The owner merges every PR.** Agents open PRs and stop (CLAUDE.md Git Flow rule 5).
- Both `develop` and `master` are squash-merge targets, so their histories diverge.

## Feature workflow

```bash
git checkout develop && git pull origin develop
git checkout -b feature/<topic>-v<version>
# change + tests, then run the CLAUDE.md Release Checklist
git push -u origin feature/<topic>-v<version>   # open PR → develop
```

- One focused change per branch; every code change ships with tests.
- Conventional commits: `feat`, `fix`, `style`, `refactor`, `test`, `docs`, `chore`, `ci`.
- For non-trivial features, use the phase-agent pipeline: `/release-feature <description>`.

## Releasing with one command

`scripts/release.py` takes one open change to the live server and checks the result:

```bash
python scripts/release.py CHANGE VERSION "one-line note"      # Windows PowerShell: py scripts/release.py ...
python scripts/release.py 123 1.2.3 "A note" --dry-run      # read and report, change nothing
```

- It fills in the version pages if the change has no number yet, waits for the checks, merges into `develop`,
  opens the release change, merges it into `master`, then checks the deploy, live version, GitHub release, npm and
  the MCP Registry.
- It stops for a typed `yes` before each merge, and before it writes the version pages. No option skips a stop.
- It shows at each merge whether anybody approved the change, and before the last one what gets published.
- Run the same command again after any stop: it carries on from there.
- Agents: run it in place of the separate steps and polling. It stops at each question with exit code 3, because
  only a person can type the answer. Ask the owner, merge only on their word, then run the command again.
- It needs git, Python 3.9 or later and GitHub's command-line tool (`gh auth login` once). It checks out no branch.
- By hand: the npm package's own number, README's test count, ARCHITECTURE details, a failed check, the sync change.

## Promoting develop to master by hand

`scripts/release.py` does this for you. To do it yourself: a direct `develop` → `master` PR shows the full diverged history. Build a clean branch instead:

```bash
git fetch origin master develop
scripts/promote_branch_content.sh promote-vX.Y.Z origin/master origin/develop
git commit -m "chore: promote develop to master (vX.Y.Z)"
git push -u origin promote-vX.Y.Z   # open PR → master
```

- The script uses `git read-tree -u --reset`, so deletions carry over too.
- It refuses to finish unless the new tree matches `develop` byte for byte.
- It never commits or pushes; you do.

## After a master merge

| Workflow | Trigger | Effect |
|---|---|---|
| `ci-cd.yml` `deploy_fly` | push to `master` | Deploys to Fly.io, then tags `vX.Y.Z` and publishes a GitHub Release from the What's New entry (see [DEPLOYMENT.md](DEPLOYMENT.md)) |
| `sync-develop.yml` | push to `master` | Opens `ci/sync-develop-*` PR if `develop` lacks `master` commits |
| `npm-publish.yml` | `npm/llm-pricing-mcp/**` changed | Publishes the npm wrapper (own version) |
| `mcp-registry-publish.yml` | `server.json` changed | Updates the MCP registry entry |

- Merge the sync PR once CI passes. Each new sync PR closes older open ones.
- Rollback: revert on a `feature/*` branch and promote, or break-glass `flyctl deploy` (DEPLOYMENT.md).

## CI gates

Every PR to `develop`/`master` and every `master` push runs:

| Gate | Tool | Local equivalent |
|---|---|---|
| `test` | pytest + coverage (reported, not gated) | `pytest tests/ -q` |
| `lint` | flake8 (errors gate; style is `--exit-zero`) | `flake8 src tests --select=E9,F63,F7,F82` |
| `osv_scan` | OSV scanner on dependencies | — |
| `security` | bandit | `bandit -r src -q` |
| `secret_scan` | gitleaks, full history (`.gitleaks.toml`; old lines in `.gitleaksignore`) | `pre-commit run gitleaks --all-files` |

## Scanners and automation workflows (v1.86.0)

Additional to the five gates above; none of them is a deploy gate.

| Workflow / config | Runs | Does | How to handle |
|---|---|---|---|
| `.github/workflows/codeql.yml` | PR to `develop`/`master`, weekly (Mondays 05:23 UTC), `workflow_dispatch` | CodeQL code scanning for Python; results in the Security tab | Triage alerts; fix or dismiss with a reason |
| `.github/workflows/student-review.yml` | PR to `develop`/`master` opened, reopened or given a new commit | Sets the status `student-review`: waiting for a fork, passed for a branch of this repository | Review the change; the review sets the status of that commit |
| `.github/dependabot.yml` | Weekly | Version-update PRs for `pip` and `github-actions` against `develop`, minor and patch updates grouped into one PR per ecosystem; major bumps arrive as separate PRs | Review and merge like any PR (never auto-merged); keep `requirements.txt` and `pyproject.toml` in sync |
| `.github/workflows/refresh-ip-countries.yml` | The 3rd of each month, `workflow_dispatch` | Rebuilds `data/ip_countries.bin.xz` and opens `ci/refresh-ip-countries-*` against `develop`; a failed check leaves the file alone | Read the share of changed addresses in the body, merge |
| `.github/workflows/compliance-audit.yml` | Mondays 07:00 UTC (after price-audit), `workflow_dispatch` | Runs the repo-side checks (`scripts/compliance_repo_checks.py`: Dependabot, CodeQL, tracked files, replication check, checklist parser, version tests) and asks the service to run the weekly compliance audit with one `schedule` event; exits 0 without `ORCHESTRATOR_INTAKE_KEY` | Read the report on `/admin` (Compliance audit) or `GET /audit/reports/latest`; a failing check opens one approval in the queue |
| GitHub secret-scanning push protection | On push | Blocks pushes containing secrets | A manual GitHub UI setting (launch checklist LC-17), not code |

## Weekly speed test

`.github/workflows/speed-test.yml` runs Tuesdays 15:00 UTC (or `workflow_dispatch`) and is skipped until it is switched on. It spends money.

1. Make a separate API key for this test with each provider to time, and set a spending limit there too.
2. In the repository's Actions settings, add each key as a secret: `SPEED_TEST_ANTHROPIC_API_KEY`, `SPEED_TEST_OPENAI_API_KEY`, `SPEED_TEST_GOOGLE_API_KEY`, `SPEED_TEST_DEEPSEEK_API_KEY`, `SPEED_TEST_MISTRAL_API_KEY`. A provider without one is skipped, and the server's own keys are never used.
3. Add the variable `SPEED_TEST_MONTHLY_LIMIT_USD`, above 0 and at most 10.

- `python scripts/measure_speeds.py` lists the models and the highest possible cost, and sends nothing.
- Each run may spend a fifth of the limit, and a sixth run in a month is refused. The highest possible cost of a request is set aside before it is sent.
- Merge its PR (`ci/speed-test-*`) after reading the speeds in the body: low-latency recommendations can change.
- Add a new model to `MODELS` in the script by hand.
- To switch it off, delete the variable. Speeds go back to estimates after 35 days.

## Weekly price update

`.github/workflows/price-audit.yml` runs Mondays 06:00 UTC (or `workflow_dispatch`) and opens **one** PR,
`ci/weekly-price-update-<date>-<run>`. Parts and scripts: [LIVE_DATA_FETCHING.md](LIVE_DATA_FETCHING.md#weekly-price-audit).

1. Read **Prices that need your judgment** at the top of the PR. The same list is one comment on the rolling `price-drift` issue.
2. Read which parts were left out, and why.
3. Merge. The prices reach production with the next promotion.

| What you see | What it means | What to do |
|---|---|---|
| Not shown to customers, because we and the registry disagree | The price is withheld on every request | Fix `STATIC_PRICING` on a `feature/*` branch (below) |
| Moved by 50% or more | A registry-sourced price jumped in this PR | Read the provider's page before merging |
| Newly over 90 days old | No registry entry can confirm the price | Read the provider's page, then correct or re-date it |
| Left out | The part failed, or the full test suite failed with it | The run is red; its summary has the reason. The rest of the PR is good to merge |
| Waits for next week | The registry copy was refused, so parts that read it did not run | Read the refusal; nothing else to do |
| Not updated, old data kept | A source did not answer or sent odd data | Nothing; it is tried again next week. Exchange rates older than 7 days are served flagged stale |
| A who-can-use-it entry "last read" over 90 days ago | A warning under Newest models | Re-read the maker's page and update `src/services/model_access.py` |
| A small model added by the pickup without a size | A warning under Newest models | Read the maker's page and add it to `src/services/model_sizes.py` |

- **Tests:** the job runs the full suite before it opens the PR. It then starts `ci-cd.yml` on the branch, because
  GitHub starts no checks for a PR opened with `GITHUB_TOKEN`; deploy never runs on a branch.
- **Older PRs:** the job closes its own older weekly PRs (and their branches) when the new one covers every file in them.
  It leaves one open when anyone else added commits to it, or when it holds a part this week lacks.
- "The branch was pushed, but its pull request was not opened" in the log: open it by hand, or enable
  *Settings → Actions → Allow GitHub Actions to create and approve pull requests*.
- Try it without GitHub, in a clean checkout: `python scripts/weekly_price_update.py build --work /tmp/weekly`.

Fixing a drift issue:
- Confirm the provider's current price on its pricing page, not just the registry.
- Update `STATIC_PRICING` and `price_as_of` on a `feature/*` branch (patch bump).
- Run CLAUDE.md step 7; `withheld_for_drift` should drop and `confirmed_pct` must not.
- If the registry is wrong rather than the table, read the price on the provider's own page and record it with the date in `data/price_pages.json`; it is then served for 90 days. If the page has no price, leave the model withheld and note it on the issue.
- When a page announces a price for a later day, enter it under `next` in `data/price_pages.json`. It is served from that day. Check every model in the announcement, also one the page no longer lists: give that one its own page under `pages`.
- When a maker adds a model or changes a price, read its rules for long prompts and batch jobs on the maker's own page and enter them in `data/price_rules.json` beside the price. A rule stops applying when the price changes, and estimates then use the normal price.

## Dependency and security hygiene

- Dependencies: `requirements.txt` and `pyproject.toml` stay in sync; run `pip check` after changes.
- `osv_scan` failure blocks deploy: bump the package or pin a fixed version in the same PR.
- No fixed version exists, and the affected code is not used here: add a dated entry to `osv-scanner.toml`
  (advisory id, `effectiveUntil`, reason). The owner approves each one; delete it when the fix ships.
- bandit findings: fix, or add a justified `# nosec` on that line only.
- Secrets: env vars locally, `flyctl secrets set` in production. Never commit `.env`, `*.db`, keys.
- `.db` files (`pricing_history.db`, `billing.db`) are gitignored; never `git add -f` them.
- Off-site backups: Litestream replicates `billing.db`, `pricing_history.db` and `orchestrator.db`; restore steps are in [DEPLOYMENT.md](DEPLOYMENT.md#restore-from-the-litestream-replica).
- Doc and shell examples use `"$VAR"` references; gitleaks flags quoted placeholders.
- Optional local hooks: `pip install pre-commit && pre-commit install`
  (gitleaks, `no-commit-to-branch`, large files, merge conflicts, whitespace).

## Docs rules enforced by tests

| Rule | Test |
|---|---|
| No `**Version**:` header pinning a stale version in `docs/*.md` | `tests/test_version_consistency.py` |
| MCP tool counts match the registry | `tests/test_tool_registry.py` |
| Provider counts match the aggregator | `tests/test_new_providers.py` |
| `DEPLOYMENT.md` keeps the webhook-safety wording | `tests/test_webhook_ssrf_registration.py` |

| FAQ prices / limits match `src/services/tiers.py` and the settings; `/faq` is generated from `docs/FAQ.md` | `tests/test_support_faq.py` |

- Never hardcode the test count outside README's "passing tests" line.
- `static/whats-new/` and `docs/archive/` are historical; never rewrite old entries.
- After editing the nav, run `scripts/sync_nav.py` to restamp every `static/` page.
- After editing `docs/FAQ.md`, run `scripts/sync_faq.py` to regenerate `static/faq/index.html` (`--check` in CI).
- After editing `docs/legal/*.md`, run `scripts/sync_legal.py` to regenerate the legal pages (`--check` in tests). `docs/LAUNCH_CHECKLIST.md` is parsed by `scripts/launch_checklist.py` (`tests/test_launch_checklist.py`).

## Repo layout

| Path | Contents |
|---|---|
| `src/` | FastAPI app (`main.py`), `config/settings.py`, `models/`, `services/` (one `*_pricing.py` per provider) |
| `mcp/` | MCP server, transport and `tools/` |
| `agent/`, `rag/` | ReAct agent and its retrieval pipeline |
| `static/` | Browser UI pages (incl. `whats-new/`, `api-docs/`, `mcp-setup/`) |
| `data/` | Vendored price snapshot, `registry_models/`, `exchange_rates.json`, `quality_scores.json`, `speed_measurements.json`, `task_costs.json`, `price_pages.json`, `price_rules.json`, `ip_countries.bin.xz` |
| `scripts/` | Promotion, `weekly_price_update.py` and its part scripts, `sync_nav.py`, `sync_faq.py`, `sync_legal.py`, `check_replication.py`, `launch_checklist.py`, `quick_validate.py` (MCP STDIO smoke test) |
| `npm/llm-pricing-mcp/` | npm wrapper, versioned separately |
| `.claude/` | Phase agents, `/release-feature` skill, `release-feature.js` workflow |
| `docs/` | [INDEX.md](INDEX.md), [ARCHITECTURE.md](ARCHITECTURE.md); superseded docs in `archive/` |
| Root | `Dockerfile`, `fly.toml`, `server.json` (MCP registry), `CLAUDE.md`, `.env.example` |

Archived (historical, not current practice): [archive/BLUE_GREEN_DEPLOYMENT.md](archive/BLUE_GREEN_DEPLOYMENT.md),
[archive/DEPLOYMENT_IMPLEMENTATION.md](archive/DEPLOYMENT_IMPLEMENTATION.md),
[archive/MCP_INTEGRATION.md](archive/MCP_INTEGRATION.md),
[archive/MCP_VALIDATION_REPORT.md](archive/MCP_VALIDATION_REPORT.md).
