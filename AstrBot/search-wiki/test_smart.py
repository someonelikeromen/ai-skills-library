"""
新增功能测试 — CrawlResult / 消歧义 / SmartResolver
=====================================================
运行: python -m pytest .cursor/skills/wiki-crawler/test_smart.py -v
"""
from __future__ import annotations
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
import json

from wiki_crawler import (
    CrawlResult, CrawlStatus, WikiSource, PageContent,
    _detect_baidu_disambiguation, _detect_mediawiki_disambiguation,
    WikiSearcher,
)
from smart_resolver import SmartResolver, ResolveResult, _parse_ai_response


# ===================================================================
# 消歧义检测测试
# ===================================================================

MOCK_BAIDU_DISAMBIG_HTML = """
<html><head><title>勇者_百度百科</title></head>
<body>
<div class="lemmaWgt-polysemant">
本词条是一个多义词，请在下列义项中选择浏览
</div>
<ul>
<li><a href="/item/勇者/12345">日式角色扮演游戏及动漫中的虚构角色</a></li>
<li><a href="/item/勇者/67890">2023年YOASOBI创作并推出的歌曲</a></li>
<li><a href="/item/勇者/11111">游戏《英雄联盟》勇者系列限定皮肤</a></li>
</ul>
</body></html>
"""

MOCK_MEDIAWIKI_DISAMBIG_HTML = """
<div class="mw-parser-output">
<div class="dmbox disambig">这是一个消歧义页面</div>
<ul>
<li><a href="/wiki/Python_(编程语言)">Python (编程语言)</a> — 一种编程语言</li>
<li><a href="/wiki/Python_(蛇)">Python (蛇)</a> — 蟒蛇属</li>
<li><a href="/wiki/Monty_Python">Monty Python</a> — 英国喜剧团体</li>
</ul>
</div>
"""


class TestBaiduDisambiguation:
    def test_detect_disambig(self):
        is_disambig, options = _detect_baidu_disambiguation(MOCK_BAIDU_DISAMBIG_HTML)
        assert is_disambig is True
        assert len(options) >= 3
        assert any("日式角色" in o["title"] or "RPG" in o.get("desc", "") for o in options)

    def test_not_disambig(self):
        normal_html = "<html><body><p>正常页面内容</p></body></html>"
        is_disambig, options = _detect_baidu_disambiguation(normal_html)
        assert is_disambig is False
        assert options == []


class TestMediawikiDisambiguation:
    def test_detect_disambig(self):
        is_disambig, options = _detect_mediawiki_disambiguation(
            MOCK_MEDIAWIKI_DISAMBIG_HTML, "https://zh.wikipedia.org"
        )
        assert is_disambig is True
        assert len(options) >= 3
        titles = [o["title"] for o in options]
        assert "Monty Python" in titles

    def test_not_disambig(self):
        normal_html = "<div class='mw-parser-output'><p>正常内容</p></div>"
        is_disambig, options = _detect_mediawiki_disambiguation(
            normal_html, "https://zh.wikipedia.org"
        )
        assert is_disambig is False


# ===================================================================
# CrawlResult 测试
# ===================================================================

class TestCrawlResult:
    def test_success(self):
        r = CrawlResult(success=True, page=PageContent(title="Test", markdown="# OK"))
        assert r.success
        assert r.status == CrawlStatus.OK

    def test_disambiguation(self):
        r = CrawlResult(
            success=False, status=CrawlStatus.DISAMBIGUATION,
            status_detail="多义词，共3个义项",
            candidate_links=[
                {"title": "A", "url": "http://a", "desc": "desc A", "category": "游戏"},
                {"title": "B", "url": "http://b", "desc": "desc B", "category": ""},
            ]
        )
        summary = r.summary_for_ai()
        assert "disambiguation" in summary
        assert "游戏" in summary
        assert "http://a" in summary

    def test_blocked(self):
        r = CrawlResult(success=False, status=CrawlStatus.BLOCKED,
                        status_detail="403", http_code=403)
        assert not r.success
        assert r.http_code == 403


# ===================================================================
# AI 响应解析测试
# ===================================================================

