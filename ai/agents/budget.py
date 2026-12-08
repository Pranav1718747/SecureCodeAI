"""Centralized per-agent provider/model configuration and token-budget manager."""

from dataclasses import dataclass
import os
import time
from typing import Any, Optional

import httpx
import structlog

logger = structlog.get_logger(__name__)

_CACHE_TTL_SECONDS = 120.0
_KEY_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_MODELS_CACHE: tuple[float, dict[str, dict[str, Any]]] = (0.0, {})

_AGENT_ENV_PREFIX = {
    "SecurityAgent": "SECURITY_AGENT",
    "PatchAgent": "PATCH_AGENT",
    "CriticAgent": "CRITIC_AGENT",
    "PlannerAgent": "PLANNER_AGENT",
    "KnowledgeAgent": "KNOWLEDGE_AGENT",
}

_AGENT_MIN_OUTPUT_TOKENS = {
    "SecurityAgent": 512,
    "PatchAgent": 512,
    "CriticAgent": 256,
    "PlannerAgent": 256,
    "KnowledgeAgent": 256,
}


@dataclass(frozen=True)
class AgentLLMConfig:
    agent_name: str
    provider: str
    model_id: str
    max_output_tokens: int
    min_required_output_tokens: int


@dataclass(frozen=True)
class BudgetDecision:
    decision: str  # "PROCEED" | "REDUCE_MAX_TOKENS" | "INSUFFICIENT_QUOTA"
    effective_max_tokens: int
    requested_max_tokens: int
    available_output_tokens: Optional[int]
    estimated_input_tokens: int
    estimated_cost_usd: float
    limit_remaining_usd: Optional[float]
    is_free_model: bool
    reason: str = ""
    remedy_hint: str = ""


def resolve_llm_provider(has_openrouter_client: bool = False, has_groq_client: bool = False) -> str:
    """Resolve active LLM provider deterministically without silent cross-provider fallback."""
    if has_openrouter_client:
        return "openrouter"
    if has_groq_client:
        return "groq"
    explicit = os.environ.get("LLM_PROVIDER", "").strip().lower()
    if explicit:
        if explicit not in ("openrouter", "groq"):
            raise ValueError(f"Unsupported LLM_PROVIDER '{explicit}'. Expected 'openrouter' or 'groq'.")
        return explicit
    if os.environ.get("OPENROUTER_API_KEY", "").strip():
        return "openrouter"
    if os.environ.get("GROQ_API_KEY", "").strip():
        return "groq"
    return "openrouter"


def resolve_llm_model(provider: str) -> str:
    """Resolve canonical model ID for the given provider from environment configuration."""
    if provider == "openrouter":
        return (
            os.environ.get("OPENROUTER_MODEL", "").strip()
            or os.environ.get("OPENROUTER_MODEL_ID", "").strip()
            or os.environ.get("LLM_MODEL_ID", "").strip()
            or "openai/gpt-4o-mini"
        )
    if provider == "groq":
        return (
            os.environ.get("GROQ_MODEL", "").strip()
            or os.environ.get("LLM_MODEL_ID", "").strip()
            or "qwen/qwen3.8-27b"
        )
    raise ValueError(f"Unsupported provider '{provider}' for model resolution.")


def resolve_agent_config(
    agent_name: str,
    *,
    explicit_model_id: Optional[str] = None,
    default_max_tokens: int = 2048,
    has_openrouter_client: bool = False,
    has_groq_client: bool = False,
) -> AgentLLMConfig:
    """Resolve independent provider, model, and output token budget for a specific agent."""
    prefix = _AGENT_ENV_PREFIX.get(agent_name, agent_name.upper())
    if has_openrouter_client:
        provider = "openrouter"
    elif has_groq_client:
        provider = "groq"
    else:
        agent_provider = os.environ.get(f"{prefix}_PROVIDER", "").strip().lower()
        if agent_provider:
            if agent_provider not in ("openrouter", "groq"):
                raise ValueError(f"Unsupported {prefix}_PROVIDER '{agent_provider}'.")
            provider = agent_provider
        else:
            provider = resolve_llm_provider()

    if explicit_model_id:
        model_id = explicit_model_id
    else:
        agent_model = os.environ.get(f"{prefix}_MODEL", "").strip()
        model_id = agent_model or resolve_llm_model(provider)

    agent_max = os.environ.get(f"{prefix}_MAX_OUTPUT_TOKENS", "").strip()
    env_max = os.environ.get("LLM_MAX_TOKENS", "").strip()
    max_output = int(agent_max) if agent_max else (int(env_max) if env_max else default_max_tokens)
    min_req = _AGENT_MIN_OUTPUT_TOKENS.get(agent_name, 256)
    return AgentLLMConfig(
        agent_name=agent_name,
        provider=provider,
        model_id=model_id,
        max_output_tokens=max_output,
        min_required_output_tokens=min_req,
    )


