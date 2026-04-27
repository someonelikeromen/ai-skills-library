"""
浏览器代理测试
==============
运行: python -m pytest .cursor/skills/browser-agent/test_browser_agent.py -v
"""
from __future__ import annotations
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))

import pytest
from browser_agent import BrowserAgent, BrowseResult, _html_to_md, _extract_links


class TestHtmlToMd:
    def test_basic(self):
        result = _html_to_md("<h1>标题</h1><p>段落</p>")
        assert "标题" in result
        assert "段落" in result

    def test_with_scripts(self):
        result = _html_to_md("<p>内容</p><script>alert(1)</script>")
        assert "alert" not in result
        assert "内容" in result


class TestExtractLinks:
    def test_basic(self):
        html = '<a href="https://example.com">链接</a><a href="/page">页面</a>'
        links = _extract_links(html, base_url="https://base.com")
        assert len(links) == 2
        assert links[0]["text"] == "链接"
        assert links[1]["href"] == "https://base.com/page"

    def test_skip_anchors(self):
        html = '<a href="#">跳过</a><a href="javascript:void(0)">跳过2</a><a href="/ok">保留</a>'
        links = _extract_links(html)
        assert len(links) == 1
        assert links[0]["text"] == "保留"


class TestBrowseResult:
    def test_default(self):
        r = BrowseResult()
        assert r.success is True
        assert r.url == ""

    def test_error(self):
        r = BrowseResult(success=False, error="超时")
        assert not r.success


class TestBrowserAgentAvailability:
    def test_is_available(self):
        available = BrowserAgent.is_available()
        assert isinstance(available, bool)


@pytest.mark.online
class TestBrowserAgentOnline:
    """在线测试 — 需要 Playwright 和网络"""

    @pytest.mark.asyncio
    async def test_open_url(self):
        if not BrowserAgent.is_available():
            pytest.skip("Playwright 未安装")
        async with BrowserAgent() as agent:
            result = await agent.open_url("https://example.com")
            assert result.success
            assert "Example" in result.title
            assert len(result.markdown) > 0

    @pytest.mark.asyncio
    async def test_screenshot(self):
        if not BrowserAgent.is_available():
            pytest.skip("Playwright 未安装")
        async with BrowserAgent() as agent:
            await agent.open_url("https://example.com")
            path = await agent.screenshot("test")
            assert path  # 路径非空
