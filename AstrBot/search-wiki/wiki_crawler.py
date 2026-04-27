"""
百科爬虫技能模块 — Wiki Crawler Skill
=====================================
基于三大百科平台的搜索与内容抓取:
  1. 萌娘百科 (Moegirl Wiki)  — MediaWiki API
  2. 百度百科 (Baidu Baike)    — HTML 爬虫
  3. 维基百科 (Wikipedia)       — MediaWiki API

功能:
  - 多平台并发搜索
  - 获取页面内容并转换为 Markdown 格式
  - 自动下载页面中的图片到本地

所有网络请求均使用 httpx (async)。
"""

from __future__ import annotations

import asyncio
import os
import re
import hashlib
import html as html_module
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Optional
from urllib.parse import quote, urljoin, urlparse, unquote

import httpx
from loguru import logger
from markdownify import markdownify as md
from bs4 import BeautifulSoup

# ---------------------------------------------------------------------------
# 常量 & 配置
# ---------------------------------------------------------------------------

# 浏览器 UA — 用于百度百科等需要伪装浏览器的站点
_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/125.0.0.0 Safari/537.36"
)

# MediaWiki API 专用 UA — 维基百科/萌娘百科要求包含联系方式
_API_UA = "WikiCrawlerSkill/1.0 (https://github.com/wiki-crawler-skill; wiki-crawler@example.com)"

_TIMEOUT = httpx.Timeout(15.0, connect=10.0)

# 默认图片保存目录
_DEFAULT_IMG_DIR = Path(__file__).parent / "downloaded_images"

# MediaWiki API 端点
_MOEGIRL_API = "https://zh.moegirl.org.cn/api.php"
_WIKIPEDIA_ZH_API = "https://zh.wikipedia.org/w/api.php"
_WIKIPEDIA_EN_API = "https://en.wikipedia.org/w/api.php"


class WikiSource(str, Enum):
    """百科来源枚举"""
    MOEGIRL = "moegirl"
    BAIDU = "baidu"
    WIKIPEDIA_ZH = "wikipedia_zh"
    WIKIPEDIA_EN = "wikipedia_en"


class CrawlStatus(str, Enum):
    """爬取结果状态"""
    OK = "ok"                           # 成功
    DISAMBIGUATION = "disambiguation"   # 消歧义/多义词
    BLOCKED = "blocked"                 # 403 反爬拦截
    NOT_FOUND = "not_found"             # 404 页面不存在
    EMPTY = "empty"                     # 页面为空
    NETWORK_ERROR = "network_error"     # 网络错误
    ERROR = "error"                     # 其他错误


# ---------------------------------------------------------------------------
# 数据模型
# ---------------------------------------------------------------------------

@dataclass
class SearchResult:
    """单条搜索结果"""
    title: str
    snippet: str = ""
    url: str = ""
    source: WikiSource = WikiSource.MOEGIRL
    page_id: Optional[int] = None

    @property
    def clean_snippet(self) -> str:
        text = re.sub(r"<[^>]+>", "", self.snippet)
        return html_module.unescape(text).strip()


@dataclass
class PageContent:
    """页面内容"""
    title: str
    summary: str = ""          # 纯文本摘要
    markdown: str = ""         # Markdown 格式正文
    html: str = ""             # 原始 HTML
    url: str = ""
    source: WikiSource = WikiSource.MOEGIRL
    categories: list[str] = field(default_factory=list)
    images: list[str] = field(default_factory=list)  # 本地图片路径
    page_id: Optional[int] = None

    # 向后兼容
    @property
    def content(self) -> str:
        return self.markdown or self.summary


@dataclass
class MultiSearchResult:
    """多平台聚合搜索结果"""
    keyword: str
    results: dict[WikiSource, list[SearchResult]] = field(default_factory=dict)

    @property
    def total_count(self) -> int:
        return sum(len(v) for v in self.results.values())


