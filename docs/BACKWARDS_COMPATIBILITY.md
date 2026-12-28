# Backwards Compatibility

- The public API is **v1**, the only version. No v2 is planned.
- App releases (see `src/__init__.py`) are semver; every v1 change is additive.
- `GET /api/versions` reports `current_version`, `all_versions`, `deprecated_versions` and the
  link to this page. App release: `GET /health` → `version`.

## Change policy: additive only

| Bump | Allowed |
|---|---|
| Patch | Bug fixes, no contract change |
| Minor | New endpoints, MCP tools, optional params, optional response fields |
| Major | Breaking changes (none planned) |

Allowed in any v1 release:
- New endpoints, MCP tools, models and providers
- New **optional** query params, body fields or response fields
- More descriptive error messages; faster responses

## What counts as breaking

- Removing or renaming an endpoint, MCP tool, query param or response field
- Hiding an MCP tool from `tools/list` on the plain `/mcp` address (the short list is opt-in: `/mcp?tools=short`)
- Making an optional input required, or changing a field's type or meaning
- Changing an endpoint's HTTP method or response shape (e.g. `/pricing`'s object → bare array)
- Tightening auth on a public route without a deprecation window

Data changes are **not** breaking: models added, retired or withheld, prices corrected, counts changing.

## Exceptions so far

- **v1.109.0, MCP tool `get_all_pricing`:** the default answer is now short, because the full one was too large for AI assistants to accept. `detail: "full"` returns the earlier answer with the same fields. `GET /pricing` is unchanged.
- **v1.117.0, recommendations:** `recommend_model`, `POST /router/recommend`, its stream and the recommendation in `POST /v1/chat/completions` now put quality first, because ranking by quality per dollar let very small models win on price alone. The fields are the same; the model named can differ and cost more. `score` is still quality per dollar, so the first model may not have the highest one. Dispatch is unchanged.
- **v1.120.0, one answer everywhere:** the same four surfaces now give the pick of the npm `pick` command. With words for coding, or `task_type` `code`, `code_refactor` or `agentic_coding`, the model comes from a published coding test and carries an effort level; for demanding work such as research it is the top quality score. The fields are the same, with `answer` and `pick` added; the model named can differ and cost more. In `recommend_model`, a task type worked out from the description no longer removes models; one you name still does. The text in `POST /v1/chat/completions` is now the short answer.
- **v1.121.0, savings figures:** a saving is now measured against the next choice instead of the dearest alternative, and `savings_per_1m_30d` in `GET /billing/me` is the average per pick instead of a sum, because both overstated what was saved. `total_savings_per_1m` in `GET /telemetry/savings` is still the sum, with `avg_savings_per_1m` added. Entries recorded earlier keep their old comparison.

## Stable v1 surface

| Group | Endpoints | Auth |
|---|---|---|
| Info | `GET /`, `GET /models` | public |
| Pricing | `GET /pricing` (`?provider=`), `GET /performance` (`?sort_by=`), `GET /use-cases` | public |
| Pick | `GET /pick`, `POST /pick` | public, rate-limited |
| Estimates | `POST /cost-estimate`, `POST /cost-estimate/batch` | public, rate-limited |
| Health | `GET /health`, `/health/detailed`, `/health/ready`, `/health/live` | public |
| Telemetry | `GET /telemetry` | public |
| Meta | `GET /api/versions`, `GET /deployment/metadata` | `x-api-key` when `MCP_API_KEY` is set |

A free key from `POST /billing/signup` satisfies `x-api-key`.

## Guaranteed fields

| Model | Fields |
|---|---|
| `PricingMetrics` | `model_name`, `provider`, `cost_per_input_token`, `cost_per_output_token`, `currency`, `unit`, `source`, `last_updated` |
| `PricingMetrics` (computed) | `input_per_1m_usd`, `output_per_1m_usd`, `cost_at_10k_tokens`, `cost_at_100k_tokens`, `cost_at_1m_tokens`, `estimated_time_1m_tokens` |
| `CostEstimateResponse` | `model_name`, `provider`, `input_tokens`, `output_tokens`, `input_cost`, `output_cost`, `total_cost`, `currency`, `timestamp` |

## Deprecation process

1. Add the replacement first; the old path keeps working unchanged.
2. Announce in `static/whats-new/index.html` and the API docs, naming the replacement.
3. List deprecated API versions in `/api/versions` `deprecated_versions`.
4. Remove only in a major release, never in a minor or patch.

## Client rules

- Ignore unknown fields; read fields by name with defaults (`.get()`).
- Don't hardcode model, provider or field counts.
- Treat `price_confirmed=False` and `retired_on` as normal data states.
- Gate new features on `/health` `version`, not on `/api/versions`.
