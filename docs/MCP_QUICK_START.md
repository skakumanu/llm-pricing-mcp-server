# MCP Quick Start

- **Version**: see `src/__init__.py`
- **Protocol**: MCP 2024-11-05, JSON-RPC 2.0
- **Tools**: 32 MCP tools (full table below; this is the one canonical reference)

## Connect

| Transport | Endpoint | Use when |
|---|---|---|
| HTTP | `https://llm-pricing-api.fly.dev/mcp?tools=short` (8 main tools) or `https://llm-pricing-api.fly.dev/mcp` (all 32) | Client supports remote servers (Cursor, VS Code, Claude Code, Claude Desktop connectors) |
| STDIO via npx | `npx -y llm-pricing-mcp` | STDIO-only client, or you need to pass a service key from Claude Desktop |
| STDIO local | `python mcp/server.py` | Offline or developing the server; always anonymous |

- Client-specific setup: [Claude Desktop](CLAUDE_INTEGRATION.md) · [Perplexity](PERPLEXITY_INTEGRATION.md) · [VS Code](VS_CODE_INTEGRATION.md)
- One-click "Add to Cursor / VS Code" buttons: [`/mcp-setup`](../static/mcp-setup/index.html) (deep links are best-effort; the JSON beside them always works)

## Try it over HTTP

```bash
curl -X POST https://llm-pricing-api.fly.dev/mcp -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"estimate_cost","arguments":{"model_name":"gpt-4o","input_tokens":1000,"output_tokens":500}}}'
```

- Swap the method for `initialize` (expect `protocolVersion: "2024-11-05"`) or `tools/list` (expect 32 entries, or 8 with `?tools=short` on the address).
- `GET /mcp` returns server info; a notification (no `id`) returns HTTP 204.

## Short list or every tool

| Address | The assistant sees |
|---|---|
| `https://llm-pricing-api.fly.dev/mcp?tools=short` | The 8 main tools: `recommend_model`, `compare_costs`, `estimate_cost`, `predict_cost`, `optimize_workload`, `get_all_pricing`, `get_pricing_trends`, `get_ide_pricing` |
| `https://llm-pricing-api.fly.dev/mcp` | All 32 tools, as before |

- Use the plain address with a service key, so the usage, budget and `dispatch` tools show too.
- To switch, change the address and reconnect. On the short list the server tells the assistant this at `initialize`.
- The setting changes only what is listed. `tools/call` runs any tool by name on both addresses.
- Any value other than `short` lists every tool.
- npx bridge: all tools by default; for the short list set `LLM_PRICING_MCP_URL` to the first address.
- Local STDIO server: all tools by default; for the short list set `LLM_PRICING_TOOLS=short`.

## npx bridge (STDIO, no clone)

```json
{ "mcpServers": { "llm-pricing": {
    "command": "npx", "args": ["-y", "llm-pricing-mcp"],
    "env": { "LLM_PRICING_API_KEY": "<your-service-key>", "LLM_PRICING_MCP_TIMEOUT_MS": "120000" } } } }
```

- Zero-dependency Node bridge to the HTTP endpoint; `env` is optional. See the [package README](../npm/llm-pricing-mcp/README.md).
- The key is sent as `x-api-key` and never logged. The timeout is only needed for `dispatch`.

## Local STDIO server

```bash
git clone https://github.com/skakumanu/llm-pricing-mcp-server.git && cd llm-pricing-mcp-server
python -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
echo '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | python mcp/server.py
```

- Works offline on bundled static pricing. Live refresh, `check_price_drift` and `ask_agent` need network.
- Anonymous only: key-gated and operator tools refuse, `dispatch` returns `dispatch_requires_hosted_mcp` and `support_chat` returns `support_requires_hosted_mcp`.

## Access levels