@dataclass
class CrawlResult:
    """统一爬取结果 — 包含成功数据或失败原因"""
    success: bool
    page: Optional[PageContent] = None
    status: CrawlStatus = CrawlStatus.OK
    status_detail: str = ""             # 人类可读描述
    candidate_links: list[dict] = field(default_factory=list)  # [{title,url,desc,category}]
    http_code: int = 200
    source_url: str = ""

    def summary_for_ai(self) -> str:
        """生成供 AI 判断的摘要文本"""
        lines = [f"状态: {self.status.value}"]
        if self.status_detail:
            lines.append(f"详情: {self.status_detail}")
        if self.page:
            lines.append(f"标题: {self.page.title}")
            lines.append(f"摘要: {self.page.summary[:300]}")
        if self.candidate_links:
            lines.append(f"候选链接 ({len(self.candidate_links)} 个):")
            for i, link in enumerate(self.candidate_links[:20], 1):
                desc = link.get('desc', '')
                cat = link.get('category', '')
                prefix = f"[{cat}] " if cat else ""
                lines.append(f"  {i}. {prefix}{link['title']}: {desc}")
                lines.append(f"     URL: {link['url']}")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# 消歧义检测
# ---------------------------------------------------------------------------

def _detect_baidu_disambiguation(html_text: str) -> tuple[bool, list[dict]]:
    """检测百度百科多义词页面，返回 (is_disambig, options)"""
    # 检测多义词标志
    disambig_markers = ["polysemant", "多义词", "多个含义", "义项中选择"]
    is_disambig = any(m in html_text for m in disambig_markers)
    if not is_disambig:
        return False, []

    soup = BeautifulSoup(html_text, "html.parser")
    options = []
    # 查找义项列表中的链接
    for a in soup.find_all("a", href=True):
        href = a.get("href", "")
        if "/item/" not in href:
            continue
        title = a.get_text(strip=True)
        if not title or len(title) > 100:
            continue
        url = href if href.startswith("http") else f"https://baike.baidu.com{href}"
        # 尝试获取父元素的分类/描述文本
        parent = a.find_parent("li") or a.find_parent("div")
        desc = parent.get_text(strip=True) if parent else ""
        if desc == title:
            desc = ""
        # 提取分类 (如果有)
        category = ""
        prev_header = a.find_previous(["h2", "h3", "h4", "dt"])
        if prev_header:
            category = prev_header.get_text(strip=True)
        options.append({
            "title": title, "url": url,
            "desc": desc[:200], "category": category
        })

    # 去重
    seen = set()
    unique = []
    for opt in options:
        if opt["url"] not in seen:
            seen.add(opt["url"])
            unique.append(opt)
    return True, unique


def _detect_mediawiki_disambiguation(html_content: str, base_url: str) -> tuple[bool, list[dict]]:
    """检测 MediaWiki 消歧义页面"""
    soup = BeautifulSoup(html_content, "html.parser")
    # 常见消歧义标识
    disambig = soup.find("div", class_=re.compile(r"disambig|dmbox", re.I))
    has_disambig_cat = bool(re.search(
        r"(消歧义|消除歧[义歧]|disambig)", html_content, re.I
    ))
    if not disambig and not has_disambig_cat:
        return False, []

    options = []
    for li in soup.find_all("li"):
        a = li.find("a", href=True)
        if not a:
            continue
        href = a["href"]
        if not href.startswith("/wiki/") and not href.startswith("/"):
            continue
        title = a.get_text(strip=True)
        if not title or title.startswith("Category:"):
            continue
        url = urljoin(base_url, href)
        desc = li.get_text(strip=True)
        options.append({
            "title": title, "url": url,
            "desc": desc[:200], "category": ""
        })
    return True, options


_ALT_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)

# ---------------------------------------------------------------------------
# 内部工具函数
# ---------------------------------------------------------------------------

def _strip_html(text: str) -> str:
    """移除 HTML 标签并反转义"""
    text = re.sub(r"<[^>]+>", "", text)
    return html_module.unescape(text).strip()


def _html_to_markdown(html_content: str, base_url: str = "") -> str:
    """将 HTML 转换为 Markdown，清理 MediaWiki 特有标记"""
    if not html_content:
        return ""
    # 预处理: 移除编辑链接、引用标记等
    soup = BeautifulSoup(html_content, "html.parser")
    for tag in soup.find_all(["script", "style"]):
        tag.decompose()
    for tag in soup.find_all("span", class_="mw-editsection"):
        tag.decompose()
    for tag in soup.find_all("sup", class_="reference"):
        tag.decompose()
    # 修复相对链接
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
    # 清理多余空行
    result = re.sub(r"\n{3,}", "\n\n", result)
    return result.strip()


