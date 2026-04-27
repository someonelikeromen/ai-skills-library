"""
百科爬虫技能 — 测试套件
========================
包含以下测试:
  1. 单元测试 (离线，使用 mock)  — 验证数据解析逻辑
  2. 集成测试 (在线)             — 验证真实 API 调用

运行方式:
    python -m pytest .cursor/skills/wiki-crawler/test_wiki_crawler.py -v
    python -m pytest .cursor/skills/wiki-crawler/test_wiki_crawler.py -v -m "not online"
    python -m pytest .cursor/skills/wiki-crawler/test_wiki_crawler.py -v -m online
"""

from __future__ import annotations

import sys
from pathlib import Path

# 确保同目录下的 wiki_crawler.py 可被导入
sys.path.insert(0, str(Path(__file__).parent))

import pytest
import httpx
from unittest.mock import AsyncMock, MagicMock

from wiki_crawler import (
    WikiSearcher,
    WikiSource,
    SearchResult,
    PageContent,
    MultiSearchResult,
    MoegirlCrawler,
    BaiduBaikeCrawler,
    WikipediaCrawler,
    quick_search,
    _strip_html,
    _html_to_markdown,
)


online = pytest.mark.online


# ===================================================================
# 工具函数测试
# ===================================================================

class TestStripHtml:
    def test_basic_tags(self):
        assert _strip_html("<b>bold</b>") == "bold"

    def test_nested_tags(self):
        assert _strip_html('<span class="x"><em>hello</em></span>') == "hello"

    def test_html_entities(self):
        assert _strip_html("&amp; &lt; &gt;") == "& < >"

    def test_empty_string(self):
        assert _strip_html("") == ""

    def test_no_tags(self):
        assert _strip_html("plain text") == "plain text"


class TestHtmlToMarkdown:
    def test_heading(self):
        result = _html_to_markdown("<h2>标题</h2>")
        assert "标题" in result
        assert "#" in result

    def test_paragraph(self):
        result = _html_to_markdown("<p>这是段落</p>")
        assert "这是段落" in result

    def test_link(self):
        result = _html_to_markdown('<a href="https://example.com">链接</a>')
        assert "[链接]" in result
        assert "example.com" in result

    def test_image(self):
        result = _html_to_markdown('<img src="https://example.com/img.png" alt="图片"/>')
        assert "img.png" in result

    def test_relative_link_fix(self):
        result = _html_to_markdown(
            '<a href="/wiki/Test">Test</a>', base_url="https://zh.wikipedia.org"
        )
        assert "zh.wikipedia.org" in result


# ===================================================================
# 数据模型测试
# ===================================================================

class TestSearchResult:
    def test_clean_snippet(self):
        r = SearchResult(
            title="测试",
            snippet='<span class="searchmatch">初音</span>未来',
            source=WikiSource.MOEGIRL,
        )
        assert r.clean_snippet == "初音未来"

    def test_clean_snippet_entities(self):
        r = SearchResult(title="测试", snippet="A &amp; B", source=WikiSource.BAIDU)
        assert r.clean_snippet == "A & B"


class TestPageContent:
    def test_content_property(self):
        p = PageContent(title="Test", markdown="# Hello", summary="Hello")
        assert p.content == "# Hello"

    def test_content_fallback(self):
        p = PageContent(title="Test", markdown="", summary="Summary only")
        assert p.content == "Summary only"


class TestMultiSearchResult:
    def test_total_count(self):
        msr = MultiSearchResult(
            keyword="test",
            results={
                WikiSource.MOEGIRL: [
                    SearchResult(title="a", source=WikiSource.MOEGIRL),
                    SearchResult(title="b", source=WikiSource.MOEGIRL),
                ],
                WikiSource.BAIDU: [
                    SearchResult(title="c", source=WikiSource.BAIDU),
                ],
            },
        )
        assert msr.total_count == 3

    def test_empty(self):
        msr = MultiSearchResult(keyword="empty")
        assert msr.total_count == 0


# ===================================================================
# Mock 数据
# ===================================================================