| Level | Count | Credential | Refusal without it |
|---|---|---|---|
| Public | 19 | none | — |
| Identity-aware | 1 (`support_chat`) | optional: your service key makes answers about your own account possible | none (anonymous callers get general answers); STDIO: `support_requires_hosted_mcp` |
| Service key | 7 + `dispatch` | your key from `POST /billing/signup`, as `x-api-key` or `Authorization: Bearer` | `customer_key_required`; another org's `org_id` gives `org_mismatch` |
| Operator | 4 | server operator's `MCP_API_KEY` | `operator_key_required` (also for the chat agent and STDIO) |

- Service-key tools act only on that key's org; `support_chat` can only ever read the calling key's own account.
- Refusals are `success: false` tool results, not JSON-RPC errors.

## Tool reference (32)

| Tool | Required | Key optional | Access |
|---|---|---|---|
| `get_all_pricing` | — | `detail` (`short`/`full`), `provider`, `model_contains`, `max_size_billion`, `currency`, `country` | public |
| `estimate_cost` | `model_name`, `input_tokens`, `output_tokens` | `thinking_tokens`, `cached_input_tokens`, `batch`, `requests`, `per`, `currency`, `country` | public |
| `compare_costs` | `model_names[]` (1–50), `input_tokens`, `output_tokens` | `thinking_tokens`, `cached_input_tokens`, `batch`, `requests`, `per`, `client`, `currency`, `country` | public |
| `predict_cost` | `prompt` | `task_type`, `top_n`, `cache_hit_ratio`, `thinking_tokens`, `batch`, `effort`, `require_vision`, `include_restricted` | public |
| `optimize_workload` | `workloads[]` | `client`, `monthly_budget_usd`, `min_quality_score`, `include_restricted` | public |
| `recommend_model` | `description` | `client`, `task_type`, `max_cost_per_1m_tokens`, `min_quality_score`, `max_size_billion`, `monthly_budget_usd`, `include_restricted` | public |
| `check_price_drift` | — | `threshold_pct`, `provider`, `limit` | public |
| `get_data_quality` | — | — | public |
| `get_performance_metrics` | — | `provider`, `include_cost` | public |
| `get_use_cases` | — | `provider`, `currency` | public |
| `get_ide_pricing` | — | `provider`, `max_monthly`, `inline_only` | public |
| `get_pricing_history` | — | `model_name`, `provider`, `days` | public |
| `get_pricing_trends` | — | `days`, `limit` | public |
| `get_pricing_export_url` | — | `format`, `model_name`, `provider`, `days` | public |
| `register_price_alert` | `url` | `threshold_pct`, `provider`, `model_name` | public; returns a one-time `alert_token`; a service key links it to your account |
| `manage_price_alert` | `action` (`view`/`delete`), `alert_token` | — | public; the token is the credential |
| `ask_agent` | `message` | `conversation_id`, `autonomous` | public; a service key links the chat to your account |
| `get_telemetry` | — | `include_details`, `limit` | public |
| `get_cache_stats` | — | — | public |
| `support_chat` | `message` | `conversation_id` | identity-aware; hosted only |
| `record_usage` | `model_name`, `input_tokens`, `output_tokens` | `org_id`, `session_id`, `occurred_at`, `cached_input_tokens`, `effort`, `task_finished` | service key |
| `import_session_usage` | `session_id`, `entries[]` | `org_id` | service key |
| `get_usage_summary` | — | `org_id`, `days` | service key |
| `analyze_session_usage` | `session_id` | `org_id` | service key |
| `register_budget_alert` | `url`, `threshold_usd` | `org_id`, `period_days` | service key |
| `list_budget_alerts` | — | — | service key |
| `delete_budget_alert` | `alert_id` | — | service key |
| `dispatch` | `prompt` or `messages` | `system`, `model`, `max_tokens`, `dispatch` | service key; hosted only |
| `list_price_alerts` | — | — | operator |
| `delete_price_alert` | `alert_id` | — | operator |
| `list_conversations` | — | `limit` | operator |
| `delete_conversation` | `conversation_id` | — | operator |

## `get_all_pricing`: short by default

