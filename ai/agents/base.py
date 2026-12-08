"""Base Agent Abstraction for Groq and OpenRouter LLM Invocations.

Provides multi-provider LLM calls with explicit connect/read/write/pool timeouts,
smart retry classification (retryable vs non-retryable errors), Retry-After backoff,
and strict Pydantic response validation for all reasoning agents.
"""

import json
import os
import time
import uuid
from abc import ABC, abstractmethod
from types import SimpleNamespace
from typing import Any, Optional, Type, TypeVar

import httpx
import structlog
from pydantic import BaseModel, ValidationError

from ai.utils.redaction import redact_secrets

logger = structlog.get_logger(__name__)

T = TypeVar("T", bound=BaseModel)

# Exceptions that should NEVER be retried (fail immediately)
_NON_RETRYABLE_TYPES = (
    ValueError,
    ValidationError,
    json.JSONDecodeError,
)

_NON_RETRYABLE_ERROR_NAMES = {
    "AuthenticationError",
    "PermissionDeniedError",
    "BadRequestError",
    "NotFoundError",
}
_RETRYABLE_ERROR_NAMES = {"RateLimitError", "APIConnectionError", "APITimeoutError", "InternalServerError"}
_RETRYABLE_STATUS_CODES = {408, 429, 500, 502, 503, 504}
DEFAULT_GROQ_MODEL = "qwen/qwen3.8-27b"


class _ProviderHTTPStatusError(Exception):
    """Structured HTTP error raised by direct OpenRouter client calls."""

    def __init__(self, message: str, status_code: int, headers: Optional[dict[str, str]] = None):
        super().__init__(message)
        self.status_code = status_code
        self.headers = headers or {}


def _extract_status_code(exc: Exception) -> Optional[int]:
    status_code = getattr(exc, "status_code", None)
    if status_code is not None:
        return int(status_code)
    resp = getattr(exc, "response", None)
    if resp is not None and getattr(resp, "status_code", None) is not None:
        return int(resp.status_code)
    return None


def _extract_retry_after_seconds(exc: Exception) -> Optional[float]:
    headers = getattr(exc, "headers", None)
    if not headers:
        resp = getattr(exc, "response", None)
        headers = getattr(resp, "headers", None) if resp is not None else None
    if not headers:
        return None
    raw = headers.get("retry-after") or headers.get("Retry-After")
    if not raw:
        return None
    try:
        return max(0.5, float(str(raw).strip()))
    except ValueError:
        return None


def _is_context_overflow_message(msg: str) -> bool:
    lowered = msg.lower()
    return any(
        needle in lowered
        for needle in (
            "context_length_exceeded",
            "maximum context length",
            "too many tokens",
            "request too large",
            "prompt is too long",
            "reduce the length",
        )
    )


def _is_quota_message(msg: str) -> bool:
    lowered = msg.lower()
    return any(
        needle in lowered
        for needle in (
            "insufficient credits",
            "insufficient quota",
            "exceeded your current quota",
            "payment required",
            "billing",
        )
    )


def _extract_provider_error_details(exc: Exception) -> dict[str, Any]:
    """Safely extract provider HTTP metadata without exposing credentials or headers."""
    status_code = _extract_status_code(exc)
    body = getattr(exc, "body", None)
    resp = getattr(exc, "response", None)
    if body is None and resp is not None:
        try:
            body = resp.json()
        except Exception:
            body = None

    err_obj = body.get("error") if isinstance(body, dict) and isinstance(body.get("error"), dict) else {}
    provider_type = str(err_obj.get("type") or "")
    provider_code = str(err_obj.get("code") or "")
    provider_msg = redact_secrets(str(err_obj.get("message") or str(exc)))
    err_metadata = err_obj.get("metadata") if isinstance(err_obj.get("metadata"), dict) else {}
    limit_source = str(err_metadata.get("limit_source") or "")
    limit_reason = str(err_metadata.get("reason") or "")
    remedy_hint = str(err_metadata.get("remedy_hint") or "")

    headers = getattr(exc, "headers", None) or (getattr(resp, "headers", None) if resp is not None else None) or {}
    request_id = headers.get("x-request-id") or headers.get("X-Request-Id") or headers.get("groq-request-id")
    retry_after = headers.get("retry-after") or headers.get("Retry-After")
    req = getattr(exc, "request", None) or (getattr(resp, "request", None) if resp is not None else None)
    endpoint = str(getattr(req, "url", "") or "")

    return {
        "http_status": status_code,
        "provider_error_type": provider_type,
        "provider_error_code": provider_code,
        "provider_message": provider_msg,
        "endpoint": endpoint,
        "provider_request_id": str(request_id) if request_id else None,
        "limit_source": limit_source or None,
        "limit_reason": limit_reason or None,
        "remedy_hint": remedy_hint or None,
        "retry_after": str(retry_after) if retry_after else None,
    }


