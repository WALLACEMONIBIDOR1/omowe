"""Pluggable web search wrapper.

Supported providers (all from app/config.py): tinyfish, exa, ddgs.
Tavily and Brave are intentionally not supported.
"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from typing import Any

import httpx

from app.config import Settings, get_settings
from app.schemas import SearchResult


class SearchError(RuntimeError):
    """Raised when a search provider is misconfigured or returns an error."""


class SearchProvider(ABC):
    name: str

    @abstractmethod
    async def search(self, query: str, max_results: int = 10) -> list[SearchResult]:
        """Run one query and return normalized results."""


class TinyfishSearch(SearchProvider):
    name = "tinyfish"

    def __init__(self, api_key: str, search_url: str, timeout: float = 20.0) -> None:
        if not api_key.strip():
            raise SearchError("TINYFISH_API_KEY is not set")
        self.api_key = api_key.strip()
        self.search_url = search_url
        self.timeout = timeout

    async def search(self, query: str, max_results: int = 10) -> list[SearchResult]:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {"query": query, "max_results": max_results}
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(self.search_url, json=payload, headers=headers)
                response.raise_for_status()
                data: Any = response.json()
        except httpx.HTTPError as exc:
            raise SearchError(f"Tinyfish search failed: {exc}") from exc

        items = _first_list(data, ("results", "data", "web"))
        return _normalize(items, self.name)[:max_results]


class ExaSearch(SearchProvider):
    name = "exa"

    def __init__(self, api_key: str, search_url: str, timeout: float = 20.0) -> None:
        if not api_key.strip():
            raise SearchError("EXA_API_KEY is not set")
        self.api_key = api_key.strip()
        self.search_url = search_url
        self.timeout = timeout

    async def search(self, query: str, max_results: int = 10) -> list[SearchResult]:
        headers = {"x-api-key": self.api_key, "Content-Type": "application/json"}
        payload = {"query": query, "numResults": max_results, "type": "auto"}
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(self.search_url, json=payload, headers=headers)
                response.raise_for_status()
                data: Any = response.json()
        except httpx.HTTPError as exc:
            raise SearchError(f"Exa search failed: {exc}") from exc

        items = data.get("results", []) if isinstance(data, dict) else []
        normalized: list[SearchResult] = []
        for item in items:
            if not isinstance(item, dict) or not item.get("url"):
                continue
            normalized.append(
                SearchResult(
                    title=str(item.get("title") or ""),
                    url=str(item["url"]),
                    snippet=str(item.get("text") or item.get("snippet") or ""),
                    provider=self.name,
                )
            )
        return normalized[:max_results]


class DdgsSearch(SearchProvider):
    name = "ddgs"

    def __init__(self, timeout: float = 20.0) -> None:
        self.timeout = timeout

    async def search(self, query: str, max_results: int = 10) -> list[SearchResult]:
        def _run() -> list[dict[str, Any]]:
            from ddgs import DDGS

            return list(DDGS().text(query, max_results=max_results))

        try:
            items = await asyncio.to_thread(_run)
        except Exception as exc:  # ddgs raises various exception types
            raise SearchError(f"DuckDuckGo search failed: {exc}") from exc

        normalized: list[SearchResult] = []
        for item in items:
            url = item.get("href") or item.get("url")
            if not url:
                continue
            normalized.append(
                SearchResult(
                    title=str(item.get("title") or ""),
                    url=str(url),
                    snippet=str(item.get("body") or item.get("snippet") or ""),
                    provider=self.name,
                )
            )
        return normalized[:max_results]


def _first_list(data: Any, keys: tuple[str, ...]) -> list[Any]:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in keys:
            value = data.get(key)
            if isinstance(value, list):
                return value
    return []


def _normalize(items: list[Any], provider: str) -> list[SearchResult]:
    results: list[SearchResult] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        url = item.get("url") or item.get("link") or item.get("href")
        if not url:
            continue
        title = item.get("title") or item.get("name") or ""
        snippet = item.get("snippet") or item.get("description") or item.get("text") or ""
        results.append(
            SearchResult(title=str(title), url=str(url), snippet=str(snippet), provider=provider)
        )
    return results


def get_search_provider(settings: Settings | None = None) -> SearchProvider:
    """Build the search provider selected in settings."""
    settings = settings or get_settings()
    provider = settings.search_provider
    if provider == "tinyfish":
        return TinyfishSearch(
            settings.tinyfish_api_key,
            settings.tinyfish_search_url,
            timeout=settings.scraper_timeout_seconds,
        )
    if provider == "exa":
        return ExaSearch(
            settings.exa_api_key, settings.exa_search_url, timeout=settings.scraper_timeout_seconds
        )
    if provider == "ddgs":
        return DdgsSearch(timeout=settings.scraper_timeout_seconds)
    raise SearchError(f"Unsupported search provider: {provider}")
