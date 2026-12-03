"""OpenRouter (OpenAI-compatible) client for free models: fallback chain, rate limit, tolerant JSON."""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from ..config import Settings
from ..store.db import Store

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)

MIN_INTERVAL_S = 3.5  # stays under ~20 requests/minute on free models


class LLMError(RuntimeError):
    pass


def extract_json(text: str) -> dict:
    """Parse JSON from model output, tolerating code fences and surrounding prose."""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            return json.loads(text[start : end + 1])
        raise


class LLMClient:
    def __init__(self, settings: Settings, store: Store | None = None, client: httpx.Client | None = None):
        self.s = settings
        self.store = store
        self.http = client or httpx.Client(timeout=60)
        self._last_call = 0.0

    @property
    def enabled(self) -> bool:
        return bool(self.s.openrouter_key and self.s.model_chain)

    def _throttle(self) -> None:
        wait = MIN_INTERVAL_S - (time.monotonic() - self._last_call)
        if wait > 0:
            time.sleep(wait)
        self._last_call = time.monotonic()

    def _log(self, purpose: str, model: str, ok: bool, ms: int, prompt: str, err: str = "") -> None:
        if self.store:
            self.store.insert("llm_calls", {
                "ts": datetime.now(timezone.utc).isoformat(), "purpose": purpose, "model": model, "ok": int(ok),
                "latency_ms": ms, "prompt_hash": hashlib.sha1(prompt.encode()).hexdigest()[:12], "error": err[:300],
            })

    def ask(self, purpose: str, system: str, user: str, schema: type[T]) -> tuple[T, str]:
        """Return (validated result, model used). Tries each model in the chain."""
        if not self.enabled:
            raise LLMError("LLM not configured (OPEN_ROUTER_KEY / OPENROUTER_MODEL missing)")
        errors: list[str] = []
        for model in self.s.model_chain:
            for attempt in (1, 2):
                self._throttle()
                t0 = time.monotonic()
                try:
                    r = self.http.post(
                        f"{self.s.openrouter_base_url}/chat/completions",
                        headers={"Authorization": f"Bearer {self.s.openrouter_key}"},
                        json={"model": model, "temperature": 0.2,
                              "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]},
                    )
                    r.raise_for_status()
                    content = r.json()["choices"][0]["message"]["content"]
                    result = schema.model_validate(extract_json(content))
                    self._log(purpose, model, True, int((time.monotonic() - t0) * 1000), user)
                    return result, model
                except (httpx.HTTPError, KeyError, IndexError, ValueError, ValidationError) as exc:
                    msg = f"{model} attempt {attempt}: {type(exc).__name__}"
                    errors.append(msg)
                    self._log(purpose, model, False, int((time.monotonic() - t0) * 1000), user, msg)
                    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (401, 402, 403):
                        raise LLMError(f"OpenRouter auth/credit error HTTP {exc.response.status_code}") from exc
        raise LLMError("all models failed: " + "; ".join(errors))
