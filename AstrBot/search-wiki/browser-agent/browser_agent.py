"""
浏览器代理技能 — Browser Agent
===============================
基于 Playwright 的实时浏览器爬虫 (可选后备路线)。
当 httpx 无法解决时 (JS 渲染页面、复杂反爬等) 降级使用。

依赖: playwright (可选，未安装时 is_available() 返回 False)
"""

from __future__ import annotations

import re
import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin

from loguru import logger

# 延迟导入 markdownify/bs4 (wiki_crawler 可能已经导入)
try:
    from markdownify import markdownify as md
    from bs4 import BeautifulSoup
except ImportError:
    md = None
    BeautifulSoup = None


@dataclass
class BrowseResult:
    """浏览器操作结果"""
    url: str = ""
    title: str = ""
    markdown: str = ""
    html: str = ""
    links: list[dict] = field(default_factory=list)  # [{text, href}]
    screenshot_path: str = ""
    success: bool = True
    error: str = ""


def _html_to_md(html: str, base_url: str = "") -> str:
    """HTML → Markdown (简化版)"""
    if not md or not BeautifulSoup:
        # 无依赖时用正则简单清理
        text = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", html, flags=re.S | re.I)
        text = re.sub(r"<[^>]+>", "", text)
        return re.sub(r"\n{3,}", "\n\n", text).strip()

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(["script", "style"]):
        tag.decompose()
    if base_url:
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if href.startswith("/"):
                a["href"] = urljoin(base_url, href)
        for img in soup.find_all("img", src=True):
            src = img["src"]
            if src.startswith("//"):
                img["src"] = "https:" + src
            elif src.startswith("/"):
                img["src"] = urljoin(base_url, src)
    result = md(str(soup), heading_style="ATX", strip=["button", "input", "form"])
    return re.sub(r"\n{3,}", "\n\n", result).strip()


def _extract_links(html: str, base_url: str = "", scope: str = "body") -> list[dict]:
    """从 HTML 提取链接列表"""
    if not BeautifulSoup:
        links = []
        for m in re.finditer(r'<a[^>]*href="([^"]*)"[^>]*>(.*?)</a>', html, re.S | re.I):
            href, text = m.group(1), re.sub(r"<[^>]+>", "", m.group(2)).strip()
            if text and href:
                if href.startswith("/") and base_url:
                    href = urljoin(base_url, href)
                links.append({"text": text, "href": href})
        return links

    soup = BeautifulSoup(html, "html.parser")
    container = soup.find(scope) if scope != "body" else soup
    if not container:
        container = soup
    links = []
    for a in container.find_all("a", href=True):
        text = a.get_text(strip=True)
        href = a["href"]
        if not text or not href or href.startswith("#") or href.startswith("javascript"):
            continue
        if href.startswith("/") and base_url:
            href = urljoin(base_url, href)
        links.append({"text": text, "href": href})
    return links


class BrowserAgent:
    """
    Playwright 浏览器代理 — 可选后备路线。
    
    用法:
        if BrowserAgent.is_available():
            async with BrowserAgent() as agent:
                result = await agent.open_url("https://example.com")
    """

    _playwright = None
    _browser = None

    @classmethod
    def is_available(cls) -> bool:
        """检测 Playwright 是否可用"""
        try:
            import playwright  # noqa: F401
            return True
        except ImportError:
            return False

    def __init__(self, headless: bool = True, screenshot_dir: Optional[Path] = None):
        self._headless = headless
        self._screenshot_dir = screenshot_dir or Path(__file__).parent / "screenshots"
        self._page = None
        self._context = None

    async def __aenter__(self):
        if not self.is_available():
            raise RuntimeError("Playwright 未安装。请执行: pip install playwright && playwright install chromium")
        from playwright.async_api import async_playwright
        self._playwright = await async_playwright().start()
        self._browser = await self._playwright.chromium.launch(headless=self._headless)
        self._context = await self._browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/126.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1280, "height": 900},
        )
        self._page = await self._context.new_page()
        return self

    async def __aexit__(self, *args):
        if self._browser:
            await self._browser.close()
        if self._playwright:
            await self._playwright.stop()
        self._page = None

    async def open_url(self, url: str, wait: str = "domcontentloaded") -> BrowseResult:
        """导航到 URL，返回页面内容"""
        try:
            resp = await self._page.goto(url, wait_until=wait, timeout=20000)
            await self._page.wait_for_timeout(1000)  # JS 渲染
            html = await self._page.content()
            title = await self._page.title()
            final_url = self._page.url
            base = f"{self._page.url.split('/')[0]}//{self._page.url.split('/')[2]}"
            return BrowseResult(
                url=final_url, title=title,
                markdown=_html_to_md(html, base), html=html,
                links=_extract_links(html, base), success=True,
            )
        except Exception as e:
            logger.warning(f"[BrowserAgent] open_url 失败: {e}")
            return BrowseResult(success=False, error=str(e), url=url)

    async def click_link(self, text_or_selector: str) -> BrowseResult:
        """在当前页面点击链接"""
        try:
            # 先试文本匹配
            link = self._page.get_by_text(text_or_selector, exact=False).first
            if await link.count() == 0:
                # 退而用 CSS selector
                link = self._page.locator(text_or_selector).first
            await link.click()
            await self._page.wait_for_load_state("domcontentloaded")
            await self._page.wait_for_timeout(1000)
            html = await self._page.content()
            title = await self._page.title()
            final_url = self._page.url
            base = f"{final_url.split('/')[0]}//{final_url.split('/')[2]}"
            return BrowseResult(
                url=final_url, title=title,
                markdown=_html_to_md(html, base), html=html,
                links=_extract_links(html, base), success=True,
            )
        except Exception as e:
            logger.warning(f"[BrowserAgent] click_link 失败: {e}")
            return BrowseResult(success=False, error=str(e), url=self._page.url if self._page else "")

    async def screenshot(self, name: str = "page") -> str:
        """截取当前页面截图，返回路径"""
        try:
            self._screenshot_dir.mkdir(parents=True, exist_ok=True)
            url_hash = hashlib.md5(self._page.url.encode()).hexdigest()[:8]
            path = self._screenshot_dir / f"{name}_{url_hash}.png"
            await self._page.screenshot(path=str(path), full_page=False)
            return str(path)
        except Exception as e:
            logger.warning(f"[BrowserAgent] 截图失败: {e}")
            return ""

    async def get_current_page(self) -> BrowseResult:
        """获取当前页面内容"""
        try:
            html = await self._page.content()
            title = await self._page.title()
            final_url = self._page.url
            base = f"{final_url.split('/')[0]}//{final_url.split('/')[2]}"
            return BrowseResult(
                url=final_url, title=title,
                markdown=_html_to_md(html, base), html=html,
                links=_extract_links(html, base), success=True,
            )
        except Exception as e:
            return BrowseResult(success=False, error=str(e))
