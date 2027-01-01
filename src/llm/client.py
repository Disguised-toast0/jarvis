from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from typing import TypeVar

from openai import OpenAI
from pydantic import BaseModel, ValidationError

DEFAULT_BASE_URL = "https://integrate.api.nvidia.com/v1"
DEFAULT_MODEL = "qwen/qwen4-35b-a3b"

T = TypeVar("T", bound=BaseModel)


class LLMError(RuntimeError):
    pass


@dataclass
class ChatUsage:
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0


def extract_json_object(text: str) -> dict:
    if not isinstance(text, str) or not text.strip():
        raise ValueError("empty LLM response")
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    try:
        obj = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("no JSON object found in response") from None
        obj = json.loads(cleaned[start : end + 1])
    if not isinstance(obj, dict):
        raise ValueError("LLM response is not a JSON object")
    return obj


class NvidiaClient:
    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        min_interval: float | None = None,
        timeout: float = 60.0,
    ) -> None:
        key = (api_key if api_key is not None else os.getenv("NVIDIA_API_KEY", "")).strip()
        if not key:
            raise LLMError("NVIDIA_API_KEY is not set")
        self.model = (model or os.getenv("NVIDIA_MODEL") or DEFAULT_MODEL).strip()
        self.base_url = (base_url or os.getenv("NVIDIA_BASE_URL") or DEFAULT_BASE_URL).strip()
        if min_interval is None:
            try:
                min_interval = float(os.getenv("NVIDIA_MIN_INTERVAL", "1.5"))
            except ValueError:
                min_interval = 1.5
        self.min_interval = max(0.0, min_interval)
        self._last_call = 0.0
        self._client = OpenAI(
            api_key=key,
            base_url=self.base_url,
            timeout=timeout,
            max_retries=0,
        )

    def _throttle(self) -> None:
        elapsed = time.monotonic() - self._last_call
        wait = self.min_interval - elapsed
        if wait > 0:
            time.sleep(wait)
        self._last_call = time.monotonic()

    def _call(self, messages: list[dict], max_tokens: int, temperature: float = 0.0) -> tuple[str, ChatUsage]:
        last_error: Exception | None = None
        for attempt in range(3):
            self._throttle()
            try:
                response = self._client.chat.completions.create(
                    model=self.model,
                    messages=messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
                content = response.choices[0].message.content or ""
                usage = getattr(response, "usage", None)
                chat_usage = ChatUsage(
                    model=self.model,
                    prompt_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
                    completion_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
                )
                return content, chat_usage
            except Exception as exc:  # openai SDK raises several subclasses
                last_error = exc
                status = getattr(exc, "status_code", None)
                retriable = status in (408, 409, 429, 500, 502, 503, 504) or status is None
                if attempt < 2 and retriable:
                    time.sleep(1.5 * (2**attempt))
                    continue
                raise LLMError(f"NVIDIA request failed: {exc}") from exc
        raise LLMError(f"NVIDIA request failed: {last_error}")

    def chat_structured(
        self,
        system: str,
        user: str,
        schema: type[T],
        *,
        max_tokens: int = 700,
        repair_attempts: int = 1,
    ) -> tuple[T, ChatUsage]:
        messages: list[dict] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        last_error: Exception | None = None
        for attempt in range(repair_attempts + 1):
            content, usage = self._call(messages, max_tokens=max_tokens)
            try:
                obj = extract_json_object(content)
                parsed = schema.model_validate(obj)
                return parsed, usage
            except (ValueError, ValidationError) as exc:
                last_error = exc
                if attempt < repair_attempts:
                    messages.append({"role": "assistant", "content": content})
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                f"Your reply was invalid ({exc}). Return only one valid JSON "
                                "object matching the required schema, with no extra text."
                            ),
                        }
                    )
        raise LLMError(f"invalid structured response from model: {last_error}")
