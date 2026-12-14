"""Small OpenAI-compatible model client with tool calling."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Iterator
from urllib.parse import urlsplit, urlunsplit

import httpx

from bazaar_mesh.errors import AppError


logger = logging.getLogger(__name__)
_attribution: ContextVar[dict[str, Any]] = ContextVar("model_attribution", default={})
_counter_lock = threading.Lock()
_in_flight: dict[str, int] = {}


def normalize_endpoint(base_url: str) -> str:
    """Validate a provider URL and return a credential-free completion endpoint."""
    try:
        url = urlsplit(base_url.strip())
        port = url.port
        host = url.hostname
        if (url.scheme not in {"http", "https"} or not host or url.username is not None
                or url.password is not None or url.query or url.fragment
                or any(c.isspace() or ord(c) < 32 for c in base_url)):
            raise ValueError
        host = host.lower()
        authority = f"[{host}]" if ":" in host else host
        if port is not None and port != (443 if url.scheme == "https" else 80):
            authority += f":{port}"
        path = url.path.rstrip("/")
        if not path.endswith("/chat/completions"):
            path += "/chat/completions"
        return urlunsplit((url.scheme, authority, path, "", ""))
    except ValueError as exc:
        raise ModelConfigurationError("Invalid model base URL") from exc


@contextmanager
def model_attribution(**fields: Any) -> Iterator[None]:
    """Attach non-sensitive identifiers to calls within this async context."""
    token = _attribution.set({**_attribution.get(), **fields})
    try:
        yield
    finally:
        _attribution.reset(token)


def model_concurrency() -> dict[str, int]:
    """Snapshot of active HTTP requests in this process, keyed by origin."""
    with _counter_lock:
        return dict(_in_flight)


class ModelConfigurationError(AppError):
    status_code = 409
    code = "model_not_configured"


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    raw_arguments: str = ""


@dataclass
class ModelReply:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    input_tokens: int | None = None
    output_tokens: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)


class ModelClient:
    """One real, configurable tool-calling provider: OpenAI-compatible chat completions."""

    def __init__(
        self,
        *,
        model: str,
        base_url: str,
        api_key_env: str = "OPENAI_API_KEY",
        temperature: float = 0.2,
        timeout: float = 120.0,
    ) -> None:
        self.model = model.strip()
        self.base_url = base_url.strip().rstrip("/")
        self.api_key_env = api_key_env
        self.temperature = temperature
        self.timeout = timeout

    def _endpoint(self) -> str:
        return normalize_endpoint(self.base_url)

    def _headers(self) -> dict[str, str]:
        key = os.environ.get(self.api_key_env, "").strip()
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        elif not (urlsplit(self._endpoint()).scheme == "http" and urlsplit(self._endpoint()).hostname in {"127.0.0.1", "localhost", "::1"}):
            raise ModelConfigurationError(
                f"Model credential environment variable {self.api_key_env} is not set"
            )
        return headers

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str = "auto",
    ) -> ModelReply:
        if not self.model or not self.base_url:
            raise ModelConfigurationError("The model and base URL must be configured")
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice
        endpoint = self._endpoint()
        headers = self._headers()
        # URL paths can contain provider secrets. Instrument only the origin.
        parsed = urlsplit(endpoint)
        origin = urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))
        started = time.monotonic()
        request_id = uuid.uuid4().hex[:12]
        payload_bytes = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        attribution = dict(_attribution.get())
        with _counter_lock:
            _in_flight[origin] = _in_flight.get(origin, 0) + 1
            concurrent = _in_flight[origin]
        logger.info("LLM START room=%s participant=%s model=%s endpoint=%s payload_estimate=%dB active=%d req=%s",
                    attribution.get("task_id", "unknown"), attribution.get("participant_id", "unknown"),
                    self.model, origin, payload_bytes, concurrent, request_id)
        outcome = "error"
        status = None
        reply = None
        try:
            try:
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    response = await client.post(endpoint, headers=headers, json=payload)
            except httpx.HTTPError as exc:
                raise AppError("Model request failed", status_code=502) from exc
            finally:
                with _counter_lock:
                    _in_flight[origin] -= 1
                    if not _in_flight[origin]:
                        del _in_flight[origin]
            status = response.status_code
            if status >= 400:
                outcome = "http_error"
            else:
                outcome = "parse_error"
            reply = self._parse_response(response)
            outcome = "success"
            return reply
        finally:
            duration = time.monotonic() - started
            logger.info("LLM %s room=%s participant=%s model=%s endpoint=%s status=%s in=%s out=%s duration=%.2fs req=%s",
                        "DONE" if outcome == "success" else "FAILED", attribution.get("task_id", "unknown"),
                        attribution.get("participant_id", "unknown"), self.model, origin, status,
                        reply.input_tokens if reply else None, reply.output_tokens if reply else None,
                        duration, request_id, extra={
                "model_endpoint": origin, "model_name": self.model,
                "model_attribution": attribution, "model_outcome": outcome,
                "model_status": status, "model_concurrent": concurrent,
                "model_duration_seconds": duration, "model_request_id": request_id,
                "model_payload_bytes_estimate": payload_bytes,
            })

    @staticmethod
    def _parse_response(response: httpx.Response) -> ModelReply:
        if response.status_code >= 400:
            body = response.text[:2000]
            raise AppError(
                f"Model provider returned HTTP {response.status_code}: {body}", status_code=502
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise AppError("Model provider returned invalid JSON", status_code=502) from exc
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        content = message.get("content") or ""
        if isinstance(content, list):
            content = "\n".join(
                part.get("text", "") for part in content if isinstance(part, dict)
            )
        calls: list[ToolCall] = []
        for index, item in enumerate(message.get("tool_calls") or []):
            function = item.get("function") or {}
            raw = function.get("arguments") or "{}"
            if isinstance(raw, dict):
                arguments = raw
                raw_text = json.dumps(raw)
            else:
                raw_text = str(raw)
                try:
                    arguments = json.loads(raw_text) if raw_text.strip() else {}
                except json.JSONDecodeError:
                    arguments = {}
            if not isinstance(arguments, dict):
                arguments = {}
            calls.append(
                ToolCall(
                    id=item.get("id") or f"call_{index}",
                    name=function.get("name") or "",
                    arguments=arguments,
                    raw_arguments=raw_text,
                )
            )
        usage = data.get("usage") or {}
        return ModelReply(
            content=str(content),
            tool_calls=calls,
            input_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("completion_tokens"),
            raw=data,
        )


class DeterministicModelClient:
    """Test double: returns queued replies without network or paid calls."""

    def __init__(self, replies: list[ModelReply] | None = None) -> None:
        self.replies = replies or []

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str = "auto",
    ) -> ModelReply:
        if self.replies:
            return self.replies.pop(0)
        return ModelReply(content="NO_ACTION")
