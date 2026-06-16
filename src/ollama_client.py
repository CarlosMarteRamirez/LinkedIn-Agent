"""HTTP client for the local Ollama API."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx

from src.config import Settings, get_settings
from src.logging_config import get_logger

logger = get_logger("ollama")


class OllamaError(Exception):
    """Raised when an Ollama API request fails."""


class OllamaClient:
    """Thin wrapper over Ollama's chat API."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.model = self.settings.ollama_model
        self._resolved_model: str | None = None
        self._client = httpx.Client(
            base_url=self.settings.ollama_base_url.rstrip("/"),
            timeout=self.settings.ollama_timeout_seconds,
        )

    def list_models(self) -> list[str]:
        """Return installed Ollama model names."""
        try:
            response = self._client.get("/api/tags")
            response.raise_for_status()
            models = response.json().get("models", [])
            return [str(m.get("name", "")) for m in models if m.get("name")]
        except httpx.HTTPError:
            return []

    def is_server_running(self) -> bool:
        try:
            response = self._client.get("/api/tags")
            response.raise_for_status()
            return True
        except httpx.HTTPError:
            return False

    def _resolve_model(self) -> str | None:
        """Resolve configured model name to an available Ollama model tag."""
        if self._resolved_model:
            return self._resolved_model

        model_names = self.list_models()
        if not model_names:
            return None

        if self.model in model_names:
            self._resolved_model = self.model
            return self._resolved_model

        prefix = f"{self.model}:"
        for name in model_names:
            if name.startswith(prefix):
                self._resolved_model = name
                logger.info("Resolved model %s -> %s", self.model, name)
                return self._resolved_model

        configured_base = self.model.split(":")[0]
        for name in model_names:
            if name.split(":")[0] == configured_base:
                self._resolved_model = name
                logger.info("Resolved model %s -> %s", self.model, name)
                return self._resolved_model

        return None

    def describe_availability_error(self) -> str:
        """Human-readable hint when Ollama is unavailable."""
        if not self.is_server_running():
            return (
                "Ollama no está corriendo. En otra terminal ejecuta:\n"
                "  ollama serve"
            )
        models = self.list_models()
        base = self.settings.ollama_model.split(":")[0]
        return (
            f"Modelo '{self.settings.ollama_model}' no encontrado.\n"
            f"Modelos instalados: {', '.join(models) or '(ninguno)'}\n"
            f"Instala uno con:\n"
            f"  ollama pull {base}"
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> OllamaClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def health_check(self) -> bool:
        """Verify Ollama is running and the configured model is available."""
        if not self.is_server_running():
            logger.error("Ollama server is not running (start with: ollama serve)")
            return False
        resolved = self._resolve_model()
        if resolved is None:
            logger.error("Model %s not found in Ollama", self.model)
            return False
        return True

    def chat(self, prompt: str, system: str) -> str:
        """Send a chat request and return the assistant message content."""
        model = self._resolve_model()
        if model is None:
            raise OllamaError(f"Model {self.model} is not available in Ollama")

        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            "stream": False,
        }
        try:
            logger.debug("Ollama chat request model=%s prompt_len=%d", model, len(prompt))
            response = self._client.post("/api/chat", json=payload)
            response.raise_for_status()
            data = response.json()
            content = data.get("message", {}).get("content", "")
            if not content:
                raise OllamaError("Empty response from Ollama")
            logger.debug("Ollama response length=%d", len(content))
            return str(content)
        except httpx.HTTPError as exc:
            raise OllamaError(f"Ollama chat request failed: {exc}") from exc

    def chat_json(self, prompt: str, system: str) -> dict[str, Any]:
        """Send a chat request and parse JSON from the response."""
        content = self.chat(prompt, system)
        return parse_json_response(content)


def parse_json_response(content: str) -> dict[str, Any]:
    """Extract and parse JSON from a model response, handling markdown fences."""
    stripped = content.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", stripped, re.DOTALL)
    if fence_match:
        stripped = fence_match.group(1)
    else:
        brace_match = re.search(r"\{.*\}", stripped, re.DOTALL)
        if brace_match:
            stripped = brace_match.group(0)

    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise OllamaError(f"Failed to parse JSON from Ollama response: {exc}") from exc

    if not isinstance(parsed, dict):
        raise OllamaError("Ollama response JSON must be an object")
    return parsed