def _is_retryable(exc: Exception) -> bool:
    """Return True if the exception is transient and bounded retries may succeed."""
    if isinstance(exc, _NON_RETRYABLE_TYPES):
        return False

    exc_name = type(exc).__name__
    if exc_name in _NON_RETRYABLE_ERROR_NAMES:
        return False

    status_code = _extract_status_code(exc)
    if status_code == 402:
        details = _extract_provider_error_details(exc)
        return details.get("limit_source") == "openrouter_in_flight_budget"
    if status_code in (400, 401, 403, 404, 413):
        return False
    if _is_quota_message(str(exc)) or _is_context_overflow_message(str(exc)):
        return False

    if exc_name in _RETRYABLE_ERROR_NAMES:
        return True
    if status_code is not None:
        return status_code in _RETRYABLE_STATUS_CODES

    if isinstance(exc, (ConnectionError, TimeoutError, OSError, httpx.TimeoutException, httpx.ConnectError, httpx.NetworkError)):
        return True

    return True


def _classify_error(exc: Exception, provider: str = "groq", model_id: Optional[str] = None) -> tuple[str, str, dict[str, Any]]:
    """Classify an LLM exception into (error_code, safe_human_message, structured_details)."""
    exc_name = type(exc).__name__
    details = _extract_provider_error_details(exc)
    status_code = details["http_status"]
    safe_err = details["provider_message"]
    provider_code = details["provider_error_code"]
    provider_label = "OpenRouter" if provider == "openrouter" else "Groq"

    if isinstance(exc, (json.JSONDecodeError, ValidationError)):
        short_reason = redact_secrets(str(exc)).replace("\n", " ")[:220]
        return "MALFORMED_RESPONSE", f"Model returned malformed or schema-invalid JSON output ({short_reason}).", details
    if isinstance(exc, ValueError) and ("API_KEY" in safe_err or "missing" in safe_err.lower()):
        if "Empty completion" in safe_err:
            return "MALFORMED_RESPONSE", f"{provider_label} returned an empty response.", details
        return "MISSING_API_KEY", safe_err, details
    if exc_name == "AuthenticationError" or status_code == 401:
        return "INVALID_API_KEY", f"{provider_label} authentication failed (invalid or unauthorized API key).", details
    if exc_name == "PermissionDeniedError" or status_code == 403:
        return "ACCESS_DENIED", f"{provider_label} access denied (HTTP 403): {safe_err[:180]}", details
    if status_code == 402 or _is_quota_message(safe_err):
        detail = f": {safe_err[:180]}" if safe_err else "."
        return "INSUFFICIENT_QUOTA", f"{provider_label} account quota or credits exhausted{detail}", details
    if exc_name == "NotFoundError" or status_code == 404 or provider_code == "model_not_found":
        err_lower = safe_err.lower()
        if provider_code == "model_not_found" or "model" in err_lower or "no endpoints found" in err_lower:
            return (
                "MODEL_NOT_FOUND",
                f"{provider_label} model '{model_id or 'unknown'}' unavailable (HTTP 404): {safe_err[:180]}",
                details,
            )
        return (
            "RESOURCE_NOT_FOUND",
            f"{provider_label} endpoint returned HTTP 404: {safe_err[:180]}",
            details,
        )
    if _is_context_overflow_message(safe_err) or status_code == 413:
        return "CONTEXT_OVERFLOW", f"{provider_label} prompt exceeded model context window.", details
    if exc_name == "RateLimitError" or status_code == 429:
        return "RATE_LIMIT", f"{provider_label} API rate limit exceeded. Retrying or falling back.", details
    if status_code in (500, 502, 503, 504) or exc_name == "InternalServerError":
        return "PROVIDER_UNAVAILABLE", f"{provider_label} service temporarily unavailable (HTTP {status_code or 503}).", details
    if exc_name == "APITimeoutError" or status_code == 408 or isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return "TIMEOUT", f"{provider_label} API request timed out.", details
    if exc_name == "APIConnectionError" or isinstance(exc, (ConnectionError, httpx.ConnectError, httpx.NetworkError)):
        return "CONNECTION_ERROR", f"Unable to reach {provider_label} API due to a network/connection error.", details
    if exc_name == "BadRequestError" or status_code == 400:
        return "BAD_REQUEST", f"{provider_label} API rejected request: {safe_err[:200]}", details
    return "API_ERROR", safe_err[:250] or exc_name, details


