"""Async scraper with robots.txt checks, per-domain rate limits and PDF parsing."""

from __future__ import annotations

import asyncio
import hashlib
import io
import time
import urllib.robotparser
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx
from bs4 import BeautifulSoup

from app.config import Settings, get_settings
from app.schemas import FetchedPage

MIN_USEFUL_TEXT_CHARS = 200
MAX_TEXT_CHARS = 300_000
TRACKING_PREFIXES = ("utm_", "gclid", "fbclid", "mc_cid", "mc_eid")


def canonicalize_url(url: str) -> str:
    """Normalize a URL so the same page maps to one program row."""
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower() or "https"
    netloc = parts.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    path = parts.path.rstrip("/") or "/"
    query_pairs = []
    for pair in parts.query.split("&"):
        if not pair:
            continue
        key = pair.split("=", 1)[0].lower()
        if key.startswith(TRACKING_PREFIXES) or key in {"gclid", "fbclid"}:
            continue
        query_pairs.append(pair)
    query = "&".join(sorted(query_pairs))
    return urlunsplit((scheme, netloc, path, query, ""))


def normalize_text(text: str) -> str:
    """Collapse whitespace so evidence matching ignores layout differences."""
    return " ".join(text.split())


def text_hash(text: str) -> str:
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()


class RobotsCache:
    """Caches robots.txt rules per origin with a polite user agent."""

    def __init__(self, client: httpx.AsyncClient, user_agent: str) -> None:
        self._client = client
        self._user_agent = user_agent
        self._parsers: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def _get_parser(self, origin: str) -> urllib.robotparser.RobotFileParser | None:
        if origin in self._parsers:
            return self._parsers[origin]
        lock = self._locks.setdefault(origin, asyncio.Lock())
        async with lock:
            if origin in self._parsers:
                return self._parsers[origin]
            parser: urllib.robotparser.RobotFileParser | None = None
            try:
                response = await self._client.get(
                    urljoin(origin, "/robots.txt"),
                    headers={"User-Agent": self._user_agent},
                )
                if response.status_code == 200 and response.text.strip():
                    parser = urllib.robotparser.RobotFileParser()
                    parser.parse(response.text.splitlines())
                elif response.status_code in (401, 403):
                    # Robots file exists but is forbidden: treat as disallow all.
                    parser = urllib.robotparser.RobotFileParser()
                    parser.parse(["User-agent: *", "Disallow: /"])
            except httpx.HTTPError:
                parser = None
            self._parsers[origin] = parser
            return parser

    async def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        parser = await self._get_parser(origin)
        if parser is None:
            return True
        return parser.can_fetch(self._user_agent, url)