MOCK_MEDIAWIKI_SEARCH_RESPONSE = {
    "query": {
        "search": [
            {"title": "初音未来", "pageid": 12345,
             "snippet": '<span class="searchmatch">初音未来</span>是虚拟歌手'},
            {"title": "初音未来 -Project DIVA-", "pageid": 12346,
             "snippet": "系列游戏"},
        ]
    }
}

MOCK_MEDIAWIKI_PARSE_RESPONSE = {
    "parse": {
        "title": "初音未来",
        "pageid": 12345,
        "displaytitle": "初音未来",
        "text": {
            "*": "<h2>概要</h2><p>初音未来是由Crypton开发的<b>虚拟歌手</b>软件。</p>"
                 '<img src="//example.com/miku.png" alt="初音"/>'
        },
        "categories": [{"*": "VOCALOID"}, {"*": "虚拟歌手"}],
    }
}

MOCK_BAIDU_HTML = """
<html>
<head>
<title>Python_百度百科</title>
<meta name="description" content="Python是一种广泛使用的解释型高级编程语言">
</head>
<body>
<div class="lemma-summary">
Python是一种广泛使用的<a>解释型</a>、高级、通用型编程语言。
</div>
<div class="main-content">
<p>Python的设计哲学强调代码的可读性和简洁的语法。</p>
</div>
</body>
</html>
"""

MOCK_BAIDU_SEARCH_HTML = """
<html><head><title>搜索结果</title></head>
<body>
<div class="search-list">
<a href="/item/Python/407313">Python</a>
<a href="/item/Python%E8%AF%AD%E8%A8%80">Python语言</a>
<a href="/item/%E7%BC%96%E7%A8%8B">编程</a>
</div>
</body>
</html>
"""


# ===================================================================
# 离线单元测试 — 萌娘百科
# ===================================================================

class TestMoegirlCrawlerUnit:
    @pytest.fixture
    def mock_client(self):
        return AsyncMock(spec=httpx.AsyncClient)

    @pytest.fixture
    def crawler(self, mock_client):
        return MoegirlCrawler(mock_client)

    @pytest.mark.asyncio
    async def test_search_success(self, crawler, mock_client):
        response = MagicMock()
        response.json.return_value = MOCK_MEDIAWIKI_SEARCH_RESPONSE
        response.raise_for_status = MagicMock()
        mock_client.get.return_value = response

        results = await crawler.search("初音未来", limit=5)
        assert len(results) == 2
        assert results[0].title == "初音未来"
        assert results[0].source == WikiSource.MOEGIRL

    @pytest.mark.asyncio
    async def test_search_network_error(self, crawler, mock_client):
        mock_client.get.side_effect = httpx.ConnectError("网络不可达")
        results = await crawler.search("测试", limit=5)
        assert results == []

    @pytest.mark.asyncio
    async def test_get_page_success(self, crawler, mock_client):
        response = MagicMock()
        response.json.return_value = MOCK_MEDIAWIKI_PARSE_RESPONSE
        response.raise_for_status = MagicMock()
        mock_client.get.return_value = response

        page = await crawler.get_page("初音未来")
        assert page is not None
        assert page.title == "初音未来"
        assert "Crypton" in page.markdown
        assert "虚拟歌手" in page.markdown
        assert page.source == WikiSource.MOEGIRL
        assert len(page.categories) == 2

    @pytest.mark.asyncio
    async def test_get_page_not_found(self, crawler, mock_client):
        response = MagicMock()
        response.json.return_value = {"error": {"code": "missingtitle"}}
        response.raise_for_status = MagicMock()
        mock_client.get.return_value = response

        page = await crawler.get_page("不存在的页面")
        assert page is None


# ===================================================================
# 离线单元测试 — 百度百科
# ===================================================================

