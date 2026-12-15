# LLM layer: OpenRouter notes (task 3.1)

Checked against OpenRouter's docs and the live public models endpoint on 2026-12-15. `client.py` is the only file that knows this wire format; everything else uses `LLMRequest` / `LLMResponse` from `provider.py`.

## Chat completions

- `POST https://openrouter.ai/api/v1/chat/completions`, `Authorization: Bearer <OPENROUTER_API_KEY>`.
- Attribution header used: `X-OpenRouter-Title: Drone Security Analyst Agent` (generic, no personal data). `HTTP-Referer` not sent.
- **Request fields we send:** `model`, `messages`, `max_tokens`, `temperature` (only when the model lists it), `tools` (OpenAI function format) with `tool_choice: "auto"`, `response_format: {"type": "json_schema", "json_schema": {"name", "strict": true, "schema"}}`, `models` (fallback list; **single-shot calls only**, never inside a pinned investigation), and `provider: {"require_parameters": true, "allow_fallbacks": true, "data_collection": "deny"}`.
  - `require_parameters: true` is sent whenever tools or a response schema are used. Without it, those are only soft preferences and a provider may ignore them.
  - **Live finding (A11):** with `require_parameters`, OpenRouter routes only to providers that list *every* parameter sent, per provider (`GET /models/{id}/endpoints`). For Claude 5.5 no provider lists `parallel_tool_calls` (so we don't send it; parallel calls are the default), only Azure lists `max_completion_tokens` (the docs call `max_tokens` deprecated, but every provider lists it, so we send `max_tokens`), and none lists `temperature` (the registry drops it at start-up for such models). Sending any of these returned `400 No endpoints found that can handle the requested parameters`.
- **Messages:** roles `system | user | assistant | tool`. An assistant tool turn is `{"role": "assistant", "content": null, "tool_calls": [...]}`; a tool result is `{"role": "tool", "tool_call_id", "content"}`.
- **Response fields we read:** `id` (also the generation id), `model`, `choices[0].message.content`, `choices[0].message.tool_calls[].{id, function.name, function.arguments}` (`arguments` is a JSON **string**), `choices[0].message.refusal`, `choices[0].finish_reason` (`stop | tool_calls | length | content_filter | error`), `usage.prompt_tokens`, `usage.completion_tokens`, `usage.prompt_tokens_details.cached_tokens`, `usage.cost`.
- **Upstream provider:** not in the non-streaming body; we read `provider` if present, else leave it null. `GET /api/v1/generation?id=` returns `data.provider_name` and `data.total_cost` (USD) for back-fill.
- **Cost units:** docs say "credits" on one page and USD on another. We record the number as `cost_usd`; OpenRouter credits are priced 1:1 with USD.
- **BYOK (live finding):** with a bring-your-own provider key, `usage.is_byok` is `true`, `usage.cost` is only OpenRouter's fee (0 here) and the provider's charge is `usage.cost_details.upstream_inference_cost`. We record the sum.

## Errors

- Body `{"error": {"code", "message", "metadata": {"error_type", "provider_code", ...}}}`.
- 400/404/413/422 bad request · 401 auth · 402 credits · 403 forbidden (`content_policy_violation` / `refusal` -> content filter) · 408/504/524 timeout · 429 rate limit (`Retry-After`) · 500/502/503/529 unavailable (`Retry-After` on 503).
- **Errors can arrive inside HTTP 200**: top-level `error`, or `choices[0].error` with `finish_reason: "error"`. Both are checked.
- Retried (bounded, backoff, honouring `Retry-After`): 408, 429, 500, 502, 503, 504, 524, 529, timeouts and connection errors. Not retried: 400, 401, 402, 403, errors inside 200.

## Models catalogue

- `GET https://openrouter.ai/api/v1/models` (public, no key). Per model: `id`, `supported_parameters` (e.g. `tools`, `tool_choice`, `response_format`, `structured_outputs`), `architecture.input_modalities` (`text`, `image`, ...), `context_length`, `pricing.prompt` / `pricing.completion` (USD per token, as strings).
- `scripts/check_models.py` uses this to verify each configured model has what its workload needs.

## Provisional models (task 3.11; final choice by benchmark in Phase 8)

Picked from the live catalogue, all with tools + structured outputs + image input:

| Workload | Provisional model | $/M in / out |
|---|---|---|
| extraction, summary, Q&A, vision | `anthropic/claude-haiku-5.5` | 0.10 / 0.50 |
| decision (investigation) | `anthropic/claude-sonnet-5.5` | 2.00 / 10.00 |
| escalation | `anthropic/claude-opus-5.5` | 4.00 / 20.00 |

Benchmark candidates from other families: `openai/gpt-6-luna` (0.10 / 0.50), `google/gemini-3.5-flash-lite` (0.30 / 2.50), `google/gemini-4-hydrogen` (1.50 / 7.50), `openai/gpt-6.1-sol` (2.00 / 10.00).
