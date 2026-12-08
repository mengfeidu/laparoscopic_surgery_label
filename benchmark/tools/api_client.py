#!/usr/bin/env python3
"""OpenAI-compatible API client and resilient JSON parser for benchmark tools."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable

from dotenv import load_dotenv
import requests


REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BASE_URL = "https://api3.xhub.chat/v1"
DEFAULT_MODEL = "gemini-4-argon"
KEY_ENV_ORDER = ("BENCHMARK_API_KEY", "XHUB_API_KEY", "ANNOTATION_API_KEY", "OPENAI_API_KEY")
TRANSIENT_HTTP_STATUSES = {408, 429, 500, 502, 503, 504}
FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL | re.IGNORECASE)


class ApiClientError(RuntimeError):
    """Raised when an API call or response validation fails safely."""


def load_api_key(env_file: Path | None = None) -> tuple[str, list[str]]:
    """Load API key from environment or repo .env without logging secrets."""
    target_env = env_file if env_file is not None else REPO_ROOT / ".env"
    if target_env.is_file():
        load_dotenv(target_env, override=False)
    secrets = []
    chosen = ""
    for name in KEY_ENV_ORDER:
        val = os.environ.get(name, "").strip()
        if val:
            if "\r" in val or "\n" in val:
                raise ApiClientError(f"Environment variable {name} contains newline characters.")
            secrets.append(val)
            if not chosen:
                chosen = val
    if not chosen:
        raise ApiClientError(
            "API key not found. Please set BENCHMARK_API_KEY or XHUB_API_KEY in environment or .env."
        )
    return chosen, secrets


def resolve_base_url(base_url: str | None = None) -> str:
    """Resolve OpenAI-compatible /v1 base URL."""
    url = (
        base_url
        or os.environ.get("BENCHMARK_BASE_URL")
        or os.environ.get("XHUB_BASE_URL")
        or DEFAULT_BASE_URL
    ).strip().rstrip("/")
    if not url.startswith("https://") and not url.startswith("http://localhost") and not url.startswith("http://127.0.0.1"):
        raise ApiClientError("Base URL must use HTTPS (except localhost).")
    return url


def redact_secrets(text: str, secrets: list[str]) -> str:
    """Scrub any API key substrings from error or log messages."""
    out = str(text)
    for secret in sorted(set(secrets), key=len, reverse=True):
        if secret:
            out = out.replace(secret, "[REDACTED_KEY]")
    return out


def _strip_dict_keys(obj: Any) -> Any:
    """Recursively strip surrounding whitespace from dictionary keys."""
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            ck = k.strip() if isinstance(k, str) else k
            cleaned[ck] = _strip_dict_keys(v)
        return cleaned
    if isinstance(obj, list):
        return [_strip_dict_keys(item) for item in obj]
    return obj


def parse_llm_json(raw_text: str) -> dict[str, Any]:
    """Parse JSON object from LLM output, repairing fences, mid-key newlines, and padded keys."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise ValueError("Empty response content")

    text = raw_text.strip()
    fence_match = FENCE_RE.match(text)
    if fence_match:
        text = fence_match.group(1).strip()

    def reject_constant(token: str) -> None:
        raise ValueError(f"Non-finite JSON constant not allowed: {token}")

    def decode(candidate: str) -> Any:
        return json.loads(candidate, parse_constant=reject_constant)

    candidates = [text]
    if "\n" in text or "\r" in text:
        candidates.append(text.replace("\r", "").replace("\n", ""))

    first_brace = text.find("{")
    last_brace = text.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        sliced = text[first_brace : last_brace + 1]
        if sliced not in candidates:
            candidates.append(sliced)
        if "\n" in sliced or "\r" in sliced:
            sliced_flat = sliced.replace("\r", "").replace("\n", "")
            if sliced_flat not in candidates:
                candidates.append(sliced_flat)

    last_err: Exception | None = None
    for cand in candidates:
        try:
            parsed = decode(cand)
            if not isinstance(parsed, dict):
                raise ValueError("Top-level JSON value must be an object")
            return _strip_dict_keys(parsed)
        except (ValueError, TypeError) as exc:
            last_err = exc
    raise ValueError(f"Failed to parse JSON object: {last_err}")


def _extract_usage(body: dict[str, Any], latency_sec: float, attempts: int, fallback_model: str) -> dict[str, Any]:
    usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    p_tok = int(usage.get("prompt_tokens") or 0)
    c_tok = int(usage.get("completion_tokens") or 0)
    t_tok = int(usage.get("total_tokens") or (p_tok + c_tok))
    resp_model = body.get("model") if isinstance(body.get("model"), str) else fallback_model
    return {
        "prompt_tokens": p_tok,
        "completion_tokens": c_tok,
        "total_tokens": t_tok,
        "latency_sec": round(latency_sec, 3),
        "attempts": attempts,
        "response_model": resp_model[:200],
    }