class TestBaiduBaikeCrawlerUnit:
    @pytest.fixture
    def mock_client(self):
        return AsyncMock(spec=httpx.AsyncClient)

    @pytest.fixture
    def crawler(self, mock_client):
        return BaiduBaikeCrawler(mock_client)

    def test_extract_summary(self):
        summary = BaiduBaikeCrawler._extract_summary(MOCK_BAIDU_HTML)
        assert "Python" in summary
        assert "解释型" in summary

    def test_extract_summary_meta_fallback(self):
        html = '<html><meta name="description" content="这是测试描述"></html>'
        summary = BaiduBaikeCrawler._extract_summary(html)
        assert summary == "这是测试描述"

    def test_parse_search_results(self):
        results = BaiduBaikeCrawler._parse_search_results(MOCK_BAIDU_SEARCH_HTML, 10)
        assert len(results) >= 2
        assert results[0].title == "Python"
        assert results[0].source == WikiSource.BAIDU

    @pytest.mark.asyncio
    async def test_get_page_success(self, crawler, mock_client):
        response = MagicMock()
        response.status_code = 200
        response.text = MOCK_BAIDU_HTML
        response.url = httpx.URL("https://baike.baidu.com/item/Python/407313")
        response.raise_for_status = MagicMock()
        mock_client.get.return_value = response

        page = await crawler.get_page("Python")
        assert page is not None
        assert "Python" in page.title
        assert len(page.summary) > 0
        assert len(page.markdown) > 0
        assert page.source == WikiSource.BAIDU

    @pytest.mark.asyncio
    async def test_get_page_network_error(self, crawler, mock_client):
        mock_client.get.side_effect = httpx.ConnectError("连接失败")
        page = await crawler.get_page("测试")
        assert page is None


# ===================================================================
# 离线单元测试 — 维基百科
# ===================================================================

class TestWikipediaCrawlerUnit:
    @pytest.fixture
    def mock_client(self):
        return AsyncMock(spec=httpx.AsyncClient)

    @pytest.fixture
    def crawler(self, mock_client):
        return WikipediaCrawler(mock_client, lang="zh")

    @pytest.mark.asyncio
    async def test_search_success(self, crawler, mock_client):
        response = MagicMock()
        response.json.return_value = MOCK_MEDIAWIKI_SEARCH_RESPONSE
        response.raise_for_status = MagicMock()
        mock_client.get.return_value = response

        results = await crawler.search("初音未来", limit=5)
        assert len(results) == 2
        assert results[0].source == WikiSource.WIKIPEDIA_ZH

    @pytest.mark.asyncio
    async def test_get_page_returns_markdown(self, crawler, mock_client):
        response = MagicMock()
        response.json.return_value = MOCK_MEDIAWIKI_PARSE_RESPONSE
        response.raise_for_status = MagicMock()
        mock_client.get.return_value = response

        page = await crawler.get_page("初音未来")
        assert page is not None
        assert page.markdown  # Markdown 非空
        assert page.html  # HTML 非空
        assert "#" in page.markdown or "虚拟歌手" in page.markdown

    @pytest.mark.asyncio
    async def test_en_wikipedia(self, mock_client):
        crawler = WikipediaCrawler(mock_client, lang="en")
        assert crawler._source == WikiSource.WIKIPEDIA_EN
        assert "en.wikipedia" in crawler._base_url


# ===================================================================
# 离线单元测试 — 聚合搜索器
# ===================================================================

