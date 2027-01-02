# LLM Pricing MCP Server

[![CI/CD Pipeline](https://github.com/skakumanu/llm-pricing-mcp-server/actions/workflows/ci-cd.yml/badge.svg?branch=master)](https://github.com/skakumanu/llm-pricing-mcp-server/actions/workflows/ci-cd.yml?query=branch%3Amaster)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

**Know which model and effort level to use before you spend.** Compare price and quality across 30 LLM providers, see what a coding task cost at each effort level in a published test, then check the choice on your own work.

**Live at**: https://llm-pricing-api.fly.dev · **API reference**: [/api-docs](https://llm-pricing-api.fly.dev/api-docs) · **Swagger**: [/docs](https://llm-pricing-api.fly.dev/docs)

---

## Before you spend: compare models and effort levels

One command, with no sign-up and no key. It needs [Node.js](https://nodejs.org) 22.23.4 or newer:

```bash
npx -y llm-pricing-mcp pick
```

<!-- command output: tests/test_npm_pick.py checks it -->
```text
For a coding task

  Start with claude-opus-5-6 at low effort: $1.28 an attempt, score 56.2
  (the cheapest within 10% of the top score)

Paying more only helps in these steps:

     COST   SCORE  MODEL              EFFORT
     $0.27  7.9    gemini-helium      low
     $0.28  9.7    claude-sonnet-5-5  low
     $0.37  15.0   claude-sonnet-5-5  medium
     $0.40  33.1   gpt-6.2-sol        low
     $0.48  42.1   claude-sonnet-5-6  low
     $0.59  46.6   claude-sonnet-5-6  medium
     $0.96  49.5   claude-sonnet-5-6  high
  >  $1.28  56.2   claude-opus-5-6    low
     $3.12  57.6   claude-opus-5-6    xhigh

The other 34 of 43 combinations cost as much or more without scoring higher.

Source: FrontierCode 2.0, agentic coding tasks in real open-source projects. Test by Cognition, results published by Anthropic, 2026-12-21.
https://www.anthropic.com/claude-opus-5-6-and-sonnet-5-6
One test, 9 models. Cost is one attempt, finished or not; score is out of 100.
Anthropic makes some of the models in this test.
Your own tasks will cost something else, and other kinds of work may rank differently.
```

- Set a limit with `--max-cost 1` or `--min-score 45`.
- Or type what you want to do, such as `pick fix a python bug` or `pick write a sales email`. The answer says how it read your words and which figures it used. The words stay on your computer; the server only gets the kind of work they name and your limits.
- `pick 3d` links to two public boards that test 3D work and lists what the models cost. It picks no model, because this data has no 3D test results.
- `pick general` compares price and quality for other kinds of work. It gives no effort level, because the published costs cover coding only.
- `pick small` does the same for small language models, up to 15 billion parameters, and shows each one's size (from npm 1.6.0).
- For other work, `pick` starts with quality when a wrong answer is costly, such as research or contracts, and with cost for everyday work, such as emails or translation. That is a rule of thumb, not a test, and the answer says so.

For an answer about your own task, ask the pricing chat:

```bash
npx -y llm-pricing-mcp ask "which model should I use for deep research, and why?"
```

`ask` sends your question to the server, where an AI model answers it from the same prices and scores, so check what matters. Questions and answers are stored for up to 90 days, and there is a daily limit. It needs no key.

To let Claude Code, GitHub Copilot in VS Code and Cursor pick a model for each piece of work:

```bash
npx -y llm-pricing-mcp auto-pick
```

`auto-pick` writes small setup files from the same figures (from npm 1.7.0). It shows its plan, asks before it writes, and `--undo` removes them. [What each tool does with them](npm/llm-pricing-mcp/README.md#let-your-coding-tool-pick-the-model).

The same figures are on the API, also without a key:

```bash
curl "https://llm-pricing-api.fly.dev/pick?task=fix+a+python+bug"   # the same answer as npx -y llm-pricing-mcp pick
curl "https://llm-pricing-api.fly.dev/performance?provider=anthropic"
```

Part of the answer for one model, read on Dec 25, 2026:

<!-- live sample: tests/test_front_page.py checks it against data/task_costs.json -->
```json
{ "model_name": "claude-sonnet-5-6", "quality_score": 84.5,
  "cost_per_input_token": 0.000002, "cost_per_output_token": 0.00001,
  "task_costs": [ { "test": "FrontierCode 2.0", "levels": [
      { "effort": "low", "cost_usd": 0.48, "score": 42.1 },
      { "effort": "medium", "cost_usd": 0.59, "score": 46.6 },
      { "effort": "high", "cost_usd": 0.96, "score": 49.5 },
      { "effort": "xhigh", "cost_usd": 1.61, "score": 52.1 },
      { "effort": "max", "cost_usd": 3.79, "score": 52.0 }
  ] } ] }
```

In this test, `max` cost more than twice as much as `xhigh` and scored no higher.

- `cost_usd` is one attempt at a task, finished or not. `score` is how well the attempts met the task, in percent.
- The figures come from one coding test, FrontierCode 2.0 by Cognition, with results [published by Anthropic](https://www.anthropic.com/claude-opus-5-6-and-sonnet-5-6) on Dec 21, 2026. They cover 9 models and say nothing about other kinds of work.
- Other models show price, and a quality score where [Epoch AI](https://epoch.ai/eci) publishes one.

Prefer a page? [Compare models side by side](https://llm-pricing-api.fly.dev/compare).

---

## After you spend: check the cost per finished task

![Bar chart of sample data. One attempt costs $0.80 at medium effort and $1.08 at high effort. One finished task costs $1.60 at medium effort and $1.20 at high effort.](docs/images/cost-per-finished-task.svg)

The cheaper attempt can cost more per finished task, because a failed attempt still costs money. Here is part of a sample answer from `get_usage_summary`. **The usage is made up**: 10 tasks at each effort level, priced at $2 per million input tokens and $10 per million output tokens.

<!-- sample: tests/test_front_page.py recomputes this answer -->
```json
{ "tasks": {
    "finished": 14, "unfinished": 6, "not_marked": 0,
    "by_model": [
      { "models": ["claude-sonnet-5-6"], "effort": "high", "finished_tasks": 9, "unfinished_tasks": 1,
        "total_cost_usd": 10.8, "has_estimated_usage": false, "cost_per_finished_task_usd": 1.2 },
      { "models": ["claude-sonnet-5-6"], "effort": "medium", "finished_tasks": 5, "unfinished_tasks": 5,
        "total_cost_usd": 8.0, "has_estimated_usage": false, "cost_per_finished_task_usd": 1.6 }
    ] } }
```

To see your own numbers:

1. Get a free service key on the [sign-up page](https://llm-pricing-api.fly.dev/billing).
2. Report the token counts of each model call with the `record_usage` tool or `POST /usage`. Use one `session_id` per task, and send `task_finished` on its last call.
3. Ask for `get_usage_summary`, or call `GET /usage/summary`.

```bash
curl -X POST https://llm-pricing-api.fly.dev/usage \
  -H "x-api-key: <your-service-key>" -H "Content-Type: application/json" \
  -d '{"model_name": "claude-sonnet-5-6", "input_tokens": 360000, "output_tokens": 36000,
       "session_id": "task-1", "effort": "high", "task_finished": true}'
```

The summary stays empty until your tool or script reports its calls. Nothing is tracked by itself.

---

## What it does

It offers **32 MCP tools**, a REST API and browser UIs over pricing data from **30 LLM providers**.

- **Prices that show their source**: each price is marked `provider` (confirmed with the provider) or `registry` (taken from [LiteLLM's open price list](https://github.com/BerriAI/litellm)). A `provider` price is withheld when that list has the same model at a price more than 5% away, unless we read it on the provider's own page in the last 90 days. See the [live counts](https://llm-pricing-api.fly.dev/data-quality).
- **Routes, not just quotes**: picks a model by cost *and* quality for your task.
- **Executes**: the dispatch gateway runs the best eligible model on your own provider keys.
- **Tracks real spend**: records usage, analyzes sessions, fires budget alerts.
- **Price alerts**: webhooks on price changes, self-managed with an `alert_token`.
- **Local currency**: optional `currency` / `country` on pricing and estimates (13 currencies).
- **Pay per use or run it yourself**: the [calculator](https://llm-pricing-api.fly.dev/calculator#run-it-yourself) shows how busy your own machine must be to cost less than a small model's price per use.
- **Many surfaces**: MCP (STDIO + HTTP), REST, chat agent, calculator / compare / history UIs, billing dashboard, FAQ (`/faq`), published legal pages and security statement (`/terms`, `/privacy`, `/refunds`, `/dpa`, `/subprocessors`, `/security`).
- **Customer support**: a grounded support assistant (Support mode on `/chat`, `support_chat` MCP tool) that knows the FAQ, the plan catalogue and your own account, and escalates anything it cannot do to the owner with a reference.
- **Retired providers**: Anyscale (2026-10)

---

## Quick start

**Claude Desktop (remote, no install)**: open **Settings → Connectors → Add custom connector** and paste:

```
https://llm-pricing-api.fly.dev/mcp?tools=short
```

- That address shows your assistant the 8 main tools. For all 32 (price history, alerts, usage and more), leave out `?tools=short`.
- Claude Desktop ignores a `url` entry in `claude_desktop_config.json`; that file only launches local commands.
- A connector sends no custom headers. For tools that need your service key, use the npx bridge below.

**npx bridge (STDIO, no clone, no Python)**: add to `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "llm-pricing": {
      "command": "npx",
      "args": ["-y", "llm-pricing-mcp"],
      "env": { "LLM_PRICING_API_KEY": "<your-service-key>" }
    }
  }
}
```

- `LLM_PRICING_API_KEY` is optional; it is forwarded as `x-api-key`. Options are in [npm/llm-pricing-mcp/README.md](npm/llm-pricing-mcp/README.md).
- Other clients (Cursor, VS Code, Claude Code): [docs/MCP_QUICK_START.md](docs/MCP_QUICK_START.md) · Claude details and troubleshooting: [docs/CLAUDE_INTEGRATION.md](docs/CLAUDE_INTEGRATION.md).

**Run locally** (Python 3.11):

```bash
pip install -r requirements.txt
uvicorn src.main:app --reload --port 8000   # REST + POST /mcp; STDIO server: python mcp/server.py
```

---

## MCP tools

All 32 tools are listed over `POST /mcp` and STDIO. MCP protocol version `2024-11-05`.

Assistants choose better from a short list, so `POST /mcp?tools=short` lists only the 8 main tools: `recommend_model`, `compare_costs`, `estimate_cost`, `predict_cost`, `optimize_workload`, `get_all_pricing`, `get_pricing_trends` and `get_ide_pricing`. The setup instructions use that address. Existing setups on the plain address keep all 32. For the local STDIO server, set `LLM_PRICING_TOOLS=short`.

| Group | Tools |
|---|---|
| Pricing and estimates | `get_all_pricing`, `estimate_cost`, `compare_costs`, `predict_cost`, `get_performance_metrics`, `get_use_cases`, `get_ide_pricing`, `get_pricing_export_url` |
| Routing | `recommend_model`, `optimize_workload`, `get_cache_stats` |
| Data quality | `check_price_drift`, `get_data_quality` |
| History | `get_pricing_history`, `get_pricing_trends`, `get_telemetry` |
| Price alerts | `register_price_alert`, `manage_price_alert`, `list_price_alerts`, `delete_price_alert` |
| Usage and budget | `record_usage`, `get_usage_summary`, `analyze_session_usage`, `import_session_usage`, `register_budget_alert`, `list_budget_alerts`, `delete_budget_alert` |
| Agent, support and dispatch | `ask_agent`, `support_chat`, `list_conversations`, `delete_conversation`, `dispatch` |

Pass `client` (e.g. `Claude Code`, `cursor`, `github copilot`, `cline`) to `recommend_model`, `optimize_workload`, `compare_costs` or `POST /router/recommend` and the answer is restricted to models that tool can run before ranking; on the hosted MCP server it is inferred from the handshake when omitted, and an explicit value always wins. Recognised clients and the override order are in [docs/MCP_QUICK_START.md](docs/MCP_QUICK_START.md#client-aware-recommendations).

The chat agent binds 27 of the 32 MCP tools (all except `ask_agent`, `support_chat`, `get_telemetry`, `get_cache_stats` and `dispatch`).

---

## Key features

### Dispatch gateway
- Add a `dispatch` policy to `POST /v1/chat/completions`. The best eligible model runs for real and you get a `dispatch_receipt` with the chosen model, reason, actual cost and savings.
- Objectives: `balanced`, `cheapest`, `best_quality`, `lowest_latency`, `pinned`. `lowest_latency` ranks measured speeds only; until a candidate has one it picks as `balanced` does. Models open only to approved organizations, such as Claude Mythos, are skipped unless you set `include_restricted` or name one in `pinned_model` or `allow`. Failover never drops below your `min_quality_score`.
- Supports `stream: true` (OpenAI-format SSE; the receipt arrives in the final chunk).
- Text-only, single-choice. `tools`, `n > 1` and image parts are rejected up front, with the feature named.
- Also available as the `dispatch` MCP tool. Executable providers are listed at `GET /dispatch/providers`.

### Stored provider keys
- Store each provider key once per org with `POST /dispatch/keys`. After that, callers need only their service key.
- Keys are AES-256-GCM-encrypted at rest and never returned; listings show only a last-4 fingerprint.
- A per-request `X-Provider-Key-<Provider>` header still overrides the stored key.

### Price alerts with `alert_token`
- Registering a price alert returns a one-time `alert_token`. It is stored only as a hash and nobody can recover it.
- View or delete your alert with no account: `POST /pricing/alerts/self/view` or `/self/delete` with the token in the JSON body, or the `manage_price_alert` tool.
- Listing or deleting *all* alerts is operator-only.

### Webhook SSRF guard
- Webhook URLs must be **public https**. Private, loopback, metadata and unresolvable hosts are refused with 422 `invalid_webhook_url`.
- The URL is checked at registration and again at every delivery, connecting only to the checked IP; redirects are never followed.
- Older alerts that break the rules are kept but skipped at delivery.
- `WEBHOOK_ALLOW_PRIVATE_TARGETS` is for local development only; never set it in production.

### Cost estimation
- `POST /cost-estimate` (one model) and `POST /cost-estimate/batch` (1–50 models). No key needed; requests are rate-limited. A model sold by several providers is priced at the cheapest, and `provider_options` lists them all.
- `predict_cost` and `scripts/audit_repo.py` estimate the cost of a workload or a codebase's LLM call sites.

### Data quality
- `GET /data-quality` gives one trust score, `confirmed_pct`, plus counts of drift-withheld, never-priced and stale models.
- Every price carries `price_source_kind`: `provider` (confirmed with the provider) or `registry` (taken from LiteLLM's open price list and not confirmed with the provider). `provider_confirmed` and `registry_sourced` count each kind.
- `price_page_url` links a price to the provider's own pricing page, with `price_page_read_on`, the day we read it there. A price without them has not been seen on such a page.
- The drift check compares prices with that same list, so it can catch a wrong `provider` price for a model on the list, but not a mistake in the list. A price read on the provider's own page in the last 90 days is kept when the list disagrees. `check_price_drift` gives per-model detail.

### Quality scores
- `quality_score` (0-100) is half a model's Epoch Capabilities Index, which Epoch AI fits from more than 50 public benchmarks. GPT-5 is 75. `quality_source` names the result and its date; a model the index doesn't cover has no score.
- Data: Epoch AI, 'Capabilities & benchmarking', published at [epoch.ai](https://epoch.ai/benchmarks), under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

### Speeds
- `latency_ms` and `throughput` are estimates, and never rank a model, until `speed_source_kind` is `measured`. A measured speed carries `speed_measurement`: the date and how many requests were timed.
- `task_costs` is what one attempt at a task cost at each effort level in a published test, with its source. Compare only within the same test. It never ranks a model, and it disappears when the model's price changes, until someone reads the source again.
- The weekly speed test is off until its owner sets a spending limit and keys: [how it works](docs/HOUSEKEEPING.md#weekly-speed-test).

### Usage and budget
- `POST /usage` records actual spend. `GET /usage/summary` and `GET /usage/session/{session_id}` analyze it.
- Send `task_finished` on the last call of a `session_id`, and `effort` if you know it, and the summary shows what each finished task really cost, by model and effort level. Failed attempts count towards that cost, and sessions nobody marked are left out. Only your organisation's key or the operator's key can read it.
- Budget alerts (`POST /usage/alerts`) fire a webhook at a threshold; `hard_stop: true` also blocks dispatch for your org.

### Customer support and plans
- Support mode on [/chat](https://llm-pricing-api.fly.dev/chat?mode=support) and the `support_chat` MCP tool answer plan, billing, key, rate-limit and how-to questions only from the published [FAQ](https://llm-pricing-api.fly.dev/faq) (`docs/FAQ.md`), the plan catalogue (`GET /billing/config`) and, with your service key, your own account. No invented prices, policies or response times.
- Everything outside its authority (refunds, credits, disputes, failed payments, a lost key without the current key, bug/feature/security reports, "talk to a human") becomes an escalation in the owner's operator-only queue with a reference; `POST /support/escalations/status` returns the owner's reply.
- Plans describe only what is implemented: rate limit, support assistant allowance and escalation priority. Upgrade and Manage Billing work when Stripe is configured; `POST /billing/key/rotate` rotates a key with the current one; `GET /billing/account/export` downloads everything held about your organisation (including the price alerts and chats you made with your key) and `POST /billing/account/delete` (body `{"confirm": "DELETE", "org_id": ...}`) irreversibly erases it, ends any Stripe subscription and opens a refund review when you delete inside the 14-day window (v1.87.0); service keys are stored only as a SHA-256 hash; the Stripe webhook handles failed renewals (14-day grace, then the free limit), refunds and disputes, and ignores duplicate deliveries.
- Legal pages (v1.86.0): [/terms](https://llm-pricing-api.fly.dev/terms), [/privacy](https://llm-pricing-api.fly.dev/privacy), [/refunds](https://llm-pricing-api.fly.dev/refunds), [/dpa](https://llm-pricing-api.fly.dev/dpa), [/subprocessors](https://llm-pricing-api.fly.dev/subprocessors) are generated from `docs/legal/*.md` (`scripts/sync_legal.py`), linked from the site footer, `/billing` and `/faq`, and show a draft notice until the owner turns on `LEGAL_PAGES_LIVE` and every placeholder is replaced. Paid checkout stays disabled until then; the Stripe customer portal is unaffected. Refunds: full within 14 days of the first payment, pro-rated after, every request reviewed by the owner via the support assistant. [/security](https://llm-pricing-api.fly.dev/security) states what the service does and does not have (no SOC 2, ISO 27001 or third-party penetration test). The pre-launch list is [docs/LAUNCH_CHECKLIST.md](docs/LAUNCH_CHECKLIST.md).
- Spend: per-caller daily LLM caps by tier (anonymous strictest) under the orchestrator's global monthly ceiling; a cap hit returns a non-LLM fallback with FAQ links. Every support action leaves an operator-only, append-only record.

<details>
<summary><strong>For people who run their own server</strong>: orchestrator, compliance audit and document agent</summary>

### Orchestrator core (operator-only)
- One place where the operator's inbound work (GitHub issues/PRs, the weekly price audit, owner requests) is accepted exactly once, routed by trigger class and owner-applied labels only, and held at human checkpoints.
- `/orchestrator/*` plus an Orchestrator block on `/admin`: approval queue, parked runs, run log (CSV), global pause, per-workflow mode, budgets. Nothing merges, moves money or sends anything without a recorded approval.
- The SDLC pipeline is wrapped as an owner checkpoint: the queue shows the exact `/release-feature` command; the PR it opens completes the run and posts one status comment on the issue.

### Compliance audit (operator-only, v1.88.0)
- A weekly (Mondays 07:00 UTC, `compliance-audit.yml`) and on-demand mechanical audit of the whole system: legal placeholders and the legal-live gate, Litestream coverage of every database, production secret presence (names only), version consistency, data-quality regression against the previous report, the weekly price audit, orchestrator budget, service-key hashing, Stripe reconciliation when `STRIPE_AUDIT_KEY` is set, and the launch checklist's "done" items. It is report-only (changes nothing audited), makes no legal-compliance claim, and opens an owner approval only when a check fails.
- `POST /audit/run`, `GET /audit/reports`, `GET /audit/reports/{id}` (`latest` alias) and a Compliance audit panel on `/admin`. Reports hold counts, file and setting names and opaque prefixes, never emails, keys or Stripe ids.

### Document agent (operator-only, v1.89.0)
- Owner-requested decks, one-pagers, release briefs and status reports from a closed four-type catalogue (`release_notes_brief`, `pricing_comparison_deck`, `pricing_one_pager`, `internal_status_report`). Every figure comes from a product data call made during the generation and is recorded in a provenance manifest; every number in the text is cross-checked against it (untraceable numbers are removed and counted); each price carries its `price_as_of` and a status label, and models without a usable price show "price not available" and stay out of rankings and charts.
- `GET /documents/types`, `POST /documents/generate`, `GET /documents/artifacts`, `GET /documents/artifacts/{id}` and `.../download?format=html|md|pptx|docx` (self-contained printable HTML, Markdown, a PowerPoint deck with native tables, native charts and speaker notes, or a Word document with native tables and numbered notes; a deck also saves as a Word handout, a one-pager has no .pptx and answers 415), plus a Documents panel on `/admin`. One bounded drafting call per document (`claude-haiku-5-5` by default, `claude-sonnet-5-5` on request) with a labelled data-only fallback; each document waits for the owner's publish approval. Nothing is sent anywhere, no MCP tool exposes it, and customer-visible behaviour is unchanged.

</details>

---

## Access and keys

| Access | Who | What it unlocks |
|---|---|---|
| Public | Anyone | Pricing, estimates, data quality, history, registering a price alert, the chat agent, the support assistant in general mode: 19 public MCP tools + the identity-aware `support_chat` |
| Service key | You (free: `POST /billing/signup`) | Usage/budget tools and endpoints, router, `dispatch`, `/dispatch/keys`, `/billing/me`, `/billing/key/rotate`, `/billing/account/export`, `/billing/account/delete`; acts only on your own org, and `support_chat` / `POST /support/chat` can describe your own account |
| Operator key | Server operator (`MCP_API_KEY`) | Listing/deleting all price alerts and conversations, admin customer list and owner-side key rotation (`/admin/customers/{id}/key/rotate`), every `/orchestrator/*`, `/audit/*` and `/documents/*` route |
| Intake key | GitHub Actions executor (`ORCHESTRATOR_INTAKE_KEY`) | Only `POST /orchestrator/events`, `GET /orchestrator/runs/{id}/actions`, `POST …/actions/{aid}/result`; it carries the workflow's owner assertion for GitHub events, so treat it as a secret |

- Send keys as `x-api-key: <your-key>` (MCP also accepts `Authorization: Bearer <your-key>`).
- Tiers: Free 30 / Pro 120 / Enterprise 600 req/min. Full endpoint and auth map: [/api-docs](https://llm-pricing-api.fly.dev/api-docs).

---

## Configuration

Set via environment variables or `.env`. An unknown key in `.env` stops startup with an error naming it.

<details>
<summary><strong>All settings</strong></summary>

| Variable | Purpose |
|---|---|
| `AGENT_LLM_PROVIDER` / `AGENT_MODEL` | Chat agent backend: `anthropic` (default) or `openai` |
| `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` | Key for the chosen agent backend |
| `AGENT_DAILY_CAP_PER_CALLER_USD` / `AGENT_DAILY_CAP_USD` | Most the pricing chat may spend in a day (UTC) for one caller (0.25) and for everybody together (2.00); `0` turns the chat off |
| `MCP_API_KEY` | Operator key; protected endpoints are open when unset |
| `PROVIDER_KEY_ENCRYPTION_KEY` | Enables stored provider keys (unset = 503 on `/dispatch/keys`) |
| `WEBHOOK_SECRET` | HMAC-SHA256 signing for alert webhooks |
| `WEBHOOK_ALLOW_PRIVATE_TARGETS` | Local dev only: allow http/private webhook targets |
| `BILLING_DB_PATH` / `PRICING_HISTORY_DB_PATH` | SQLite file locations |
| `ORCHESTRATOR_DB_PATH` | Orchestrator SQLite file (runs, approvals, action records, spend, settings) |
| `ORCHESTRATOR_INTAKE_KEY` | Separate credential for the GitHub Actions executor; accepted on three routes only |
| `ORCHESTRATOR_RUN_RETENTION_DAYS` / `ORCHESTRATOR_IO_RETENTION_DAYS` | Orchestrator retention: rows (365) and redacted I/O summaries (90) |
| `SUPPRESSION_HASH_KEY` | Optional pepper (secret, held outside the database) for the account-deletion marker; unset = salt-only markers; back it up (v1.89.4) |
| `STRIPE_AUDIT_KEY` | Restricted read-only Stripe key (Customers, Subscriptions, Webhook Endpoints: read) for the compliance audit's Stripe reconciliation; unset = those checks report n/a (v1.88.0) |
| `AUDIT_LLM_SUMMARY` / `AUDIT_SUMMARY_MODEL` | Optional one-call executive summary of each audit report (default off; model `claude-haiku-5-5`); spend lands in the orchestrator ledger under `compliance_audit` |
| `AUDIT_REPORT_RETENTION_DAYS` / `AUDIT_ESCALATION_MAX_AGE_DAYS` / `AUDIT_STALE_PRICE_PCT_WARN` / `AUDIT_DISABLED_CHECKS` | Audit report retention (365), escalation age warning (7 days), stale-price warning (10 %), and a comma list of check ids reported as n/a "disabled" |
| `DOCS_DEFAULT_MODEL` / `DOCS_PREMIUM_MODEL` | Models for the document writer's one drafting call (`claude-haiku-5-5`, and `claude-sonnet-5-5` when a request sets `premium`); spend lands in the orchestrator ledger under `document_generate` (v1.89.0) |
| `DOCS_ARTIFACT_RETENTION_DAYS` / `DOCS_DATA_ONLY_DEFAULT` | Stored document artefacts are purged after this many days (30); `true` = templated prose and no model call unless a request says otherwise |
| `STRIPE_SECRET_KEY` / `STRIPE_WEBHOOK_SECRET` / `STRIPE_PRICE_ID_PRO` / `STRIPE_PRICE_ID_ENTERPRISE` | Paid tiers; checkout, portal and webhook stay 503 until set, and checkout also waits for the legal pages to be in force (`GET /billing/config` reports `checkout_disabled_reason`) |
| `LEGAL_PAGES_LIVE` | Marks the legal pages in force (default false). Even when true, a remaining `[PLACEHOLDER]` in `docs/legal/` keeps the pages draft and checkout disabled |
| `CONVERSATION_DB_PATH` / `CONVERSATION_RETENTION_DAYS` | Chats are stored in this SQLite file, per organisation when a service key was sent (`/app/data/conversations.db` on Fly, replicated) and purged after the retention days (90; `<= 0` disables). Unset path = in memory (v1.87.0) |
| `BILLING_REFUND_WINDOW_DAYS` | Full-refund window quoted by `/refunds` and the FAQ (14); policy copy, refunds are never automatic |
| `LITESTREAM_REPLICA_URL` / `LITESTREAM_ACCESS_KEY_ID` / `LITESTREAM_SECRET_ACCESS_KEY` | Fly secrets (process environment, not `.env`) that turn on continuous replication of the four production databases; restore steps in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md#restore-from-the-litestream-replica) |
| `BILLING_PAST_DUE_GRACE_DAYS` | Days a failed renewal keeps the paid tier before the account is served at the free limit (14) |
| `SUPPORT_ENABLED` | `false` turns the support assistant into a FAQ-and-escalation fallback (default `true`) |
| `SUPPORT_DAILY_CAP_ANONYMOUS_USD` / `_FREE_USD` / `_PRO_USD` / `_ENTERPRISE_USD` | Per-caller daily LLM allowance for support by tier (0.10 / 0.50 / 3.00 / 10.00) |
| `SUPPORT_MAX_ESCALATIONS_PER_DAY` | Escalations an identified customer may open per day (3; anonymous callers get 1) |
| `SUPPORT_FALLBACK_PRICE_PER_1M_IN_USD` / `SUPPORT_FALLBACK_PRICE_PER_1M_OUT_USD` | Price a support turn when `AGENT_MODEL` is not in the catalogue (3.0 / 15.0) |

</details>

Full list: `src/config/settings.py`. Production settings: [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

---

## Development and tests

```bash
pytest tests/ -q
```

- 5277 passing tests, CI/CD on every PR (test → lint → bandit → OSV → gitleaks → deploy); CodeQL and Dependabot run as additional scanners
- Git Flow: `feature/*` → `develop` → `master`. See [docs/CONTRIBUTING.md](docs/CONTRIBUTING.md).
- Internals, services, data stores and CI: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
- Deploys to Fly.io from `master` when all CI gates pass: [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

---

## Links

- [docs/INDEX.md](docs/INDEX.md): every doc
- [docs/archive/README.md](docs/archive/README.md): historical docs (blue-green deployment, MCP validation report)
- [/whats-new](https://llm-pricing-api.fly.dev/whats-new): release notes
- [/faq](https://llm-pricing-api.fly.dev/faq): plans, billing, keys, rate limits, how to get help
- [/terms](https://llm-pricing-api.fly.dev/terms) · [/privacy](https://llm-pricing-api.fly.dev/privacy) · [/refunds](https://llm-pricing-api.fly.dev/refunds) · [/dpa](https://llm-pricing-api.fly.dev/dpa) · [/subprocessors](https://llm-pricing-api.fly.dev/subprocessors) · [/security](https://llm-pricing-api.fly.dev/security): legal pages and security statement
- [/mcp-setup](https://llm-pricing-api.fly.dev/mcp-setup): MCP integration hub
- License: MIT, see [LICENSE](LICENSE)