class Scraper:
    """Fetch pages politely.

    - Checks robots.txt before every fetch.
    - Limits global concurrency with a semaphore.
    - Waits a minimum delay between requests to the same domain.
    - Extracts text from HTML (trafilatura, BS4 fallback) and PDF (pypdf).
    - Optional Playwright fallback when enabled and the page has little text.
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._semaphore = asyncio.Semaphore(self.settings.scraper_max_concurrency)
        self._domain_locks: dict[str, asyncio.Lock] = {}
        self._domain_last: dict[str, float] = {}
        self._client = httpx.AsyncClient(
            follow_redirects=True,
            timeout=self.settings.scraper_timeout_seconds,
            headers={
                "User-Agent": self.settings.scraper_user_agent,
                "Accept": "text/html,application/xhtml+xml,application/pdf,*/*;q=0.8",
            },
        )
        self._robots = RobotsCache(self._client, self.settings.scraper_user_agent)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> Scraper:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def _polite_get(self, url: str) -> httpx.Response:
        domain = urlsplit(url).netloc.lower()
        lock = self._domain_locks.setdefault(domain, asyncio.Lock())
        delay = self.settings.scraper_domain_delay_seconds
        async with lock:
            last = self._domain_last.get(domain)
            if last is not None and delay > 0:
                wait = delay - (time.monotonic() - last)
                if wait > 0:
                    await asyncio.sleep(wait)
            try:
                return await self._client.get(url)
            finally:
                self._domain_last[domain] = time.monotonic()

    async def fetch(self, url: str) -> FetchedPage:
        """Fetch one URL. Never raises: errors are returned in FetchedPage.error."""
        url = url.strip()
        if not url.lower().startswith(("http://", "https://")):
            return FetchedPage(url=url, error="URL must start with http:// or https://")

        try:
            robots_ok = await self._robots.allowed(url)
        except Exception as exc:  # safety net: robots parsing must not crash a job
            robots_ok = False
            return FetchedPage(url=url, robots_allowed=False, error=f"robots check failed: {exc}")
        if not robots_ok:
            return FetchedPage(
                url=url, robots_allowed=False, error="Blocked by robots.txt"
            )

        try:
            async with self._semaphore:
                response = await self._polite_get(url)
        except httpx.HTTPError as exc:
            return FetchedPage(url=url, error=f"HTTP error: {exc}")

        content_type = response.headers.get("content-type", "")
        final_url = str(response.url)
        path_lower = urlsplit(final_url).path.lower()
        is_pdf = "pdf" in content_type.lower() or path_lower.endswith(".pdf")
        base = FetchedPage(
            url=url,
            final_url=final_url,
            status_code=response.status_code,
            content_type=content_type,
            is_pdf=is_pdf,
        )
        if response.status_code >= 400:
            base.error = f"HTTP {response.status_code}"
            return base

        if base.is_pdf:
            text, error = self._extract_pdf_text(response.content)
            base.text = text[:MAX_TEXT_CHARS]
            base.title = urlsplit(final_url).path.rsplit("/", 1)[-1]
            base.error = error
            return base

        html = response.text
        title, site_name, text = self._extract_html_text(html)
        if len(text) < MIN_USEFUL_TEXT_CHARS and self.settings.scraper_allow_playwright:
            rendered = await self._playwright_text(url)
            if rendered:
                text = rendered
        base.title = title
        base.site_name = site_name
        base.text = text[:MAX_TEXT_CHARS]
        if not base.text.strip():
            base.error = "No extractable text"
        return base

    async def fetch_many(self, urls: list[str]) -> list[FetchedPage]:
        """Fetch URLs concurrently; one failure never cancels the others."""
        async def _safe(u: str) -> FetchedPage:
            try:
                return await self.fetch(u)
            except Exception as exc:  # last-resort guard
                return FetchedPage(url=u, error=f"Unexpected error: {exc}")

        return await asyncio.gather(*(_safe(u) for u in urls))

    @staticmethod
    def _extract_html_text(html: str) -> tuple[str, str, str]:
        soup = BeautifulSoup(html, "lxml")
        title = ""
        site_name = ""
        og_site = soup.find("meta", attrs={"property": "og:site_name"})
        if og_site and og_site.get("content"):
            site_name = str(og_site["content"]).strip()
        if soup.title and soup.title.string:
            title = soup.title.string.strip()
        elif site_name:
            title = site_name

        text = ""
        try:
            import trafilatura

            extracted = trafilatura.extract(
                html, include_comments=False, include_tables=True, favor_recall=True
            )
            if extracted:
                text = extracted
        except Exception:
            text = ""
        if len(text.strip()) < MIN_USEFUL_TEXT_CHARS:
            for tag in soup(["script", "style", "noscript"]):
                tag.decompose()
            fallback = soup.get_text("\n")
            if len(fallback.strip()) > len(text.strip()):
                text = fallback
        return title, site_name, text

    @staticmethod
    def _extract_pdf_text(content: bytes) -> tuple[str, str | None]:
        try:
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(content))
            pages = [page.extract_text() or "" for page in reader.pages]
            text = "\n".join(pages).strip()
            if not text:
                return "", "PDF has no extractable text"
            return text, None
        except Exception as exc:
            return "", f"PDF parse error: {exc}"

    async def _playwright_text(self, url: str) -> str:
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            return ""
        try:
            async with async_playwright() as pw:
                browser = await pw.chromium.launch()
                page = await browser.new_page(user_agent=self.settings.scraper_user_agent)
                await page.goto(url, timeout=self.settings.scraper_timeout_seconds * 1000)
                await page.wait_for_load_state("networkidle")
                text = await page.inner_text("body")
                await browser.close()
                return text
        except Exception:
            return ""
