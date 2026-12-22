"""Ollama provider adapter using the standard library HTTP client."""
from __future__ import annotations

import json
import os
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from repopilot.providers.base import LLMProvider


class OllamaAdapter(LLMProvider):
    """Provider-independent adapter for a local or hosted Ollama server."""

    def __init__(self, model: str | None = None, host: str | None = None) -> None:
        self.model = model or os.getenv("OLLAMA_MODEL", "llama3.2")
        self.host = (host or os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434")).rstrip("/")
        self.last_usage: dict[str, Any] = {}

    def _request(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None) -> dict[str, Any]:
        normalized = []
        for item in messages:
            message = dict(item)
            if message.get("role") == "assistant" and message.get("tool_calls"):
                message["tool_calls"] = [
                    {"type": "function", "function": {
                        "name": call["name"],
                        "arguments": call.get("arguments", {}),
                    }}
                    for call in message["tool_calls"]
                ]
            normalized.append(message)
        payload: dict[str, Any] = {"model": self.model, "messages": normalized, "stream": False}
        if tools:
            payload["tools"] = tools
        request = Request(
            f"{self.host}/api/chat", data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        try:
            with urlopen(request, timeout=120) as response:
                result = json.loads(response.read().decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Ollama request failed: {exc}") from exc
        if not isinstance(result, dict) or not isinstance(result.get("message"), dict):
            raise TypeError("Ollama returned an invalid chat response.")
        prompt_tokens = result.get("prompt_eval_count")
        response_tokens = result.get("eval_count")
        if isinstance(prompt_tokens, int) and isinstance(response_tokens, int):
            self.last_usage = {"total_tokens": prompt_tokens + response_tokens}
        else:
            self.last_usage = {}
        return result

    def chat(self, messages: list[dict[str, str]]) -> str:
        result = self._request(messages, None)
        content = result["message"].get("content")
        if not isinstance(content, str) or not content:
            raise RuntimeError("Ollama returned an empty text response.")
        return content

    def chat_with_tools(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
        result = self._request(messages, tools)
        message = result["message"]
        calls = []
        for index, call in enumerate(message.get("tool_calls", []), start=1):
            function = call.get("function", {})
            if not isinstance(function, dict) or not isinstance(function.get("name"), str):
                continue
            calls.append({"id": f"ollama_{index}", "name": function["name"],
                          "arguments": function.get("arguments", {})})
        return {"text": message.get("content", ""), "tool_calls": calls}