async def _download_image(
    client: httpx.AsyncClient, url: str, save_dir: Path
) -> Optional[str]:
    """下载单张图片，返回本地路径"""
    try:
        # 生成文件名
        url_hash = hashlib.md5(url.encode()).hexdigest()[:10]
        parsed = urlparse(url)
        ext = Path(parsed.path).suffix or ".jpg"
        if ext not in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg"):
            ext = ".jpg"
        filename = f"{url_hash}{ext}"
        filepath = save_dir / filename

        if filepath.exists():
            return str(filepath)

        resp = await client.get(url, follow_redirects=True)
        if resp.status_code == 200 and len(resp.content) > 100:
            save_dir.mkdir(parents=True, exist_ok=True)
            filepath.write_bytes(resp.content)
            return str(filepath)
    except Exception as e:
        logger.debug(f"图片下载失败 {url}: {e}")
    return None


def _extract_image_urls(html_content: str, base_url: str = "") -> list[str]:
    """从 HTML 中提取图片 URL 列表"""
    soup = BeautifulSoup(html_content, "html.parser")
    urls = []
    for img in soup.find_all("img", src=True):
        src = img["src"]
        if src.startswith("//"):
            src = "https:" + src
        elif src.startswith("/") and base_url:
            src = urljoin(base_url, src)
        # 过滤小图标
        width = img.get("width", "999")
        try:
            if int(width) < 30:
                continue
        except (ValueError, TypeError):
            pass
        if src.startswith("http") and not any(skip in src for skip in [
            "icon", "logo", "button", "badge", "1x1", "spacer"
        ]):
            urls.append(src)
    return urls


# ---------------------------------------------------------------------------
# 萌娘百科 (Moegirl Wiki)
# ---------------------------------------------------------------------------

class MoegirlCrawler:
    """萌娘百科搜索与内容获取"""

    def __init__(self, client: httpx.AsyncClient):
        self._client = client
        self._api = _MOEGIRL_API
        self._base_url = "https://zh.moegirl.org.cn"

    async def search(self, keyword: str, limit: int = 10) -> list[SearchResult]:
        params = {
            "action": "query", "format": "json", "list": "search",
            "srsearch": keyword, "srlimit": min(limit, 50), "utf8": 1,
        }
        try:
            resp = await self._client.get(self._api, params=params)
            resp.raise_for_status()
            data = resp.json()
        except Exception as e:
            logger.warning(f"[萌娘百科] 搜索失败: {e}")
            return []
        results = []
        for item in data.get("query", {}).get("search", []):
            title = item.get("title", "")
            results.append(SearchResult(
                title=title, snippet=item.get("snippet", ""),
                url=f"{self._base_url}/{quote(title)}",
                source=WikiSource.MOEGIRL, page_id=item.get("pageid"),
            ))
        return results

    async def get_page(self, title: str, download_images: bool = False,
                       img_dir: Optional[Path] = None) -> Optional[PageContent]:
        """使用 action=parse 获取 HTML 并转换为 Markdown"""
        params = {
            "action": "parse", "format": "json", "page": title,
            "prop": "text|categories|displaytitle", "utf8": 1,
        }
        try:
            resp = await self._client.get(self._api, params=params)
            resp.raise_for_status()
            data = resp.json()
        except Exception as e:
            logger.warning(f"[萌娘百科] 获取页面失败: {e}")
            return None
        parse = data.get("parse")
        if not parse:
            return None
        html_content = parse.get("text", {}).get("*", "")
        cats = [c.get("*", "") for c in parse.get("categories", [])]
        markdown_content = _html_to_markdown(html_content, self._base_url)
        # 摘要: 取 Markdown 前 500 字符
        summary = markdown_content[:500].rsplit("\n", 1)[0] + "..." if len(markdown_content) > 500 else markdown_content
        # 图片下载
        images = []
        if download_images:
            img_urls = _extract_image_urls(html_content, self._base_url)
            save = img_dir or _DEFAULT_IMG_DIR
            tasks = [_download_image(self._client, u, save) for u in img_urls[:10]]
            results = await asyncio.gather(*tasks)
            images = [r for r in results if r]
            # 替换 Markdown 中的图片链接
            for url, local in zip(img_urls[:10], results):
                if local:
                    markdown_content = markdown_content.replace(url, local)

        return PageContent(
            title=parse.get("displaytitle", title), summary=summary,
            markdown=markdown_content, html=html_content,
            url=f"{self._base_url}/{quote(title)}",
            source=WikiSource.MOEGIRL, categories=cats, images=images,
        )


