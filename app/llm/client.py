"""OpenRouter HTTP client (architecture §7.1, §7.7; task 3.3).

The only code that speaks OpenRouter's wire protocol (see `README.md` for the fields used).
- Bounded retries with exponential backoff, honouring `Retry-After` (capped).
- Every failure becomes an `LLMError` with a `kind`; callers never see httpx exceptions.
- The API key is sent only in the Authorization header and never appears in logs or errors (I5).
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any, Literal

import httpx
from pydantic import SecretStr

logger = logging.getLogger(__name__)

ErrorKind = Literal[
    "auth",
    "credits",
    "forbidden",
    "content_filter",
    "bad_request",
    "rate_limit",
    "timeout",
    "unavailable",
    "upstream_error",
    "malformed",
]
RETRYABLE: frozenset[str] = frozenset({"rate_limit", "timeout", "unavailable"})
MAX_RETRY_AFTER_S = 30.0
APP_TITLE = "Drone Security Analyst Agent"


class LLMError(Exception):
    def __init__(
        self,
        kind: ErrorKind,
        message: str,
        *,
        status: int | None = None,
        retry_after: float | None = None,
        latency_ms: int = 0,
    ) -> None:
        super().__init__(f"{kind}: {message}")
        self.kind = kind
        self.message = message
        self.status = status
        self.retry_after = retry_after
        self.latency_ms = latency_ms

    @property
    def retryable(self) -> bool:
        return self.kind in RETRYABLE


def _kind_for_status(status: int, error_type: str | None) -> ErrorKind:
    if status == 401:
        return "auth"
    if status == 402:
        return "credits"
    if status == 403:
        if error_type in {"content_policy_violation", "refusal"}:
            return "content_filter"
        return "forbidden"
    if status in (408, 504, 524):
        return "timeout"
    if status == 429:
        return "rate_limit"
    if status >= 500:
        return "unavailable"
    return "bad_request"


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after")
    if value is None:
        return None
    try:
        return min(max(float(value), 0.0), MAX_RETRY_AFTER_S)
    except ValueError:
        return None


def _error_payload(body: Any) -> tuple[str, str | None] | None:
    """(message, error_type) if the body carries an OpenRouter error object."""
    if not isinstance(body, dict):
        return None
    err = body.get("error")
    if err is None:
        choices = body.get("choices") or []
        if choices and isinstance(choices[0], dict):
            err = choices[0].get("error")
            if err is None and choices[0].get("finish_reason") == "error":
                err = {"message": "generation failed"}
    if not err:
        return None
    if not isinstance(err, dict):
        return str(err), None
    metadata = err.get("metadata") or {}
    return str(err.get("message") or "unknown error"), metadata.get("error_type")


class OpenRouterClient:
    def __init__(
        self,
        api_key: SecretStr | None,
        base_url: str = "https://openrouter.ai/api/v1",
        *,
        timeout_s: float = 60.0,
        max_retries: int = 2,
        backoff_s: float = 1.0,
        http: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        self._key = api_key
        self.base_url = base_url.rstrip("/")
        self.max_retries = max_retries
        self.backoff_s = backoff_s
        self._sleep = sleep
        self._http = http or httpx.AsyncClient(timeout=timeout_s)

    def _headers(self, auth: bool = True) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "X-OpenRouter-Title": APP_TITLE}
        if auth:
            if self._key is None:
                raise LLMError("auth", "OPENROUTER_API_KEY is not set")
            headers["Authorization"] = f"Bearer {self._key.get_secret_value()}"
        return headers

    async def aclose(self) -> None:
        await self._http.aclose()

    # -- requests ----------------------------------------------------------------

    async def chat(self, body: dict[str, Any]) -> tuple[dict[str, Any], int]:
        """POST /chat/completions with retries. Returns (json, latency_ms of the final try)."""
        return await self._with_retries("POST", "/chat/completions", body)

    async def list_models(self) -> list[dict[str, Any]]:
        """Public catalogue; no key needed."""
        data, _ = await self._with_retries("GET", "/models", None, auth=False)
        return list(data.get("data") or [])

    async def generation(self, generation_id: str) -> dict[str, Any]:
        """Cost/provider stats for a finished generation (`total_cost`, `provider_name`)."""
        data, _ = await self._with_retries("GET", f"/generation?id={generation_id}", None)
        return dict(data.get("data") or {})

    async def _with_retries(
        self, method: str, path: str, body: dict[str, Any] | None, *, auth: bool = True
    ) -> tuple[dict[str, Any], int]:
        attempt = 0
        while True:
            try:
                return await self._once(method, path, body, auth)
            except LLMError as err:
                if not err.retryable or attempt >= self.max_retries:
                    raise
                delay = err.retry_after
                if delay is None:
                    delay = self.backoff_s * (2**attempt)
                logger.warning(
                    "OpenRouter %s %s failed (%s), retry %d/%d in %.1fs",
                    method,
                    path.split("?")[0],
                    err.kind,
                    attempt + 1,
                    self.max_retries,
                    delay,
                )
                await self._sleep(delay)
                attempt += 1

    async def _once(
        self, method: str, path: str, body: dict[str, Any] | None, auth: bool
    ) -> tuple[dict[str, Any], int]:
        headers = self._headers(auth)
        started = time.perf_counter()
        try:
            response = await self._http.request(
                method, self.base_url + path, json=body, headers=headers
            )
        except httpx.TimeoutException as exc:
            raise LLMError("timeout", f"request timed out ({type(exc).__name__})") from None
        except httpx.TransportError as exc:
            raise LLMError("unavailable", f"connection failed ({type(exc).__name__})") from None
        latency_ms = int((time.perf_counter() - started) * 1000)

        try:
            data = response.json()
        except ValueError:
            data = None

        if response.status_code >= 400:
            payload = _error_payload(data)
            message, error_type = payload if payload else (response.reason_phrase, None)
            raise LLMError(
                _kind_for_status(response.status_code, error_type),
                message,
                status=response.status_code,
                retry_after=_retry_after(response),
                latency_ms=latency_ms,
            )
        if not isinstance(data, dict):
            raise LLMError(
                "malformed", "response is not a JSON object", status=200, latency_ms=latency_ms
            )
        payload = _error_payload(data)
        if payload is not None:  # an error delivered inside HTTP 200 (EC-LLM-06)
            message, error_type = payload
            kind: ErrorKind = (
                "content_filter"
                if error_type in {"content_policy_violation", "refusal"}
                else "upstream_error"
            )
            raise LLMError(kind, message, status=200, latency_ms=latency_ms)
        return data, latency_ms
