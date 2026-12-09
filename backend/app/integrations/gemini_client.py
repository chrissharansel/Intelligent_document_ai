"""
Thin wrapper around the Google Gen AI SDK (google-genai). Gemini is the only LLM.

* The API key stays on the server (GEMINI_API_KEY); nothing here touches a database.
* Transient failures (429, 5xx, timeouts, network) are retried with backoff and
  then surfaced as typed errors the API layer turns into clear messages.
"""
from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass

from app.core.perf import log_timing
from app.core.config import Settings
from app.core.exceptions import LLMConfigurationError, LLMError, LLMRateLimitError

log = logging.getLogger(__name__)


@dataclass
class ChatTurn:
    role: str      # "user" | "model"
    text: str


class GeminiClient:
    def __init__(self, settings: Settings, client=None):
        self.settings = settings
        self.model = settings.gemini_model
        self._client = client
        self._health_cache: tuple[float, dict] | None = None

    @property
    def configured(self) -> bool:
        return bool(self.settings.gemini_api_key) or self._client is not None

    def _get_client(self):
        if self._client is None:
            if not self.settings.gemini_api_key:
                raise LLMConfigurationError("Gemini is not configured: set GEMINI_API_KEY on the server")
            from google import genai
            from google.genai import types
            self._client = genai.Client(
                api_key=self.settings.gemini_api_key,
                http_options=types.HttpOptions(timeout=self.settings.gemini_timeout_seconds * 1000))
        return self._client

    def _config(self, system_instruction: str | None, json_output: bool, max_tokens: int | None,
                temperature: float | None):
        from google.genai import types
        kwargs = dict(system_instruction=system_instruction,
                      temperature=self.settings.gemini_temperature if temperature is None else temperature,
                      max_output_tokens=max_tokens or self.settings.gemini_max_output_tokens)
        if json_output:
            kwargs["response_mime_type"] = "application/json"
        if self.settings.gemini_thinking_level:
            kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=self.settings.gemini_thinking_level)
        return types.GenerateContentConfig(**kwargs)

    @staticmethod
    def _contents(turns: list[ChatTurn]):
        from google.genai import types
        return [types.Content(role=t.role, parts=[types.Part.from_text(text=t.text)]) for t in turns if t.text]

    def generate(self, turns: list[ChatTurn], system_instruction: str | None = None, json_output: bool = False,
                 max_tokens: int | None = None, temperature: float | None = None) -> str:
        from google.genai import errors

        client = self._get_client()
        config = self._config(system_instruction, json_output, max_tokens, temperature)
        contents = self._contents(turns)
        delay = 1.5
        last: Exception | None = None
        started = time.perf_counter()
        deadline = started + float(getattr(self.settings, "gemini_deadline_seconds", 0) or 0)

        def can_retry(wait: float) -> bool:
            # Retries stop when they would overrun the overall budget for this call, so a slow
            # Gemini cannot hold a request for max_retries x timeout seconds.
            return deadline <= started or time.perf_counter() + wait < deadline

        for attempt in range(1, self.settings.gemini_max_retries + 1):
            try:
                t_call = time.perf_counter()
                resp = client.models.generate_content(model=self.model, contents=contents, config=config)
                log_timing("gemini.generate", time.perf_counter() - t_call, attempt=attempt, model=self.model)
                text = getattr(resp, "text", None)
                if not text:
                    reason = None
                    try:
                        reason = resp.candidates[0].finish_reason
                    except (AttributeError, IndexError, TypeError):
                        pass
                    raise LLMError(f"Gemini returned no text (finish reason: {reason or 'unknown'})")
                return text
            except errors.APIError as exc:
                code = getattr(exc, "code", None)
                last = exc
                if code in (400,) and "API key" in str(exc):
                    raise LLMConfigurationError("Gemini rejected the API key") from exc
                if code in (401, 403):
                    raise LLMConfigurationError(f"Gemini authorisation failed ({code})") from exc
                if code == 404:
                    raise LLMConfigurationError(f"Gemini model '{self.model}' is not available. "
                                                f"Set GEMINI_MODEL to a supported model.") from exc
                if code == 429 or (code and code >= 500):
                    wait = delay * (1 + random.random() * 0.3)
                    if attempt < self.settings.gemini_max_retries and can_retry(wait):
                        log.warning("Gemini %s (attempt %d); retrying in %.1fs", code, attempt, wait)
                        time.sleep(wait)
                        delay *= 2
                        continue
                    if code == 429:
                        raise LLMRateLimitError("Gemini rate limit reached. Please retry shortly.") from exc
                    raise LLMError("Gemini is temporarily unavailable. Please retry shortly.") from exc
                raise LLMError(f"Gemini request failed ({code}): {str(exc)[:300]}") from exc
            except LLMError:
                raise
            except Exception as exc:  # noqa: BLE001 - timeouts / network errors from httpx
                last = exc
                if attempt < self.settings.gemini_max_retries and can_retry(delay):
                    log.warning("Gemini call failed (%s); retrying", type(exc).__name__)
                    time.sleep(delay)
                    delay *= 2
                    continue
                raise LLMError(f"Gemini request failed: {type(exc).__name__}") from exc
        raise LLMError(f"Gemini request failed: {last}")

    def health(self, live: bool = False) -> dict:
        info = {"provider": "gemini", "model": self.model, "configured": self.configured}
        if not self.configured:
            return {**info, "status": "not_configured"}
        if not live:
            return {**info, "status": "configured"}
        if self._health_cache and time.time() - self._health_cache[0] < 300:
            return self._health_cache[1]
        try:
            self.generate([ChatTurn("user", "Reply with the single word OK.")], max_tokens=512)
            result = {**info, "status": "ok"}
        except LLMError as exc:
            result = {**info, "status": "error", "detail": exc.message}
        self._health_cache = (time.time(), result)
        return result