class TestParseAiResponse:
    def test_valid_json(self):
        text = '{"satisfied": true, "reason": "ok", "action": "none", "action_params": {}}'
        r = _parse_ai_response(text)
        assert r["satisfied"] is True

    def test_json_in_markdown(self):
        text = '```json\n{"satisfied": false, "action": "follow_link", "reason": "多义词", "action_params": {"url": "http://x"}}\n```'
        r = _parse_ai_response(text)
        assert r["satisfied"] is False
        assert r["action"] == "follow_link"

    def test_garbage(self):
        r = _parse_ai_response("无法解析的文本")
        assert r["action"] == "give_up"


# ===================================================================
# SmartResolver Mock 测试
# ===================================================================

class TestSmartResolverMock:
    @pytest.mark.asyncio
    async def test_direct_success(self):
        """API 直接成功 → 不需要 AI 介入"""
        async with WikiSearcher() as wiki:
            # Mock crawl_page 直接成功
            wiki.crawl_page = AsyncMock(return_value=CrawlResult(
                success=True, page=PageContent(title="Python", markdown="# Python"),
            ))
            mock_llm = AsyncMock()  # 不应该被调用
            resolver = SmartResolver(llm_call=mock_llm, wiki_searcher=wiki)
            result = await resolver.resolve("Python", WikiSource.WIKIPEDIA_ZH)
            assert result.success
            assert result.page.title == "Python"
            assert result.rounds == 0
            mock_llm.assert_not_called()

    @pytest.mark.asyncio
    async def test_disambiguation_then_follow(self):
        """消歧义 → AI 选链接 → follow_url 成功"""
        async with WikiSearcher() as wiki:
            # 第一次: 消歧义
            wiki.crawl_page = AsyncMock(return_value=CrawlResult(
                success=False, status=CrawlStatus.DISAMBIGUATION,
                status_detail="多义词", source_url="http://example.com",
                candidate_links=[
                    {"title": "RPG角色", "url": "http://rpg", "desc": "游戏角色", "category": "游戏"},
                    {"title": "歌曲", "url": "http://song", "desc": "YOASOBI", "category": "音乐"},
                ],
            ))
            # follow_url 成功
            wiki.follow_url = AsyncMock(return_value=CrawlResult(
                success=True, page=PageContent(title="RPG角色", markdown="# RPG"),
            ))
            # AI 选第一个链接
            mock_llm = AsyncMock(return_value=json.dumps({
                "satisfied": False, "reason": "消歧义",
                "action": "follow_link",
                "action_params": {"url": "http://rpg"}
            }))
            resolver = SmartResolver(llm_call=mock_llm, wiki_searcher=wiki)
            result = await resolver.resolve("勇者", context="RPG游戏讨论")
            assert result.success
            assert result.page.title == "RPG角色"
            assert result.rounds == 1
            wiki.follow_url.assert_called_once_with("http://rpg")

    @pytest.mark.asyncio
    async def test_give_up(self):
        """AI 决定放弃"""
        async with WikiSearcher() as wiki:
            wiki.crawl_page = AsyncMock(return_value=CrawlResult(
                success=False, status=CrawlStatus.NOT_FOUND,
                status_detail="页面不存在",
            ))
            mock_llm = AsyncMock(return_value=json.dumps({
                "satisfied": False, "reason": "确实不存在",
                "action": "give_up", "action_params": {}
            }))
            resolver = SmartResolver(llm_call=mock_llm, wiki_searcher=wiki)
            result = await resolver.resolve("不存在的词条")
            assert not result.success
            assert "不存在" in result.error or "give_up" in str(result.actions_taken)

    @pytest.mark.asyncio
    async def test_max_rounds(self):
        """达到最大轮次限制"""
        async with WikiSearcher() as wiki:
            wiki.crawl_page = AsyncMock(return_value=CrawlResult(
                success=False, status=CrawlStatus.BLOCKED,
                status_detail="403", source_url="http://x",
            ))
            wiki.follow_url = AsyncMock(return_value=CrawlResult(
                success=False, status=CrawlStatus.BLOCKED,
                status_detail="还是403", source_url="http://x",
            ))
            mock_llm = AsyncMock(return_value=json.dumps({
                "satisfied": False, "reason": "被拦截",
                "action": "retry_alt_ua", "action_params": {"url": "http://x"}
            }))
            resolver = SmartResolver(llm_call=mock_llm, wiki_searcher=wiki, max_rounds=2)
            result = await resolver.resolve("test")
            assert not result.success
