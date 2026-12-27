"""Provider-agnostic LLM client backed by LiteLLM with structured Pydantic outputs."""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable
from typing import TypeVar

from pydantic import BaseModel

from submitsafe.core.config import AppConfig

# Prevent LiteLLM from fetching remote GitHub cost maps on every startup (avoids 20-30s hangs)
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

TModel = TypeVar("TModel", bound=BaseModel)


def _extract_json_block(text: str) -> str:
    """Strip markdown code fences if a model wraps JSON in ```json ... ```."""
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", cleaned, flags=re.DOTALL)
    if fence:
        return fence.group(1).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        return cleaned[start : end + 1]
    return cleaned


class LiteLLMClient:
    """Implements LLMClientProtocol using LiteLLM with polite rate-limit retries."""

    def __init__(
        self,
        config: AppConfig,
        max_retries: int = 2,
        timeout_sec: int = 30,
        on_event: Callable[[str], None] | None = None,
    ) -> None:
        self.config = config
        self.max_retries = max_retries
        self.timeout_sec = timeout_sec
        self.on_event = on_event
        self._call_count = 0

    def _emit(self, msg: str) -> None:
        if self.on_event:
            self.on_event(msg)

    @property
    def model_name(self) -> str:
        return self.config.llm_model

    @property
    def call_count(self) -> int:
        return self._call_count

    def _apply_provider_env(self) -> dict[str, str]:
        kwargs: dict[str, str] = {}
        if self.config.llm_provider == "gemini" and self.config.gemini_api_key:
            os.environ["GEMINI_API_KEY"] = self.config.gemini_api_key
        elif self.config.llm_provider == "groq" and self.config.groq_api_key:
            os.environ["GROQ_API_KEY"] = self.config.groq_api_key
        elif self.config.llm_provider == "ollama" and self.config.ollama_api_base:
            kwargs["api_base"] = self.config.ollama_api_base
        return kwargs

    def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[TModel],
    ) -> TModel:
        if not self.config.is_llm_configured():
            raise RuntimeError(
                f"LLM provider '{self.config.llm_provider}' is not configured. "
                "Run `submitsafe init` to set up your API key."
            )

        try:
            import litellm  # type: ignore[import-untyped]
            litellm.suppress_debug_info = True
            litellm.drop_params = True
        except ImportError as exc:
            raise RuntimeError("`litellm` is required for LLM agent calls.") from exc

        extra_kwargs = self._apply_provider_env()
        schema_json = json.dumps(response_model.model_json_schema(), indent=2)
        strict_system = (
            f"{system_prompt}\n\n"
            "You MUST respond with ONLY a valid JSON object matching this exact JSON Schema "
            "(no extra prose, no markdown outside JSON):\n"
            f"{schema_json}"
        )

        last_err: Exception | None = None
        for attempt in range(self.max_retries):
            t0 = time.monotonic()
            try:
                self._call_count += 1
                self._emit(
                    f"LLM call #{self._call_count} -> {self.config.llm_model} "
                    f"({response_model.__name__}, attempt {attempt + 1}/{self.max_retries}, timeout={self.timeout_sec}s)..."
                )
                resp = litellm.completion(
                    model=self.config.llm_model,
                    messages=[
                        {"role": "system", "content": strict_system},
                        {"role": "user", "content": user_prompt},
                    ],
                    response_format={"type": "json_object"},
                    reasoning_effort="low",
                    timeout=self.timeout_sec,
                    **extra_kwargs,
                )
                elapsed = round(time.monotonic() - t0, 2)
                self._emit(f"LLM call #{self._call_count} completed in {elapsed}s.")
                content = resp.choices[0].message.content or "{}"
                parsed_json = _extract_json_block(content)
                return response_model.model_validate_json(parsed_json)
            except Exception as exc:
                last_err = exc
                elapsed = round(time.monotonic() - t0, 2)
                self._emit(
                    f"LLM attempt {attempt + 1} failed after {elapsed}s: {type(exc).__name__}"
                )
                msg = str(exc).lower()
                # Fail fast on non-retryable client errors (invalid model 404, bad API key 401/403, bad params)
                if any(
                    code in msg
                    for code in ("404", "not_found", "401", "403", "api_key_invalid", "unsupportedparamserror")
                ):
                    break
                is_rate_limit = "429" in msg or "rate limit" in msg or "quota" in msg
                if is_rate_limit and attempt < self.max_retries - 1:
                    time.sleep(2 ** (attempt + 1))
                    continue
                if attempt < self.max_retries - 1:
                    time.sleep(1)
                    continue
                break

        raise RuntimeError(
            f"LLM structured call failed after {self.max_retries} attempts: {last_err}"
        ) from last_err
