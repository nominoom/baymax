"""Playwright DOM-First Browser Automation Service with Persistent Dedicated Profile."""
import asyncio
import base64
from pathlib import Path
from typing import Any, Dict, Optional

from backend.core.config import DATA_DIR, logger

BROWSER_PROFILE_DIR = DATA_DIR / "playwright_profile"
BROWSER_DOWNLOAD_DIR = DATA_DIR / "downloads"
BROWSER_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
BROWSER_DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

_CAPTCHA_MARKERS = ("recaptcha", "hcaptcha", "turnstile", "verify you are human", "captcha")


class BrowserAutomationService:
    """Lazy persistent Chromium context managed asynchronously per active session."""

    def __init__(self):
        self._playwright = None
        self._context = None
        self._page = None
        self._lock: Optional[asyncio.Lock] = None

    def _get_lock(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    async def _ensure_page(self):
        from playwright.async_api import async_playwright

        if self._page and not self._page.is_closed():
            return self._page

        if self._playwright is None:
            self._playwright = await async_playwright().start()

        if self._context is None:
            self._context = await self._playwright.chromium.launch_persistent_context(
                user_data_dir=str(BROWSER_PROFILE_DIR),
                headless=False,
                accept_downloads=True,
                downloads_path=str(BROWSER_DOWNLOAD_DIR),
                viewport={"width": 1280, "height": 800},
            )
        pages = self._context.pages
        self._page = pages[0] if pages else await self._context.new_page()
        return self._page

    async def _check_captcha_guard(self, page) -> Optional[str]:
        try:
            body_text = (await page.inner_text("body"))[:4000].lower()
            for marker in _CAPTCHA_MARKERS:
                if marker in body_text:
                    return f"Blocked by anti-bot/CAPTCHA gate ('{marker}'). User intervention required in visible browser."
        except Exception:
            pass
        return None

    async def open_url(self, url: str) -> Dict[str, Any]:
        clean = (url or "").strip()
        if not clean.startswith(("http://", "https://")):
            clean = f"https://{clean}"
        async with self._get_lock():
            page = await self._ensure_page()
            await page.goto(clean, wait_until="domcontentloaded", timeout=25000)
            guard = await self._check_captcha_guard(page)
            if guard:
                return {"url": page.url, "title": await page.title(), "blocked": True, "reason": guard}
            text = (await page.inner_text("body"))[:4000]
            return {"url": page.url, "title": await page.title(), "text_excerpt": text}

    async def extract_dom_summary(self) -> Dict[str, Any]:
        async with self._get_lock():
            page = await self._ensure_page()
            guard = await self._check_captcha_guard(page)
            if guard:
                return {"url": page.url, "blocked": True, "reason": guard}

            data = await page.evaluate(
                """() => {
                    const links = Array.from(document.querySelectorAll('a[href]')).slice(0, 20).map(a => ({
                        text: (a.innerText || '').trim().slice(0, 60),
                        href: a.href
                    })).filter(x => x.text);
                    const buttons = Array.from(document.querySelectorAll('button, [role="button"], input[type="submit"]')).slice(0, 20).map(b => ({
                        text: (b.innerText || b.value || b.getAttribute('aria-label') || '').trim().slice(0, 60),
                        id: b.id || null
                    })).filter(x => x.text);
                    const inputs = Array.from(document.querySelectorAll('input, textarea, select')).slice(0, 15).map(i => ({
                        name: i.name || i.id || i.placeholder || i.type,
                        type: i.type || i.tagName.toLowerCase(),
                        placeholder: i.placeholder || ''
                    }));
                    return {
                        title: document.title,
                        url: location.href,
                        text: (document.body.innerText || '').slice(0, 4500),
                        links,
                        buttons,
                        inputs
                    };
                }"""
            )
            return data

    async def click_element(self, selector_or_text: str) -> Dict[str, Any]:
        async with self._get_lock():
            page = await self._ensure_page()
            try:
                await page.locator(selector_or_text).first.click(timeout=6000)
            except Exception:
                await page.get_by_text(selector_or_text, exact=False).first.click(timeout=6000)
            await page.wait_for_load_state("domcontentloaded", timeout=10000)
            return {"clicked": selector_or_text, "url": page.url, "title": await page.title()}

    async def fill_field(self, selector: str, value: str) -> Dict[str, Any]:
        async with self._get_lock():
            page = await self._ensure_page()
            try:
                await page.locator(selector).first.fill(value, timeout=6000)
            except Exception:
                await page.get_by_placeholder(selector, exact=False).first.fill(value, timeout=6000)
            return {"filled": selector, "length": len(value), "url": page.url}

    async def screenshot_page(self) -> Dict[str, Any]:
        async with self._get_lock():
            page = await self._ensure_page()
            raw = await page.screenshot(type="jpeg", quality=75)
            return {
                "url": page.url,
                "media_type": "image/jpeg",
                "base64": base64.b64encode(raw).decode("ascii"),
            }

    async def close(self) -> None:
        try:
            if self._context:
                await self._context.close()
            if self._playwright:
                await self._playwright.stop()
        except Exception as exc:
            logger.debug(f"Playwright close note: {exc}")
        finally:
            self._page = None
            self._context = None
            self._playwright = None


browser_service = BrowserAutomationService()