# ---------------------------------------------------------------------------
# 百度百科 (Baidu Baike) — HTML 爬虫
# ---------------------------------------------------------------------------

class BaiduBaikeCrawler:
    """百度百科搜索与内容获取 (HTML 爬虫)"""

    _SEARCH_URL = "https://baike.baidu.com/search/word"
    _ITEM_URL = "https://baike.baidu.com/item"
    _BASE = "https://baike.baidu.com"

    def __init__(self, client: httpx.AsyncClient):
        self._client = client

    async def search(self, keyword: str, limit: int = 10) -> list[SearchResult]:
        results = []
        direct_url = f"{self._ITEM_URL}/{quote(keyword)}"
        try:
            resp = await self._client.get(direct_url, follow_redirects=True)
            if resp.status_code == 200 and len(resp.text) > 500:
                title_match = re.search(
                    r"<title[^>]*>(.*?)(?:[_\-|—]百度百科)?</title>", resp.text, re.I)
                title = _strip_html(title_match.group(1)) if title_match else keyword
                summary = self._extract_summary(resp.text)
                results.append(SearchResult(
                    title=title, snippet=summary[:200] if summary else "",
                    url=str(resp.url), source=WikiSource.BAIDU,
                ))
        except Exception as e:
            logger.debug(f"[百度百科] 直接访问词条失败: {e}")
        try:
            search_resp = await self._client.get(
                self._SEARCH_URL, params={"word": keyword}, follow_redirects=True)
            if search_resp.status_code == 200:
                final_url = str(search_resp.url)
                if "/item/" in final_url and not results:
                    title_match = re.search(
                        r"<title[^>]*>(.*?)(?:[_\-]百度百科)?</title>", search_resp.text, re.I)
                    title = _strip_html(title_match.group(1)) if title_match else keyword
                    summary = self._extract_summary(search_resp.text)
                    results.append(SearchResult(
                        title=title, snippet=summary[:200] if summary else "",
                        url=final_url, source=WikiSource.BAIDU,
                    ))
                elif "/search" in final_url:
                    results.extend(self._parse_search_results(search_resp.text, limit))
        except Exception as e:
            logger.debug(f"[百度百科] 搜索页面访问失败: {e}")
        return results[:limit]

    async def get_page(self, title_or_url: str, download_images: bool = False,
                       img_dir: Optional[Path] = None) -> Optional[PageContent]:
        if title_or_url.startswith("http"):
            url = title_or_url
        else:
            url = f"{self._ITEM_URL}/{quote(title_or_url)}"
        try:
            resp = await self._client.get(url, follow_redirects=True)
            resp.raise_for_status()
        except Exception as e:
            logger.warning(f"[百度百科] 获取页面失败: {e}")
            return None
        text = resp.text
        title_match = re.search(r"<title[^>]*>(.*?)(?:[_\-]百度百科)?</title>", text, re.I)
        title = _strip_html(title_match.group(1)) if title_match else title_or_url
        summary = self._extract_summary(text)
        markdown_content = _html_to_markdown(text, self._BASE)
        images = []
        if download_images:
            img_urls = _extract_image_urls(text, self._BASE)
            save = img_dir or _DEFAULT_IMG_DIR
            tasks = [_download_image(self._client, u, save) for u in img_urls[:10]]
            results = await asyncio.gather(*tasks)
            images = [r for r in results if r]
        return PageContent(
            title=title, summary=summary, markdown=markdown_content, html=text,
            url=str(resp.url), source=WikiSource.BAIDU, images=images,
        )

    @staticmethod
    def _extract_summary(html_text: str) -> str:
        patterns = [
            r'<div[^>]*class="[^"]*lemma-summary[^"]*"[^>]*>(.*?)</div>',
            r'<div[^>]*class="[^"]*lemmaWgt-lemmaSummary[^"]*"[^>]*>(.*?)</div>',
            r'<div[^>]*class="[^"]*J-summary[^"]*"[^>]*>(.*?)</div>',
            r'<meta\s+name="description"\s+content="([^"]*)"',
        ]
        for pattern in patterns:
            m = re.search(pattern, html_text, re.S | re.I)
            if m:
                return _strip_html(m.group(1))
        return ""

    @staticmethod
    def _extract_content(html_text: str) -> str:
        patterns = [
            r'<div[^>]*class="[^"]*main-content[^"]*"[^>]*>(.*?)</div>\s*<div[^>]*class="[^"]*side',
            r'<div[^>]*class="[^"]*lemma-main-content[^"]*"[^>]*>(.*?)</div>\s*</div>',
        ]
        for pattern in patterns:
            m = re.search(pattern, html_text, re.S | re.I)
            if m:
                return _strip_html(m.group(1))[:5000]
        meta_match = re.search(r'<meta\s+name="description"\s+content="([^"]*)"', html_text, re.I)
        if meta_match:
            return html_module.unescape(meta_match.group(1))
        return ""

    @staticmethod
    def _parse_search_results(html_text: str, limit: int) -> list[SearchResult]:
        results = []
        pattern = r'<a[^>]*href="(/item/[^"]*)"[^>]*>(.*?)</a>'
        matches = re.findall(pattern, html_text, re.S | re.I)
        seen_urls = set()
        for href, title_html in matches:
            url = f"https://baike.baidu.com{href}"
            if url in seen_urls:
                continue
            seen_urls.add(url)
            title = _strip_html(title_html)
            if not title or len(title) > 100:
                continue
            results.append(SearchResult(title=title, snippet="", url=url, source=WikiSource.BAIDU))
            if len(results) >= limit:
                break
        return results