def fetch_openrouter_key_budget(api_key: str, base_url: str = "https://openrouter.ai/api/v1") -> Optional[dict[str, Any]]:
    """Fetch live OpenRouter key budget/tier metadata with short TTL caching."""
    now = time.monotonic()
    cached = _KEY_CACHE.get(api_key)
    if cached and (now - cached[0]) < _CACHE_TTL_SECONDS:
        return cached[1]
    try:
        resp = httpx.get(
            f"{base_url.rstrip('/')}/key",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=5.0,
        )
        if resp.status_code == 200:
            data = resp.json().get("data") or {}
            _KEY_CACHE[api_key] = (now, data)
            return data
    except Exception as exc:
        logger.debug("openrouter.key_budget_lookup_skipped", error=str(exc)[:120])
    return None


def fetch_openrouter_model_info(
    api_key: str, model_id: str, base_url: str = "https://openrouter.ai/api/v1"
) -> Optional[dict[str, Any]]:
    """Fetch live OpenRouter model pricing and context limits with short TTL caching."""
    global _MODELS_CACHE
    now = time.monotonic()
    if (now - _MODELS_CACHE[0]) < _CACHE_TTL_SECONDS and model_id in _MODELS_CACHE[1]:
        return _MODELS_CACHE[1].get(model_id)
    try:
        resp = httpx.get(
            f"{base_url.rstrip('/')}/models",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=8.0,
        )
        if resp.status_code == 200:
            by_id = {m["id"]: m for m in resp.json().get("data", []) if isinstance(m, dict) and "id" in m}
            _MODELS_CACHE = (now, by_id)
            return by_id.get(model_id)
    except Exception as exc:
        logger.debug("openrouter.model_lookup_skipped", model_id=model_id, error=str(exc)[:120])
    return None