- With no arguments it lists every model once, grouped by provider, as `input / output` price per 1M tokens. It fits in one answer for assistants such as Claude Code, which accepts 25,000 tokens by default.
- `*` after a price means it has not been checked recently. `approved_organizations_only` names restricted models. Coding-tool plans are named without a token price; `get_ide_pricing` has their monthly prices.
- `detail: "full"` returns every field of every model: cached price, context window, speed, use cases, price source and date. Add `provider` or `model_contains`, because the whole catalogue in full is more than most assistants accept.
- **Behaviour change (v1.109.0):** the full answer used to be the default. If your program reads `models` from this tool, pass `detail: "full"`, or use `GET /pricing`, which has not changed.

## Models sold by several providers

`estimate_cost` and `compare_costs` price a model at its cheapest provider for your token counts. When more than one provider sells it, `provider_options` lists each one's cost, cheapest first. With a recognised `client`, `compare_costs` uses the cheapest provider that client can run.

## What an estimate counts

- `estimate_cost` and `compare_costs` price one request. A prompt long enough for the maker's higher prices gets them: more than 100,000 tokens on Claude Haiku 5.5, for example.
- `thinking_tokens` are billed as output. `cached_input_tokens` is the part of the input that was sent before. `batch` uses the maker's batch prices.
- `assumes` says in plain words what the figure counts and leaves out. We never make up a number of thinking tokens.
- `predict_cost` counts 30% more tokens for Claude 4.7 and later, as Anthropic's pricing page says.
- Long prompt and batch prices are known for models whose rules we have read on the maker's own page (Anthropic, OpenAI, Google and xAI).

## A cost a day, a month or a year

Give `estimate_cost` or `compare_costs` the tokens of one request, plus `requests` and `per` (`hour`, `day`, `week`, `month` or `year`). `over_time` holds what that costs a day, a month (30 days) and a year, and `answer` says the same in words.

## How `recommend_model` picks

- Pass the user's own words as `description`. `answer` is the same short answer that `npx -y llm-pricing-mcp pick`, `GET /pick` and the website chat give, so show that first. `pick` holds it as figures.
- **Coding:** one published coding test, with an effort level: the cheapest within 10% of its top score.
- **Demanding work**, such as research or contracts: the top quality score. That is a rule of thumb, not a test.
- **Other work, no limit:** the cheapest model within 10% of the top quality score.
- **`max_cost_per_1m_tokens`:** the highest score at that price or less.
- **`min_quality_score`:** the cheapest that scores that much, also when you set a price limit too.
- `reason` says which rule applied. A model with no quality score is named only when no match has one.
- **Behaviour change (v1.117.0):** it used to rank by quality per dollar, which let very small models win on price alone.

## Client-aware recommendations

`min_quality_score` runs 0-100 on half the Epoch Capabilities Index by Epoch AI (CC BY 4.0): GPT-5 is 75, and in December 2026 the best models are near 87.

Models that only organizations approved by their maker can use, such as Claude Mythos, are left out of `recommend_model`, `optimize_workload` and `predict_cost`. Pass `include_restricted: true` if your organization has that approval.

For small language models, pass `max_size_billion: 15` (or less) to `get_all_pricing` or `recommend_model`. Sizes are total parameters, read on each maker's page and recorded for small models only. A model without a recorded size is left out, which does not mean it is large.

`recommend_model`, `optimize_workload` and `compare_costs` take a `client` argument naming the tool you run, so the answer only names models that tool can run.

