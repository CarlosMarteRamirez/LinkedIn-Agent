"""Unit tests for ollama_client module."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import httpx
import pytest

from src.ollama_client import OllamaClient, OllamaError, parse_json_response


def test_parse_json_response_valid() -> None:
    content = '{"score": 87, "recommendation": "apply", "reason": "Good match"}'
    parsed = parse_json_response(content)
    assert parsed["score"] == 87
    assert parsed["recommendation"] == "apply"


def test_parse_json_response_with_markdown_fence() -> None:
    content = '```json\n{"score": 75, "recommendation": "skip", "reason": "Low fit"}\n```'
    parsed = parse_json_response(content)
    assert parsed["score"] == 75


def test_parse_json_response_invalid_raises() -> None:
    with pytest.raises(OllamaError):
        parse_json_response("not json at all")


@patch("src.ollama_client.httpx.Client")
def test_health_check_connection_error(mock_client_cls: MagicMock) -> None:
    mock_client = MagicMock()
    mock_client.get.side_effect = httpx.ConnectError("connection refused")
    mock_client_cls.return_value = mock_client

    client = OllamaClient()
    assert client.health_check() is False


@patch("src.ollama_client.httpx.Client")
def test_health_check_model_found(mock_client_cls: MagicMock) -> None:
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.json.return_value = {
        "models": [{"name": "qwen3:14b"}, {"name": "llama3:latest"}],
    }
    mock_client.get.return_value = mock_response
    mock_client_cls.return_value = mock_client

    client = OllamaClient()
    assert client.health_check() is True


@patch("src.ollama_client.httpx.Client")
def test_chat_returns_content(mock_client_cls: MagicMock) -> None:
    mock_client = MagicMock()
    mock_tags_response = MagicMock()
    mock_tags_response.json.return_value = {
        "models": [{"name": "qwen3:14b"}],
    }
    mock_chat_response = MagicMock()
    mock_chat_response.json.return_value = {
        "message": {"content": '{"score": 90, "recommendation": "apply", "reason": "ok"}'},
    }
    mock_client.get.return_value = mock_tags_response
    mock_client.post.return_value = mock_chat_response
    mock_client_cls.return_value = mock_client

    client = OllamaClient()
    content = client.chat("prompt", "system")
    assert "score" in content