class TestWikiSearcherUnit:
    @pytest.mark.asyncio
    async def test_context_manager(self):
        async with WikiSearcher() as searcher:
            assert searcher._client is not None
            assert searcher._moegirl is not None

    @pytest.mark.asyncio
    async def test_not_initialized_error(self):
        searcher = WikiSearcher()
        with pytest.raises(RuntimeError, match="未初始化"):
            await searcher.search_moegirl("test")

    @pytest.mark.asyncio
    async def test_search_all_with_mock(self):
        async with WikiSearcher() as searcher:
            searcher._moegirl.search = AsyncMock(
                return_value=[SearchResult(title="M1", source=WikiSource.MOEGIRL)])
            searcher._baidu.search = AsyncMock(
                return_value=[SearchResult(title="B1", source=WikiSource.BAIDU)])
            searcher._wikipedia_zh.search = AsyncMock(
                return_value=[SearchResult(title="W1", source=WikiSource.WIKIPEDIA_ZH)])

            result = await searcher.search_all("测试")
            assert result.total_count == 3

    @pytest.mark.asyncio
    async def test_search_all_partial_failure(self):
        async with WikiSearcher() as searcher:
            searcher._moegirl.search = AsyncMock(side_effect=Exception("挂了"))
            searcher._baidu.search = AsyncMock(
                return_value=[SearchResult(title="OK", source=WikiSource.BAIDU)])
            searcher._wikipedia_zh.search = AsyncMock(return_value=[])

            result = await searcher.search_all("测试")
            assert result.results[WikiSource.MOEGIRL] == []
            assert len(result.results[WikiSource.BAIDU]) == 1

    @pytest.mark.asyncio
    async def test_search_selected_sources(self):
        async with WikiSearcher() as searcher:
            searcher._wikipedia_zh.search = AsyncMock(
                return_value=[SearchResult(title="W", source=WikiSource.WIKIPEDIA_ZH)])
            searcher._moegirl.search = AsyncMock()
            searcher._baidu.search = AsyncMock()

            result = await searcher.search_all("测试", sources=[WikiSource.WIKIPEDIA_ZH])
            assert WikiSource.WIKIPEDIA_ZH in result.results
            assert WikiSource.MOEGIRL not in result.results


# ===================================================================
# 在线集成测试 (需要网络)
# ===================================================================

def _safe_print(text: str):
    try:
        print(text)
    except UnicodeEncodeError:
        print(text.encode("gbk", errors="replace").decode("gbk"))


@pytest.mark.online
class TestOnlineIntegration:
    """
    在线集成测试 — 真实网络请求。
    使用 `pytest -m online` 运行。
    """

    @pytest.mark.asyncio
    async def test_wikipedia_zh_search(self):
        async with WikiSearcher() as searcher:
            results = await searcher.search_wikipedia("Python", limit=3, lang="zh")
            assert len(results) > 0
            assert results[0].source == WikiSource.WIKIPEDIA_ZH
            _safe_print(f"\n[维基百科中文] 搜索 'Python' 得到 {len(results)} 条结果")

    @pytest.mark.asyncio
    async def test_wikipedia_get_page_markdown(self):
        """维基百科获取页面 → Markdown 格式"""
        async with WikiSearcher() as searcher:
            page = await searcher.get_page(WikiSource.WIKIPEDIA_ZH, "Python")
            assert page is not None
            assert page.title
            assert len(page.markdown) > 100  # Markdown 内容充实
            assert len(page.html) > 100      # HTML 也有
            assert "#" in page.markdown or "Python" in page.markdown
            _safe_print(f"\n[维基百科] Markdown 长度: {len(page.markdown)} 字符")
            _safe_print(f"  前 200 字: {page.markdown[:200]}...")

    @pytest.mark.asyncio
    async def test_moegirl_search(self):
        async with WikiSearcher() as searcher:
            results = await searcher.search_moegirl("初音未来", limit=3)
            _safe_print(f"\n[萌娘百科] 搜索 '初音未来' 得到 {len(results)} 条结果")
            if results:
                assert results[0].source == WikiSource.MOEGIRL

    @pytest.mark.asyncio
    async def test_baidu_search(self):
        async with WikiSearcher() as searcher:
            results = await searcher.search_baidu("Python", limit=3)
            _safe_print(f"\n[百度百科] 搜索 'Python' 得到 {len(results)} 条结果")
            if results:
                assert results[0].source == WikiSource.BAIDU

    @pytest.mark.asyncio
    async def test_search_all(self):
        async with WikiSearcher() as searcher:
            result = await searcher.search_all("Python", limit=3)
            _safe_print(f"\n[聚合搜索] '{result.keyword}' 共 {result.total_count} 条")
            for src, items in result.results.items():
                _safe_print(f"  [{src.value}] {len(items)} 条")
            assert result.total_count > 0

    @pytest.mark.asyncio
    async def test_quick_search(self):
        result = await quick_search("人工智能", limit=3)
        assert result.keyword == "人工智能"
        assert result.total_count > 0
