"""LLM wrapper tests: retry when Groq rejects a non-JSON generation."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from agent import llm
from app.config import Settings
from app.schemas import ChatMessage


class _FakeResponse:
    def __init__(self, status: int, payload: dict, text: str = "") -> None:
        self.status_code = status
        self._payload = payload
        self.text = text

    def json(self) -> dict:
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("POST", llm.GROQ_CHAT_URL)
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError("error", request=request, response=response)


class _FakeClient:
    responses: list[_FakeResponse] = []
    payloads: list[dict] = []

    def __init__(self, *args, **kwargs) -> None:
        pass

    async def __aenter__(self) -> _FakeClient:
        return self

    async def __aexit__(self, *exc) -> None:
        return None

    async def post(self, url: str, *, headers: dict, json: dict) -> _FakeResponse:
        self.payloads.append(json)
        return self.responses.pop(0)


def test_groq_retries_json_validate_failed_then_drops_json_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(
        llm_provider="groq", groq_api_key="test-key", groq_model="test-model"
    )
    _FakeClient.payloads = []
    _FakeClient.responses = [
        _FakeResponse(400, {}, text='{"error": {"code": "json_validate_failed"}}'),
        _FakeResponse(
            200,
            {"choices": [{"message": {"content": '{"reply": "ok"}'}}]},
        ),
    ]
    monkeypatch.setattr(llm.httpx, "AsyncClient", _FakeClient)

    raw = asyncio.run(
        llm.complete([ChatMessage(role="user", content="hi")], settings=settings)
    )
    assert raw == '{"reply": "ok"}'
    assert len(_FakeClient.payloads) == 2
    assert "response_format" in _FakeClient.payloads[0]
    assert "response_format" not in _FakeClient.payloads[1]
