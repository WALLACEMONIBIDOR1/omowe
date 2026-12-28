"""Small async LLM wrapper for the providers listed in app/config.py.

Supported providers: gemini, groq, openrouter. All calls read settings through
``get_settings()``; keys never appear in code or logs.
"""

from __future__ import annotations

import httpx

from app.config import Settings, get_settings
from app.schemas import ChatMessage

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"
GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
OPENROUTER_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"


class LLMError(RuntimeError):
    """Raised when the active LLM provider is misconfigured or returns an error."""


async def complete(
    messages: list[ChatMessage],
    *,
    temperature: float = 0.2,
    settings: Settings | None = None,
) -> str:
    """Send a chat conversation to the active provider and return the text reply."""
    settings = settings or get_settings()
    provider = settings.llm_provider
    if provider == "gemini":
        return await _complete_gemini(messages, temperature, settings)
    if provider == "groq":
        return await _complete_openai_compatible(
            messages,
            temperature,
            settings,
            GROQ_CHAT_URL,
            settings.groq_api_key,
            settings.groq_model,
            "Groq",
            json_mode=True,
        )
    if provider == "openrouter":
        return await _complete_openai_compatible(
            messages,
            temperature,
            settings,
            OPENROUTER_CHAT_URL,
            settings.openrouter_api_key,
            settings.openrouter_model,
            "OpenRouter",
            json_mode=False,
        )
    raise LLMError(f"Unsupported LLM provider: {provider}")


async def _complete_gemini(
    messages: list[ChatMessage], temperature: float, settings: Settings
) -> str:
    if not settings.gemini_api_key.strip():
        raise LLMError("GEMINI_API_KEY is not set")
    system_text = "\n\n".join(m.content for m in messages if m.role == "system")
    contents = [
        {
            "role": "model" if m.role == "assistant" else "user",
            "parts": [{"text": m.content}],
        }
        for m in messages
        if m.role in ("user", "assistant")
    ]
    payload: dict[str, object] = {
        "contents": contents,
        "generationConfig": {"temperature": temperature, "responseMimeType": "application/json"},
    }
    if system_text:
        payload["systemInstruction"] = {"parts": [{"text": system_text}]}
    url = f"{GEMINI_BASE_URL}/{settings.gemini_model}:generateContent"
    try:
        async with httpx.AsyncClient(timeout=settings.llm_timeout_seconds) as client:
            response = await client.post(
                url, params={"key": settings.gemini_api_key.strip()}, json=payload
            )
            response.raise_for_status()
            data = response.json()
    except httpx.HTTPStatusError as exc:
        # Do not include the request URL: the Gemini key travels in the query string.
        raise LLMError(f"Gemini request failed: HTTP {exc.response.status_code}") from None
    except httpx.HTTPError as exc:
        raise LLMError(f"Gemini request failed: {type(exc).__name__}") from None
    except ValueError as exc:
        raise LLMError(f"Gemini returned invalid JSON: {exc}") from exc
    try:
        parts = data["candidates"][0]["content"]["parts"]
        text = "".join(str(part.get("text", "")) for part in parts)
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError("Gemini response has no text content") from exc
    if not text.strip():
        raise LLMError("Gemini returned an empty reply")
    return text


async def _complete_openai_compatible(
    messages: list[ChatMessage],
    temperature: float,
    settings: Settings,
    url: str,
    api_key: str,
    model: str,
    label: str,
    *,
    json_mode: bool,
) -> str:
    if not api_key.strip():
        raise LLMError(f"{label} API key is not set")
    headers = {
        "Authorization": f"Bearer {api_key.strip()}",
        "Content-Type": "application/json",
    }
    # Groq's json_object mode can fail at decode time when the model writes plain
    # text. Retry; the final attempt drops response_format so the parser can still
    # read fenced JSON from the reply.
    attempts = 2 if json_mode else 1
    data: object = None
    async with httpx.AsyncClient(timeout=settings.llm_timeout_seconds) as client:
        for attempt in range(attempts):
            payload: dict[str, object] = {
                "model": model,
                "messages": [{"role": m.role, "content": m.content} for m in messages],
                "temperature": temperature,
            }
            if json_mode and attempt < attempts - 1:
                payload["response_format"] = {"type": "json_object"}
            try:
                response = await client.post(url, headers=headers, json=payload)
                if response.status_code == 400 and json_mode:
                    body = response.text
                    if "json_validate_failed" in body and attempt < attempts - 1:
                        continue
                response.raise_for_status()
                data = response.json()
                break
            except httpx.HTTPStatusError as exc:
                raise LLMError(
                    f"{label} request failed: HTTP {exc.response.status_code}"
                ) from None
            except httpx.HTTPError as exc:
                raise LLMError(f"{label} request failed: {type(exc).__name__}") from None
            except ValueError as exc:
                raise LLMError(f"{label} returned invalid JSON: {exc}") from exc
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError(f"{label} response has no message content") from exc
    if not isinstance(content, str) or not content.strip():
        raise LLMError(f"{label} returned an empty reply")
    return content