def evaluate_token_budget(
    *,
    provider: str,
    model_id: str,
    prompt_text: str,
    requested_max_tokens: int,
    min_required_output_tokens: int = 512,
    api_key: Optional[str] = None,
    base_url: str = "https://openrouter.ai/api/v1",
    key_info: Optional[dict[str, Any]] = None,
    model_info: Optional[dict[str, Any]] = None,
) -> BudgetDecision:
    """Evaluate whether an LLM request fits within model limits and available account/key budget."""
    est_input_tokens = max(1, len(prompt_text) // 4)
    effective_max = (
        max(requested_max_tokens, 16384)
        if provider == "openrouter" and model_id.endswith(":free")
        else requested_max_tokens
    )

    if provider != "openrouter" or not api_key:
        return BudgetDecision(
            decision="PROCEED",
            effective_max_tokens=effective_max,
            requested_max_tokens=requested_max_tokens,
            available_output_tokens=None,
            estimated_input_tokens=est_input_tokens,
            estimated_cost_usd=0.0,
            limit_remaining_usd=None,
            is_free_model=model_id.endswith(":free"),
        )

    k_info = key_info if key_info is not None else fetch_openrouter_key_budget(api_key, base_url=base_url)
    m_info = model_info if model_info is not None else fetch_openrouter_model_info(api_key, model_id, base_url=base_url)

    context_length = int((m_info or {}).get("context_length") or 0)
    if context_length > 0:
        remaining_context = context_length - est_input_tokens
        if remaining_context < min_required_output_tokens:
            return BudgetDecision(
                decision="INSUFFICIENT_QUOTA",
                effective_max_tokens=0,
                requested_max_tokens=requested_max_tokens,
                available_output_tokens=max(0, remaining_context),
                estimated_input_tokens=est_input_tokens,
                estimated_cost_usd=0.0,
                limit_remaining_usd=(k_info or {}).get("limit_remaining") if isinstance(k_info, dict) else None,
                is_free_model=model_id.endswith(":free"),
                reason=(
                    f"Prompt (~{est_input_tokens} input tokens) leaves only {max(0, remaining_context)} "
                    f"tokens in {model_id} context window ({context_length}), below required {min_required_output_tokens}."
                ),
                remedy_hint="Reduce code context size or switch to a model with a larger context window.",
            )
        effective_max = min(effective_max, remaining_context)

    pricing = (m_info or {}).get("pricing") or {}
    prompt_price = float(pricing.get("prompt") or 0.0)
    completion_price = float(pricing.get("completion") or 0.0)
    is_free = model_id.endswith(":free") or (m_info is not None and prompt_price == 0.0 and completion_price == 0.0)

    # Check free-tier daily request cap
    if is_free and isinstance(k_info, dict):
        free_daily = k_info.get("free_model_daily_requests") or {}
        if isinstance(free_daily, dict) and free_daily.get("remaining") == 0:
            return BudgetDecision(
                decision="INSUFFICIENT_QUOTA",
                effective_max_tokens=effective_max,
                requested_max_tokens=requested_max_tokens,
                available_output_tokens=0,
                estimated_input_tokens=est_input_tokens,
                estimated_cost_usd=0.0,
                limit_remaining_usd=k_info.get("limit_remaining"),
                is_free_model=True,
                reason="OpenRouter free-tier daily request limit reached (0 remaining).",
                remedy_hint="Wait for daily free-tier reset or add OpenRouter credits to use paid models.",
            )
        return BudgetDecision(
            decision="PROCEED",
            effective_max_tokens=effective_max,
            requested_max_tokens=requested_max_tokens,
            available_output_tokens=None,
            estimated_input_tokens=est_input_tokens,
            estimated_cost_usd=0.0,
            limit_remaining_usd=k_info.get("limit_remaining"),
            is_free_model=True,
        )

    # Paid model budget evaluation
    est_input_cost = est_input_tokens * prompt_price
    est_total_cost = est_input_cost + (effective_max * completion_price)
    limit_rem = k_info.get("limit_remaining") if isinstance(k_info, dict) else None

    if limit_rem is not None and completion_price > 0.0:
        usable_budget = max(0.0, float(limit_rem) * 0.90)
        if est_total_cost <= usable_budget:
            return BudgetDecision(
                decision="PROCEED",
                effective_max_tokens=effective_max,
                requested_max_tokens=requested_max_tokens,
                available_output_tokens=int((usable_budget - est_input_cost) / completion_price),
                estimated_input_tokens=est_input_tokens,
                estimated_cost_usd=est_total_cost,
                limit_remaining_usd=float(limit_rem),
                is_free_model=False,
            )
        affordable_out = int((usable_budget - est_input_cost) / completion_price)
        if affordable_out >= min_required_output_tokens:
            return BudgetDecision(
                decision="REDUCE_MAX_TOKENS",
                effective_max_tokens=affordable_out,
                requested_max_tokens=requested_max_tokens,
                available_output_tokens=affordable_out,
                estimated_input_tokens=est_input_tokens,
                estimated_cost_usd=est_input_cost + (affordable_out * completion_price),
                limit_remaining_usd=float(limit_rem),
                is_free_model=False,
                reason=f"Reduced max_tokens from {requested_max_tokens} to {affordable_out} to fit key budget.",
            )
        return BudgetDecision(
            decision="INSUFFICIENT_QUOTA",
            effective_max_tokens=effective_max,
            requested_max_tokens=requested_max_tokens,
            available_output_tokens=max(0, affordable_out),
            estimated_input_tokens=est_input_tokens,
            estimated_cost_usd=est_total_cost,
            limit_remaining_usd=float(limit_rem),
            is_free_model=False,
            reason=(
                f"Model '{model_id}' requires at least {min_required_output_tokens} output tokens "
                f"(requested {requested_max_tokens}), but key budget only affords {max(0, affordable_out)}."
            ),
            remedy_hint="Add OpenRouter credits, increase the key spending limit, or configure a free model.",
        )

    return BudgetDecision(
        decision="PROCEED",
        effective_max_tokens=effective_max,
        requested_max_tokens=requested_max_tokens,
        available_output_tokens=None,
        estimated_input_tokens=est_input_tokens,
        estimated_cost_usd=est_total_cost,
        limit_remaining_usd=float(limit_rem) if limit_rem is not None else None,
        is_free_model=False,
    )