- **Recognised clients:** Claude Code, Claude Desktop / claude.ai, Cursor, GitHub Copilot, Windsurf, Cline, Continue, Zed, JetBrains AI, Gemini CLI, Codex CLI, Aider, Amazon Q Developer, ChatGPT desktop. Ids: `claude_code`, `claude_desktop`, `cursor`, `github_copilot`, `windsurf`, `cline`, `continue`, `zed`, `jetbrains_ai`, `gemini_cli`, `codex_cli`, `aider`, `amazon_q`, `chatgpt_desktop`. Names are case- and separator-insensitive (`Claude Code`, `claude-code`, `claude_code`).
- **Restrict, then rank.** A recognised client cuts the candidate set to its models first; the usual ranking (and the preference for the client's own subscription plan) then applies inside it. `compare_costs` still prices every model you name and only flags each one `runnable_in_client`.
- **Fixed vs open menus.** Claude Code, Claude Desktop, Gemini CLI, Codex CLI, ChatGPT desktop and Amazon Q Developer have a fixed vendor menu; Cursor, GitHub Copilot, Windsurf and JetBrains AI are matched by whole provider (their own plans plus the vendors their model pickers expose). Cline, Continue, Zed and Aider take any API key, so every per-token model counts (never another tool's subscription plan) and the response says the menu is open.
- **Override order:** explicit `client` > legacy `ide_context` (a deprecated alias of `client`) > the client inferred from the MCP handshake > none. On the hosted server `initialize` returns an `Mcp-Session-Id` header; a client that echoes it has its `clientInfo.name` used when `client` is omitted (best effort, in memory, lost on a server restart; STDIO infers from the same handshake). With nothing given or inferred you get the unfiltered ranking plus a note.
- **Unknown client:** unfiltered result plus a note listing the recognised names. If nothing the client can run satisfies your filters you get `error_code: no_runnable_model_for_client`.
- **Response fields:** `applied_client`, `client_source` (`explicit`, `inferred`, `none`), `client_as_of` (when the hand-maintained client table was last checked) and `client_note`.
- **Behaviour change (v1.85.0):** `ide_context` used to only boost your IDE's own plan; a recognised value now restricts the candidates. The REST router (`POST /router/recommend`, `/router/recommend/stream`) takes the same `client` field and behaves the same way.

## `support_chat`

- The customer support assistant for this service (plans and prices, sign-up, upgrade/cancel, invoices, service keys, rate limits, MCP/REST how-to, data accuracy). Same agent as Support mode on `/chat`.
- Answers only from the published [FAQ](FAQ.md) (`/faq`), the plan catalogue and, when your service key is on the connection, your own account (plan, payment status, rate limit, key preview, 30-day savings). It says "I don't know" rather than inventing a price, policy or response time.
- Never reveals or repeats a key, never sees another customer's data, never changes billing. Refunds, credits, disputes, failed payments, a lost key without the current key, bug/feature/security reports and "talk to a human" are escalated to the owner; the result carries `escalation.reference` (`orc_…`) and you can ask for its status later.
- Per-caller daily LLM allowance by tier (anonymous strictest); a cap hit returns `fallback: "spend_cap"` with FAQ links instead of an LLM answer. Pass back `conversation_id` to continue; only ids the tool minted are accepted.
- STDIO refuses with `support_requires_hosted_mcp` (a local process has no identity to be aware of).

## `dispatch`

- Runs a chat request through the dispatch gateway, like `POST /v1/chat/completions` with a `dispatch` object. Returns the completion, `usage` and `dispatch_receipt`.
- **Makes a real model call billed to your own provider keys**, stored once per org with `POST /dispatch/keys`.
- Text-only, single choice, non-streaming. Shares one per-customer rate limit with HTTP dispatch.
- Refusals: `dispatch_requires_api_key` (anonymous or operator key), `dispatch_requires_hosted_mcp` (STDIO), plus HTTP's codes (`no_eligible_candidate`, `budget_hard_stop`, ...).
- Failover can outlast the bridge's 30 s default. Set `LLM_PRICING_MCP_TIMEOUT_MS=120000` and cap with `dispatch.failover.timeout_ms` / `max_attempts`.

## Troubleshooting

| Issue | Fix |
|---|---|
| No output from the STDIO server | Expected: it waits for JSON-RPC on stdin |
| `ModuleNotFoundError` (STDIO) | Run from the repo root with the venv active |
| `Model not found` | Call `get_all_pricing` for valid names |
| `-32601` error | Unknown JSON-RPC method |

Tests: `pytest tests/test_mcp_http.py -q`. More in [MCP_TESTING.md](MCP_TESTING.md).