class ChatCompletionClient:
    """Thread-safe OpenAI-compatible /chat/completions client with JSON repair & retries."""

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        secrets: list[str] | None = None,
        attempts: int = 3,
        read_timeout: float = 180.0,
    ) -> None:
        if api_key is None:
            key, loaded_secrets = load_api_key()
            self._key = key
            self._secrets = loaded_secrets
        else:
            self._key = api_key
            self._secrets = list(secrets or [api_key])
        self.base_url = resolve_base_url(base_url)
        self.endpoint = f"{self.base_url}/chat/completions"
        self.attempts = max(1, attempts)
        self.read_timeout = read_timeout
        self._thread_local = threading.local()

    def _session(self) -> requests.Session:
        sess = getattr(self._thread_local, "session", None)
        if sess is None:
            sess = requests.Session()
            self._thread_local.session = sess
        return sess

    def complete_json(
        self,
        messages: list[dict[str, Any]],
        model: str = DEFAULT_MODEL,
        max_tokens: int = 4096,
        validator: Callable[[dict[str, Any]], Any] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Call chat completions at temperature=0 and validate parsed JSON response."""
        last_error = "unknown error"
        correction_msg: str | None = None
        total_prompt = 0
        total_completion = 0
        t_start = time.monotonic()

        for attempt in range(1, self.attempts + 1):
            req_messages = list(messages)
            if correction_msg:
                req_messages = req_messages + [
                    {
                        "role": "user",
                        "content": (
                            f"上一次返回未通过校验：{correction_msg}。"
                            "请严格只输出一个合法的单行 JSON 对象，不要使用 Markdown 代码块。"
                        ),
                    }
                ]
            payload = {
                "model": model,
                "temperature": 0,
                "max_tokens": max_tokens,
                "messages": req_messages,
            }
            try:
                resp = self._session().post(
                    self.endpoint,
                    headers={
                        "Authorization": f"Bearer {self._key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                    timeout=(30, self.read_timeout),
                    allow_redirects=False,
                )
            except requests.RequestException as exc:
                last_error = redact_secrets(f"Network error: {type(exc).__name__}", self._secrets)
                if attempt == self.attempts:
                    raise ApiClientError(last_error) from None
                time.sleep(min(1.0 * (2 ** (attempt - 1)), 8.0))
                continue

            if resp.status_code != 200:
                last_error = f"HTTP {resp.status_code}"
                if resp.status_code in {401, 403} or resp.status_code not in TRANSIENT_HTTP_STATUSES:
                    raise ApiClientError(f"API rejected request with {last_error}")
                if attempt == self.attempts:
                    raise ApiClientError(f"API failed after {attempt} attempts with {last_error}")
                time.sleep(min(1.0 * (2 ** (attempt - 1)), 8.0))
                continue

            try:
                body = resp.json()
                usage = _extract_usage(body, time.monotonic() - t_start, attempt, model)
                total_prompt += usage["prompt_tokens"]
                total_completion += usage["completion_tokens"]

                choices = body.get("choices")
                if not isinstance(choices, list) or not choices:
                    raise ValueError("Missing choices in API response")
                choice = choices[0]
                finish_reason = choice.get("finish_reason")
                message = choice.get("message") or {}
                if message.get("refusal") or finish_reason == "content_filter":
                    raise ApiClientError("API refused request due to content policy")
                if finish_reason == "length":
                    raise ValueError(f"Response truncated (finish_reason=length, max_tokens={max_tokens})")

                content = message.get("content")
                if isinstance(content, list):
                    content = "".join(
                        part.get("text", "") for part in content if isinstance(part, dict)
                    )
                parsed = parse_llm_json(content or "")
                if validator is not None:
                    validated = validator(parsed)
                    if isinstance(validated, dict):
                        parsed = validated

                usage["prompt_tokens"] = total_prompt
                usage["completion_tokens"] = total_completion
                usage["total_tokens"] = total_prompt + total_completion
                return parsed, usage
            except ApiClientError:
                raise
            except (ValueError, TypeError, KeyError) as exc:
                correction_msg = redact_secrets(str(exc), self._secrets)
                last_error = correction_msg
                if attempt < self.attempts:
                    time.sleep(min(0.8 * (2 ** (attempt - 1)), 6.0))

        raise ApiClientError(f"API validation failed after {self.attempts} attempts: {last_error}")