class AgentInvocationError(Exception):
    """Raised when an agent invocation fails after retries."""

    def __init__(
        self,
        message: str,
        original_exception: Optional[Exception] = None,
        retry_count: int = 0,
        is_retryable_failure: bool = True,
        error_code: str = "API_ERROR",
    ):
        super().__init__(redact_secrets(message))
        self.original_exception = original_exception
        self.retry_count = retry_count
        self.is_retryable_failure = is_retryable_failure
        self.retryable = is_retryable_failure
        self.error_code = error_code


class _OpenRouterChatCompletionsClient:
    """Minimal HTTP client calling OpenRouter's OpenAI-compatible Chat Completions endpoint."""

    def __init__(self, api_key: str, base_url: str, timeout: float):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout_cfg = httpx.Timeout(connect=10.0, read=timeout, write=10.0, pool=5.0)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create_completion))

    def _create_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        temperature: float = 0.0,
        max_tokens: int = 2048,
        response_format: Optional[dict[str, Any]] = None,
        timeout: Optional[float] = None,
    ) -> Any:
        timeout_cfg = (
            httpx.Timeout(connect=10.0, read=float(timeout), write=10.0, pool=5.0)
            if timeout is not None
            else self.timeout_cfg
        )
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": os.environ.get("FRONTEND_URL", "https://securecode-frontend.onrender.com"),
            "X-Title": "SecureCode AI",
        }
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if response_format:
            payload["response_format"] = response_format
        if model.endswith(":free"):
            payload["reasoning"] = {"effort": "low"}

        with httpx.Client(timeout=timeout_cfg) as http_client:
            resp = http_client.post(f"{self.base_url}/chat/completions", headers=headers, json=payload)

        if resp.status_code >= 400:
            err_detail = resp.text[:400]
            try:
                err_json = resp.json()
                if isinstance(err_json, dict) and isinstance(err_json.get("error"), dict):
                    err_detail = str(err_json["error"].get("message") or err_detail)
            except Exception:
                pass
            raise _ProviderHTTPStatusError(err_detail, status_code=resp.status_code, headers=dict(resp.headers))

        body = resp.json()
        choices_raw = body.get("choices") or []
        content = ""
        finish_reason = None
        if choices_raw and isinstance(choices_raw[0], dict):
            content = (choices_raw[0].get("message") or {}).get("content") or ""
            finish_reason = choices_raw[0].get("finish_reason")
        usage_raw = body.get("usage") or {}
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason=finish_reason)],
            usage=SimpleNamespace(
                prompt_tokens=int(usage_raw.get("prompt_tokens") or 0),
                completion_tokens=int(usage_raw.get("completion_tokens") or 0),
            ),
        )