# ---------------------------------------------------------------------------
# 维基百科 (Wikipedia)
# ---------------------------------------------------------------------------

class WikipediaCrawler:
    """维基百科搜索与内容获取 (MediaWiki API)"""

    def __init__(self, client: httpx.AsyncClient, lang: str = "zh"):
        self._client = client
        if lang == "zh":
            self._api = _WIKIPEDIA_ZH_API
            self._source = WikiSource.WIKIPEDIA_ZH
            self._base_url = "https://zh.wikipedia.org"
        else:
            self._api = _WIKIPEDIA_EN_API
            self._source = WikiSource.WIKIPEDIA_EN
            self._base_url = "https://en.wikipedia.org"

    async def search(self, keyword: str, limit: int = 10) -> list[SearchResult]:
        params = {
            "action": "query", "format": "json", "list": "search",
            "srsearch": keyword, "srlimit": min(limit, 50), "utf8": 1,
        }
        try:
            resp = await self._client.get(self._api, params=params)
            resp.raise_for_status()
            data = resp.json()
        except Exception as e:
            logger.warning(f"[维基百科] 搜索失败: {e}")
            return []
        results = []
        for item in data.get("query", {}).get("search", []):
            title = item.get("title", "")
            results.append(SearchResult(
                title=title, snippet=item.get("snippet", ""),
                url=f"{self._base_url}/wiki/{quote(title)}",
                source=self._source, page_id=item.get("pageid"),
            ))
        return results

    async def get_page(self, title: str, download_images: bool = False,
                       img_dir: Optional[Path] = None) -> Optional[PageContent]:
        """使用 action=parse 获取 HTML 并转 Markdown"""
        params = {
            "action": "parse", "format": "json", "page": title,
            "prop": "text|categories|displaytitle", "utf8": 1,
        }
        try:
            resp = await self._client.get(self._api, params=params)
            resp.raise_for_status()
            data = resp.json()
        except Exception as e:
            logger.warning(f"[维基百科] 获取页面失败: {e}")
            return None
        parse = data.get("parse")
        if not parse:
            return None
        html_content = parse.get("text", {}).get("*", "")
        cats = [c.get("*", "") for c in parse.get("categories", [])]
        markdown_content = _html_to_markdown(html_content, self._base_url)
        summary = markdown_content[:500].rsplit("\n", 1)[0] + "..." if len(markdown_content) > 500 else markdown_content
        images = []
        if download_images:
            img_urls = _extract_image_urls(html_content, self._base_url)
            save = img_dir or _DEFAULT_IMG_DIR
            tasks = [_download_image(self._client, u, save) for u in img_urls[:10]]
            results = await asyncio.gather(*tasks)
            images = [r for r in results if r]
            for u, local in zip(img_urls[:10], results):
                if local:
                    markdown_content = markdown_content.replace(u, local)
        return PageContent(
            title=parse.get("displaytitle", title), summary=summary,
            markdown=markdown_content, html=html_content,
            url=f"{self._base_url}/wiki/{quote(title)}",
            source=self._source, categories=cats, images=images,
        )

    async def get_full_page(self, title: str, download_images: bool = False,
                            img_dir: Optional[Path] = None) -> Optional[PageContent]:
        """get_page 已使用 action=parse 获取完整页面，此方法为兼容别名"""
        return await self.get_page(title, download_images, img_dir)


