# llm-pricing-mcp

A zero-dependency STDIO bridge to the [LLM Pricing MCP server](https://github.com/skakumanu/llm-pricing-mcp-server). It gives you drift-verified pricing, cost and quality model routing, and usage tracking across 30 LLM providers, as 32 MCP tools.

- Reads JSON-RPC from stdin, forwards it to `https://llm-pricing-api.fly.dev/mcp`, and writes replies to stdout.
- Needs only Node: no Python, no clone, no local pricing data.
- **Node 22.23.4+, 24.22.1+ or 26.12.1+.** These builds carry the October 2026 security fixes, including Brotli decoder RCE CVE-2026-111497. The bridge's `fetch` decodes compressed responses. Node 18 and 20 are end-of-life and unpatched.

## Get an answer in the terminal

```bash
npx -y llm-pricing-mcp pick
```

`pick` says which model and effort level to start with for a coding task, and what each step up costs. It needs no sign-up and no key.

You can also type what you want to do:

```bash
npx -y llm-pricing-mcp pick fix a python bug
npx -y llm-pricing-mcp pick write a sales email
npx -y llm-pricing-mcp pick for 3d
```

| Option | What it does |
|---|---|
| your own words | Only words that clearly name code get the coding figures, and words for 3D work get the 3D answer. All others get the general answer, which says that no test here covers that work. It starts with quality for work such as research or contracts, with cost for everyday work such as emails, and shows both when the words don't tell |
| `pick general` | For work other than coding: price and quality score, with no effort level |
| `pick small` | For small language models, up to 15 billion parameters: price, quality score and size. It says how many small models have no score |
| `pick 3d` | For 3D models: links to two public boards that test 3D work, and what the models cost. It picks no model, because this data has no 3D test results |
| `--max-cost 1` | The highest score for $1 or less an attempt (`general`, `small` and `3d`: average price per 1M tokens) |
| `--min-score 45` | The cheapest that scores 45 or more (`3d`: only list models with that general quality score) |
| `--json` | The same answer as JSON |

- Coding costs and scores come from one published test, which the answer names and links. They cover the models in that test, not every model or every kind of work.
- Without a limit, `pick` takes the cheapest option within 10% of the top score. For work where a wrong answer is costly it takes the top score instead. That is a rule of thumb, not a test, and the answer says so.
- `pick` sends nothing about you or your code. The words you type are read on your computer and never sent: the server only gets the kind of work they name, such as "coding", and your limits (from 1.8.0).
- The API, the assistant tools and the website chat give the same answer for the same words.

## Ask a question

```bash
npx -y llm-pricing-mcp ask "which model should I use for deep research, and why?"
```

- `ask` sends your question to the server, where an AI model answers it from the same prices and scores. It can be wrong, so check what matters.
- Questions and answers are stored for up to 90 days. Leave out private details.
- It needs no key and never sends yours. There is a daily limit.

## Let your coding tool pick the model

```bash
npx -y llm-pricing-mcp auto-pick
```

`auto-pick` writes small setup files so that Claude Code, GitHub Copilot in VS Code and Cursor choose a model for each piece of work. It shows its plan and asks before it writes.

| Tool | What it writes | What you see |
|---|---|---|
| Claude Code | Three helpers in `~/.claude/agents` | Claude hands work to a helper, which runs on its own model. `/tasks` shows which one |
| VS Code | One model router in `~/.agents/model-routers` | Turn on `chat.copilot.modelRouter.enabled`, then choose Auto-pick in the model picker. This VS Code feature is in preview |
| Cursor (now also called Grok Build) | Three helpers in `~/.cursor/agents` | The main assistant hands work to a helper, if your plan has Claude models |

- The models come from the same figures and rule as `pick`. Only Claude models are compared, because all three tools offer them. When another maker's model would win, it says so.
- In Claude Code and Cursor your main chat keeps its own model. Only the helpers change.
- Prices and scores change, so run it again now and then. It updates only the files it wrote and you haven't edited.
- We tested the Claude Code helpers with Claude Code 2.1.358. The VS Code and Cursor files follow the makers' guides, and we haven't tried them in those apps yet.
- `--undo` removes them. `--show` prints them first. Name a tool to set up only that one: `auto-pick claude`.
- Claude Code through Amazon, Google or Microsoft uses other model names, so don't use `auto-pick claude` there.

## When to use the bridge

| Client | Use |
|---|---|
| Cursor, VS Code, Claude Code | Point at `https://llm-pricing-api.fly.dev/mcp` directly; no bridge needed |
| Claude Desktop, no key | Settings → Connectors → Add custom connector with the URL above |
| Claude Desktop, with a service key | This bridge (connectors send no custom headers) |
| Any STDIO-only client | This bridge |

## Setup

```json
{
  "mcpServers": {
    "llm-pricing": {
      "command": "npx",
      "args": ["-y", "llm-pricing-mcp"],
      "env": { "LLM_PRICING_API_KEY": "<your-service-key>", "LLM_PRICING_MCP_TIMEOUT_MS": "120000" }
    }
  }
}
```

- `env` is optional; drop it for the public tools only.
- Claude Desktop: paste into `claude_desktop_config.json` (Settings → Developer → Edit Config), then restart.

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `LLM_PRICING_MCP_URL` | `https://llm-pricing-api.fly.dev/mcp` | Point at a self-hosted or local instance |
| `LLM_PRICING_MCP_TIMEOUT_MS` | `30000` | Upstream timeout per request. Use `120000` for `dispatch`. `ask` waits 125 seconds unless you set this |
| `LLM_PRICING_API_KEY` | unset | Your service key (free via `POST /billing/signup`). Sent as `x-api-key`, never logged |

## Tool access

| Tools | Credential | Without it |
|---|---|---|
| 19 public (pricing, routing, estimates, data quality) | none | — |
| 7 usage/budget (`record_usage`, `get_usage_summary`, `register_budget_alert`, ...) | `LLM_PRICING_API_KEY`; acts only on that key's org | `customer_key_required`; another org's `org_id` gives `org_mismatch` |
| `dispatch` | `LLM_PRICING_API_KEY` | `dispatch_requires_api_key` |
| 4 operator-only (`list_price_alerts`, `delete_price_alert`, `list_conversations`, `delete_conversation`) | server operator's `MCP_API_KEY` | `operator_key_required` |

- `manage_price_alert` (public) views or deletes your own alert. Its only credential is the one-time `alert_token` (`lpa_...`) from `register_price_alert`.
- `dispatch` makes a **real model call billed to your own provider keys**, stored with `POST /dispatch/keys`. It returns the completion and a `dispatch_receipt`.
- Cap `dispatch` with `dispatch.failover.timeout_ms` / `max_attempts`.
- Full tool list: [MCP Quick Start](https://github.com/skakumanu/llm-pricing-mcp-server/blob/master/docs/MCP_QUICK_START.md#tool-reference-31).

## Why a bridge?

- Tools and pricing data live server-side. Fixes, providers and tools ship without republishing this package.
- The cost is a network dependency on the hosted endpoint.
- For offline use, clone the repo and run `mcp/server.py`.
- That local server is anonymous: key-gated and operator tools refuse, and `dispatch` returns `dispatch_requires_hosted_mcp`.

## License

MIT