from ai.agents.budget import (
    evaluate_token_budget,
    resolve_agent_config,
    resolve_llm_model,
    resolve_llm_provider,
)


class BaseAgent(ABC):
    """Abstract Base Class for all SecureCode AI LLM Reasoning Agents."""

    def __init__(
        self,
        model_id: str = None,
        temperature: float = 0.0,
        region_name: str = None,
        max_tokens: int = 2048,
        timeout: float = None,
    ) -> None:
        self._explicit_model_id = model_id
        self._default_max_tokens = max_tokens
        self.region_name = region_name or os.environ.get("AWS_REGION_NAME", "us-east-1")
        self.temperature = temperature
        self._groq_client: Any = None
        self._openrouter_client: Any = None
        cfg = resolve_agent_config(
            self.__class__.__name__,
            explicit_model_id=model_id,
            default_max_tokens=max_tokens,
        )
        self.max_tokens = cfg.max_output_tokens
        self.timeout = float(
            timeout if timeout is not None else os.environ.get("LLM_REQUEST_TIMEOUT_SECONDS", "25.0")
        )

    @property
    def provider(self) -> str:
        """Resolve active LLM provider with OpenRouter as primary default."""
        return resolve_agent_config(
            self.__class__.__name__,
            explicit_model_id=self._explicit_model_id,
            default_max_tokens=self._default_max_tokens,
            has_openrouter_client=self._openrouter_client is not None,
            has_groq_client=self._groq_client is not None,
        ).provider

    @property
    def model_id(self) -> str:
        if self._explicit_model_id:
            return self._explicit_model_id
        return resolve_llm_model(self.provider)

    @property
    def client(self) -> Any:
        """Lazy load Groq or OpenRouter client with explicit timeouts and zero hidden retries."""
        active_provider = self.provider
        if active_provider == "openrouter":
            if self._openrouter_client is None:
                api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
                if not api_key:
                    raise ValueError("OPENROUTER_API_KEY environment variable is missing.")
                base_url = os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
                self._openrouter_client = _OpenRouterChatCompletionsClient(
                    api_key=api_key,
                    base_url=base_url,
                    timeout=self.timeout,
                )
            return self._openrouter_client

        if self._groq_client is None:
            from groq import Groq

            api_key = os.environ.get("GROQ_API_KEY", "").strip()
            if not api_key:
                raise ValueError("GROQ_API_KEY environment variable is missing.")

            self._groq_client = Groq(
                api_key=api_key,
                timeout=httpx.Timeout(connect=10.0, read=self.timeout, write=10.0, pool=5.0),
                max_retries=0,
            )
        return self._groq_client

    def invoke(
        self,
        prompt: str,
        response_schema: Type[T],
        max_retries: int = 2,
        backoff_factor: float = 1.5,
        scan_id: Optional[str] = None,
    ) -> T:
        result, _ = self.invoke_with_metadata(
            prompt=prompt,
            response_schema=response_schema,
            max_retries=max_retries,
            backoff_factor=backoff_factor,
            scan_id=scan_id,
        )
        return result

    def invoke_with_metadata(
        self,
        prompt: str,
        response_schema: Type[T],
        max_retries: int = 2,
        backoff_factor: float = 1.5,
        scan_id: Optional[str] = None,
    ) -> tuple[T, dict]:
        """Invoke configured LLM provider and return validated (parsed_result, metadata)."""
        request_id = str(uuid.uuid4())[:8]
        active_provider = self.provider
        active_model = self.model_id
        log = logger.bind(
            agent=self.__class__.__name__,
            scan_id=str(scan_id) if scan_id else None,
            provider=active_provider,
            model=active_model,
            model_id=active_model,
            schema=response_schema.__name__,
            request_id=request_id,
            stage="AI_ANALYSIS",
        )
        log.info("agent_invocation.started", lifecycle_event="LLM_REQUEST_STARTED", retry_count=0)

        delay = 1.0
        last_exception: Optional[Exception] = None
        attempts_made = 0
        start_time = time.monotonic()

        for attempt in range(1, max_retries + 1):
            attempts_made = attempt
            attempt_start = time.monotonic()
            try:
                schema_dict = response_schema.model_json_schema()
                schema_str = json.dumps(schema_dict, indent=2)
                enriched_prompt = (
                    f"{prompt}\n\n"
                    f"You MUST return a valid JSON object matching this JSON Schema exactly:\n{schema_str}"
                )

                log.info(
                    "llm_provider.request_initiated",
                    lifecycle_event="LLM_REQUEST_STARTED",
                    attempt=attempt,
                    retry_count=attempt - 1,
                    prompt_chars=len(enriched_prompt),
                    timeout_seconds=self.timeout,
                    status="IN_PROGRESS",
                )
                effective_max_tokens = self.max_tokens
                if active_provider == "openrouter":
                    budget = evaluate_token_budget(
                        provider=active_provider,
                        model_id=active_model,
                        prompt_text=enriched_prompt,
                        requested_max_tokens=self.max_tokens,
                    )
                    if budget.decision == "INSUFFICIENT_QUOTA":
                        raise AgentInvocationError(
                            agent_name=self.__class__.__name__,
                            model_id=active_model,
                            message=budget.reason,
                            error_code="INSUFFICIENT_QUOTA",
                            attempts=attempt,
                            is_retryable_failure=False,
                            details={
                                "agent": self.__class__.__name__,
                                "model_id": active_model,
                                "required_output_tokens": budget.requested_max_tokens,
                                "available_output_tokens": budget.available_output_tokens,
                                "limit_source": budget.limit_source,
                                "remedy_hint": budget.remedy_hint,
                            },
                        )
                    effective_max_tokens = budget.effective_max_tokens
                response = self.client.chat.completions.create(
                    model=active_model,
                    messages=[{"role": "user", "content": enriched_prompt}],
                    temperature=self.temperature,
                    max_tokens=effective_max_tokens,
                    response_format={"type": "json_object"},
                    timeout=self.timeout,
                )
                recv_ms = round((time.monotonic() - attempt_start) * 1000)
                log.info(
                    "llm_provider.response_received",
                    lifecycle_event="LLM_RESPONSE_RECEIVED",
                    attempt=attempt,
                    retry_count=attempt - 1,
                    duration_ms=recv_ms,
                    latency_ms=recv_ms,
                    status="RECEIVED",
                )

                choices = getattr(response, "choices", None) or []
                completion_text = choices[0].message.content if choices else ""
                finish_reason = getattr(choices[0], "finish_reason", None) if choices else None
                if not completion_text or not str(completion_text).strip():
                    raise ValueError(
                        f"Empty completion returned by LLM (finish_reason={finish_reason})."
                    )
                parsed_result = self._parse_response(str(completion_text), response_schema)
                log.info(
                    "llm_provider.response_parsed",
                    lifecycle_event="LLM_RESPONSE_VALIDATED",
                    attempt=attempt,
                    retry_count=attempt - 1,
                    status="VALIDATED",
                )

                usage = getattr(response, "usage", None)
                input_tokens = int(getattr(usage, "prompt_tokens", 0) or 0) if usage else 0
                output_tokens = int(getattr(usage, "completion_tokens", 0) or 0) if usage else 0
                latency_ms = round((time.monotonic() - attempt_start) * 1000)

                log.info(
                    "agent_invocation.completed",
                    lifecycle_event="LLM_RESPONSE_VALIDATED",
                    attempt=attempt,
                    retry_count=attempt - 1,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    duration_ms=latency_ms,
                    latency_ms=latency_ms,
                    status="COMPLETED",
                )

                metadata = {
                    "request_id": request_id,
                    "source": active_provider,
                    "provider": active_provider,
                    "status": "success",
                    "retry_count": attempt - 1,
                    "latency_ms": round((time.monotonic() - start_time) * 1000),
                    "prompt_tokens": input_tokens,
                    "completion_tokens": output_tokens,
                    "model_id": active_model,
                    "error": None,
                }
                return parsed_result, metadata

            except Exception as e:
                last_exception = e
                latency_ms = round((time.monotonic() - attempt_start) * 1000)
                error_code, safe_msg, err_details = _classify_error(
                    e, provider=active_provider, model_id=active_model
                )

                if not _is_retryable(e):
                    log.error(
                        "agent_invocation.non_retryable_error",
                        lifecycle_event="AI_ANALYSIS_FAILED",
                        attempt=attempt,
                        retry_count=attempt - 1,
                        error_code=error_code,
                        error=safe_msg,
                        error_type=type(e).__name__,
                        http_status=err_details.get("http_status"),
                        provider_error_type=err_details.get("provider_error_type"),
                        provider_error_code=err_details.get("provider_error_code"),
                        endpoint=err_details.get("endpoint") or (
                            "https://api.groq.com/openai/v1/chat/completions"
                            if active_provider == "groq"
                            else os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
                        ),
                        provider_request_id=err_details.get("provider_request_id"),
                        duration_ms=latency_ms,
                        latency_ms=latency_ms,
                        status="FAILED",
                    )
                    raise AgentInvocationError(
                        f"Agent {self.__class__.__name__} hit non-retryable error ({error_code}): {safe_msg}",
                        original_exception=e,
                        retry_count=attempt - 1,
                        is_retryable_failure=False,
                        error_code=error_code,
                    ) from e

                retry_after = _extract_retry_after_seconds(e)
                sleep_delay = min(retry_after if retry_after is not None else delay, 8.0)
                log.warning(
                    "agent_invocation.retryable_error",
                    lifecycle_event="AI_ANALYSIS_FAILED",
                    attempt=attempt,
                    retry_count=attempt - 1,
                    error_code=error_code,
                    error=safe_msg,
                    error_type=type(e).__name__,
                    http_status=err_details.get("http_status"),
                    provider_error_code=err_details.get("provider_error_code"),
                    next_retry_delay=sleep_delay if attempt < max_retries else None,
                    duration_ms=latency_ms,
                    latency_ms=latency_ms,
                    status="RETRYING" if attempt < max_retries else "FAILED",
                )

            if attempt < max_retries:
                time.sleep(sleep_delay)
                delay *= backoff_factor

        total_latency = round((time.monotonic() - start_time) * 1000)
        final_code, final_msg, final_details = (
            _classify_error(last_exception, provider=active_provider, model_id=active_model)
            if last_exception
            else ("API_ERROR", "Unknown error", {})
        )
        log.error(
            "agent_invocation.failed_all_retries",
            lifecycle_event="AI_ANALYSIS_FAILED",
            max_retries=max_retries,
            retry_count=attempts_made,
            error_code=final_code,
            error=final_msg,
            http_status=final_details.get("http_status"),
            provider_error_code=final_details.get("provider_error_code"),
            duration_ms=total_latency,
            total_latency_ms=total_latency,
            status="FAILED",
        )
        raise AgentInvocationError(
            f"Agent {self.__class__.__name__} failed after {max_retries} retries ({final_code}): {final_msg}",
            original_exception=last_exception,
            retry_count=attempts_made,
            is_retryable_failure=True,
            error_code=final_code,
        )

    def _parse_response(self, completion_text: str, response_schema: Type[T]) -> T:
        """Extract and validate JSON payload against target Pydantic model."""
        clean_text = completion_text.strip()
        if "```json" in clean_text:
            clean_text = clean_text.split("```json")[1].split("```")[0].strip()
        elif "```" in clean_text:
            clean_text = clean_text.split("```")[1].split("```")[0].strip()

        data = json.loads(clean_text)
        return response_schema.model_validate(data)

    @abstractmethod
    def run(self, state: Any) -> dict[str, Any]:
        """Execute agent task within LangGraph workflow graph."""
        pass