# ---------------------------------------------------------------------------
# 聚合搜索器 — 对外主接口
# ---------------------------------------------------------------------------

class WikiSearcher:
    """
    多百科聚合搜索器 — 统一入口

    用法示例:
        async with WikiSearcher() as searcher:
            results = await searcher.search_all("初音未来", limit=5)
            page = await searcher.get_page(WikiSource.WIKIPEDIA_ZH, "初音未来")
    """

    def __init__(self):
        self._client_browser: Optional[httpx.AsyncClient] = None
        self._client_api: Optional[httpx.AsyncClient] = None
        self._client: Optional[httpx.AsyncClient] = None
        self._moegirl: Optional[MoegirlCrawler] = None
        self._baidu: Optional[BaiduBaikeCrawler] = None
        self._wikipedia_zh: Optional[WikipediaCrawler] = None
        self._wikipedia_en: Optional[WikipediaCrawler] = None

    async def __aenter__(self):
        self._client_browser = httpx.AsyncClient(
            headers={"User-Agent": _BROWSER_UA}, timeout=_TIMEOUT, follow_redirects=True)
        self._client_api = httpx.AsyncClient(
            headers={"User-Agent": _API_UA}, timeout=_TIMEOUT, follow_redirects=True)
        self._client = self._client_api
        self._moegirl = MoegirlCrawler(self._client_api)
        self._baidu = BaiduBaikeCrawler(self._client_browser)
        self._wikipedia_zh = WikipediaCrawler(self._client_api, lang="zh")
        self._wikipedia_en = WikipediaCrawler(self._client_api, lang="en")
        return self

    async def __aexit__(self, *args):
        if self._client_browser:
            await self._client_browser.aclose()
        if self._client_api:
            await self._client_api.aclose()

    def _ensure_init(self):
        if self._client_api is None:
            raise RuntimeError("WikiSearcher 未初始化，请使用 async with WikiSearcher() as s:")

    async def search_moegirl(self, keyword: str, limit: int = 10) -> list[SearchResult]:
        self._ensure_init()
        return await self._moegirl.search(keyword, limit)

    async def search_baidu(self, keyword: str, limit: int = 10) -> list[SearchResult]:
        self._ensure_init()
        return await self._baidu.search(keyword, limit)

    async def search_wikipedia(self, keyword: str, limit: int = 10,
                                lang: str = "zh") -> list[SearchResult]:
        self._ensure_init()
        crawler = self._wikipedia_zh if lang == "zh" else self._wikipedia_en
        return await crawler.search(keyword, limit)

    async def search_all(
        self, keyword: str, limit: int = 5,
        sources: Optional[list[WikiSource]] = None,
    ) -> MultiSearchResult:
        self._ensure_init()
        if sources is None:
            sources = [WikiSource.MOEGIRL, WikiSource.BAIDU, WikiSource.WIKIPEDIA_ZH]
        tasks = {}
        for src in sources:
            if src == WikiSource.MOEGIRL:
                tasks[src] = self._moegirl.search(keyword, limit)
            elif src == WikiSource.BAIDU:
                tasks[src] = self._baidu.search(keyword, limit)
            elif src == WikiSource.WIKIPEDIA_ZH:
                tasks[src] = self._wikipedia_zh.search(keyword, limit)
            elif src == WikiSource.WIKIPEDIA_EN:
                tasks[src] = self._wikipedia_en.search(keyword, limit)
        gathered = await asyncio.gather(*tasks.values(), return_exceptions=True)
        result = MultiSearchResult(keyword=keyword)
        for src, res in zip(tasks.keys(), gathered):
            if isinstance(res, Exception):
                logger.warning(f"[聚合搜索] {src.value} 搜索异常: {res}")
                result.results[src] = []
            else:
                result.results[src] = res
        return result

    async def get_page(self, source: WikiSource, title: str,
                       download_images: bool = False,
                       img_dir: Optional[Path] = None) -> Optional[PageContent]:
        """获取指定平台的页面内容 (Markdown 格式)"""
        self._ensure_init()
        if source == WikiSource.MOEGIRL:
            return await self._moegirl.get_page(title, download_images, img_dir)
        elif source == WikiSource.BAIDU:
            return await self._baidu.get_page(title, download_images, img_dir)
        elif source == WikiSource.WIKIPEDIA_ZH:
            return await self._wikipedia_zh.get_page(title, download_images, img_dir)
        elif source == WikiSource.WIKIPEDIA_EN:
            return await self._wikipedia_en.get_page(title, download_images, img_dir)
        return None

    async def get_full_page(self, source: WikiSource, title: str,
                            download_images: bool = False,
                            img_dir: Optional[Path] = None) -> Optional[PageContent]:
        """获取完整页面 — 与 get_page 等价"""
        return await self.get_page(source, title, download_images, img_dir)

    # ----- CrawlResult 接口 (带消歧义检测) -----

    async def crawl_page(self, source: WikiSource, title: str) -> CrawlResult:
        """
        获取页面并返回 CrawlResult — 包含消歧义检测和错误分类。
        这是 smart_resolver 使用的主接口。
        """
        self._ensure_init()
        url = ""
        try:
            if source == WikiSource.BAIDU:
                url = f"https://baike.baidu.com/item/{quote(title)}"
                resp = await self._client_browser.get(url, follow_redirects=True)
                if resp.status_code == 403:
                    return CrawlResult(
                        success=False, status=CrawlStatus.BLOCKED,
                        status_detail=f"百度百科返回 403 (反爬拦截)",
                        http_code=403, source_url=url,
                    )
                if resp.status_code == 404:
                    return CrawlResult(
                        success=False, status=CrawlStatus.NOT_FOUND,
                        status_detail=f"百度百科未找到「{title}」",
                        http_code=404, source_url=url,
                    )
                resp.raise_for_status()
                html = resp.text
                # 消歧义检测
                is_disambig, options = _detect_baidu_disambiguation(html)
                if is_disambig and options:
                    return CrawlResult(
                        success=False, status=CrawlStatus.DISAMBIGUATION,
                        status_detail=f"「{title}」是多义词，共 {len(options)} 个义项",
                        candidate_links=options, source_url=str(resp.url),
                    )
                # 正常解析
                page = await self._baidu.get_page(str(resp.url))
                if page and page.markdown:
                    return CrawlResult(success=True, page=page,
                                       source_url=str(resp.url))
                return CrawlResult(
                    success=False, status=CrawlStatus.EMPTY,
                    status_detail=f"百度百科「{title}」页面内容为空",
                    source_url=str(resp.url),
                )
            else:
                # MediaWiki 类 (萌娘/维基)
                crawler = {
                    WikiSource.MOEGIRL: self._moegirl,
                    WikiSource.WIKIPEDIA_ZH: self._wikipedia_zh,
                    WikiSource.WIKIPEDIA_EN: self._wikipedia_en,
                }.get(source)
                if not crawler:
                    return CrawlResult(
                        success=False, status=CrawlStatus.ERROR,
                        status_detail=f"未知来源: {source}",
                    )
                page = await crawler.get_page(title)
                if not page:
                    return CrawlResult(
                        success=False, status=CrawlStatus.NOT_FOUND,
                        status_detail=f"未找到页面「{title}」",
                        source_url=url,
                    )
                # 消歧义检测
                base = crawler._base_url
                is_disambig, options = _detect_mediawiki_disambiguation(
                    page.html, base
                )
                if is_disambig and options:
                    return CrawlResult(
                        success=False, status=CrawlStatus.DISAMBIGUATION,
                        status_detail=f"「{title}」是消歧义页面，共 {len(options)} 个义项",
                        candidate_links=options, page=page,
                        source_url=page.url,
                    )
                if not page.markdown.strip():
                    return CrawlResult(
                        success=False, status=CrawlStatus.EMPTY,
                        status_detail=f"「{title}」页面内容为空",
                        source_url=page.url,
                    )
                return CrawlResult(success=True, page=page,
                                   source_url=page.url)

        except httpx.ConnectError as e:
            return CrawlResult(
                success=False, status=CrawlStatus.NETWORK_ERROR,
                status_detail=f"网络连接失败: {e}", source_url=url,
            )
        except httpx.HTTPStatusError as e:
            code = e.response.status_code
            status = CrawlStatus.BLOCKED if code == 403 else CrawlStatus.ERROR
            return CrawlResult(
                success=False, status=status,
                status_detail=f"HTTP {code}: {e}",
                http_code=code, source_url=url,
            )
        except Exception as e:
            return CrawlResult(
                success=False, status=CrawlStatus.ERROR,
                status_detail=f"未知错误: {e}", source_url=url,
            )

    async def follow_url(self, url: str, alt_ua: bool = False) -> CrawlResult:
        """
        直接用 httpx 访问 URL 获取内容 (路线 A)。
        消歧义后 AI 选中的链接直接走这里，不需要浏览器。
        """
        self._ensure_init()
        client = self._client_browser
        if alt_ua:
            # 换一个 UA 重试
            client = httpx.AsyncClient(
                headers={"User-Agent": _ALT_BROWSER_UA},
                timeout=_TIMEOUT, follow_redirects=True,
            )
        try:
            resp = await client.get(url, follow_redirects=True)
            if resp.status_code == 403:
                return CrawlResult(
                    success=False, status=CrawlStatus.BLOCKED,
                    status_detail=f"访问被拦截 (403)",
                    http_code=403, source_url=url,
                )
            if resp.status_code == 404:
                return CrawlResult(
                    success=False, status=CrawlStatus.NOT_FOUND,
                    status_detail=f"页面不存在 (404)",
                    http_code=404, source_url=url,
                )
            resp.raise_for_status()
            html = resp.text
            final_url = str(resp.url)

            # 判断来源并解析
            source = WikiSource.BAIDU
            base = "https://baike.baidu.com"
            if "moegirl" in final_url:
                source = WikiSource.MOEGIRL
                base = "https://zh.moegirl.org.cn"
            elif "zh.wikipedia" in final_url:
                source = WikiSource.WIKIPEDIA_ZH
                base = "https://zh.wikipedia.org"
            elif "en.wikipedia" in final_url:
                source = WikiSource.WIKIPEDIA_EN
                base = "https://en.wikipedia.org"

            # 消歧义检测
            if "baike.baidu" in final_url:
                is_disambig, options = _detect_baidu_disambiguation(html)
            else:
                is_disambig, options = _detect_mediawiki_disambiguation(html, base)

            if is_disambig and options:
                return CrawlResult(
                    success=False, status=CrawlStatus.DISAMBIGUATION,
                    status_detail=f"消歧义页面，共 {len(options)} 个义项",
                    candidate_links=options, source_url=final_url,
                )

            # 解析为 Markdown
            title_match = re.search(r"<title[^>]*>(.*?)</title>", html, re.I)
            title = _strip_html(title_match.group(1)) if title_match else url
            markdown = _html_to_markdown(html, base)

            if not markdown.strip():
                return CrawlResult(
                    success=False, status=CrawlStatus.EMPTY,
                    status_detail="页面内容为空", source_url=final_url,
                )

            summary = markdown[:500].rsplit("\n", 1)[0] + "..." if len(markdown) > 500 else markdown
            page = PageContent(
                title=title, summary=summary, markdown=markdown,
                html=html, url=final_url, source=source,
            )
            return CrawlResult(success=True, page=page, source_url=final_url)

        except httpx.ConnectError as e:
            return CrawlResult(
                success=False, status=CrawlStatus.NETWORK_ERROR,
                status_detail=f"网络连接失败: {e}", source_url=url,
            )
        except Exception as e:
            return CrawlResult(
                success=False, status=CrawlStatus.ERROR,
                status_detail=f"访问失败: {e}", source_url=url,
            )
        finally:
            if alt_ua:
                await client.aclose()


# ---------------------------------------------------------------------------
# 便捷函数 (一次性使用)
# ---------------------------------------------------------------------------

async def quick_search(keyword: str, limit: int = 5) -> MultiSearchResult:
    """快速聚合搜索"""
    async with WikiSearcher() as searcher:
        return await searcher.search_all(keyword, limit)


async def quick_get_page(source: WikiSource, title: str,
                         download_images: bool = False) -> Optional[PageContent]:
    """快速获取页面"""
    async with WikiSearcher() as searcher:
        return await searcher.get_page(source, title, download_images)


async def quick_crawl(source: WikiSource, title: str) -> CrawlResult:
    """快速爬取页面 (带消歧义检测)"""
    async with WikiSearcher() as searcher:
        return await searcher.crawl_page(source, title)

