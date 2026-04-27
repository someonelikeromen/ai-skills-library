"""
智能解析器 — AI Agent Loop
============================
AI 驱动的决策循环:
  1. API 查询 → AI 评估结果
  2. 不满意 → AI 决定行动 (follow_link / search_again / retry_browser / give_up)
  3. 执行行动 → AI 再评估 → 循环直到满意或达到上限

双路线:
  路线 A (httpx): 通过 URL 拼接直接请求，覆盖 90% 场景
  路线 B (Playwright): 可选后备，处理 JS 渲染/复杂反爬
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Optional, Callable, Awaitable

from loguru import logger

# 同目录导入
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))

from wiki_crawler import (
    WikiSearcher, WikiSource, CrawlResult, CrawlStatus, PageContent
)

# 延迟导入 browser_agent (可选)
_browser_agent_dir = str(Path(__file__).parent.parent / "browser-agent")
if _browser_agent_dir not in sys.path:
    sys.path.insert(0, _browser_agent_dir)


@dataclass
class ResolveResult:
    """最终解析结果"""
    success: bool
    page: Optional[PageContent] = None
    error: str = ""
    rounds: int = 0                     # 经过了几轮决策
    actions_taken: list[str] = field(default_factory=list)  # 行动日志


# AI 判断 Prompt
JUDGE_PROMPT = """你在帮助查找百科信息。请判断当前获取的结果是否满足需求。

查询: {query}
上下文: {context}

当前结果:
{result_summary}

请以 JSON 格式返回你的判断（不要返回其他内容）:
{{
  "satisfied": true/false,
  "reason": "判断理由",
  "action": "follow_link" | "search_again" | "retry_alt_ua" | "retry_browser" | "give_up",
  "action_params": {{
    "url": "要访问的URL (follow_link/retry_browser时)",
    "keyword": "新的搜索关键词 (search_again时)"
  }}
}}

决策规则:
- 状态为 ok 且内容相关 → satisfied=true
- 消歧义/多义词 → 从候选链接中选最匹配上下文的, action=follow_link, 给出对应url
- 被拦截(blocked) → 先尝试 action=retry_alt_ua, 如果已经重试过则 action=retry_browser
- 内容不相关 → action=search_again, 给出更精确的关键词
- 404/确实无结果 → action=give_up
- 页面为空 → action=retry_browser 或 give_up"""


# LLM 调用类型: async (prompt: str) -> str
LLMCallable = Callable[[str], Awaitable[str]]


def _parse_ai_response(text: str) -> dict:
    """解析 AI 返回的 JSON，容错处理"""
    # 去掉 markdown 代码块标记
    cleaned = re.sub(r'```json\s*', '', text)
    cleaned = re.sub(r'```\s*', '', cleaned)
    # 尝试找到最外层的 {} 对
    depth = 0
    start = -1
    for i, c in enumerate(cleaned):
        if c == '{':
            if depth == 0:
                start = i
            depth += 1
        elif c == '}':
            depth -= 1
            if depth == 0 and start >= 0:
                try:
                    return json.loads(cleaned[start:i+1])
                except json.JSONDecodeError:
                    start = -1
                    continue
    # 兜底: 判断是否包含 satisfied 关键词
    if "satisfied" in text.lower() and "true" in text.lower():
        return {"satisfied": True, "reason": "AI 判断满意", "action": "none", "action_params": {}}
    return {"satisfied": False, "reason": "无法解析AI响应", "action": "give_up", "action_params": {}}


class SmartResolver:
    """
    AI 驱动的智能解析器。

    用法:
        async with WikiSearcher() as wiki:
            resolver = SmartResolver(llm_call=my_llm, wiki_searcher=wiki)
            result = await resolver.resolve("勇者", context="正在讨论RPG游戏")
    """

    def __init__(
        self,
        llm_call: LLMCallable,
        wiki_searcher: WikiSearcher,
        browser_agent=None,
        max_rounds: int = 5,
    ):
        self.llm = llm_call
        self.wiki = wiki_searcher
        self.browser = browser_agent
        self.max_rounds = max_rounds

    async def resolve(
        self,
        query: str,
        source: WikiSource = WikiSource.WIKIPEDIA_ZH,
        context: str = "",
    ) -> ResolveResult:
        """
        AI Agent Loop:
        1. API 查询
        2. AI 评估 → 满意则返回
        3. AI 决定行动 → 执行 → 循环
        """
        actions_taken = []

        # Round 0: 初始查询
        crawl = await self.wiki.crawl_page(source, query)
        actions_taken.append(f"crawl_page({source.value}, {query}) → {crawl.status.value}")

        if crawl.success:
            # 快速路径: API 直接成功
            return ResolveResult(success=True, page=crawl.page, rounds=0,
                                 actions_taken=actions_taken)

        retried_alt_ua = False
        retried_browser = False

        for round_num in range(1, self.max_rounds + 1):
            # AI 评估当前结果
            prompt = JUDGE_PROMPT.format(
                query=query,
                context=context or "(无上下文)",
                result_summary=crawl.summary_for_ai(),
            )

            try:
                ai_text = await self.llm(prompt)
                judgment = _parse_ai_response(ai_text)
            except Exception as e:
                logger.warning(f"[SmartResolver] AI 调用失败: {e}")
                judgment = {"satisfied": False, "action": "give_up",
                           "reason": f"AI调用失败: {e}", "action_params": {}}

            action = judgment.get("action", "give_up")
            params = judgment.get("action_params", {})
            reason = judgment.get("reason", "")

            logger.info(f"[SmartResolver] Round {round_num}: {action} — {reason}")

            if judgment.get("satisfied"):
                return ResolveResult(
                    success=True, page=crawl.page,
                    rounds=round_num, actions_taken=actions_taken,
                )

            # 执行 AI 决定的行动
            if action == "follow_link":
                url = params.get("url", "")
                if not url and crawl.candidate_links:
                    url = crawl.candidate_links[0]["url"]
                if url:
                    crawl = await self.wiki.follow_url(url)
                    actions_taken.append(f"follow_url({url}) → {crawl.status.value}")
                else:
                    actions_taken.append("follow_link: 无可用URL")
                    break

            elif action == "search_again":
                new_kw = params.get("keyword", query)
                crawl = await self.wiki.crawl_page(source, new_kw)
                actions_taken.append(f"crawl_page({new_kw}) → {crawl.status.value}")

            elif action == "retry_alt_ua":
                if not retried_alt_ua:
                    retried_alt_ua = True
                    url = crawl.source_url or params.get("url", "")
                    if url:
                        crawl = await self.wiki.follow_url(url, alt_ua=True)
                        actions_taken.append(f"follow_url(alt_ua, {url}) → {crawl.status.value}")
                    else:
                        actions_taken.append("retry_alt_ua: 无URL")
                        break
                else:
                    # 已经试过换UA，跳到浏览器
                    action = "retry_browser"

            if action == "retry_browser":
                if not retried_browser and self.browser and self._browser_available():
                    retried_browser = True
                    url = crawl.source_url or params.get("url", "")
                    if url:
                        browse = await self.browser.open_url(url)
                        if browse.success and browse.markdown:
                            page = PageContent(
                                title=browse.title, summary=browse.markdown[:500],
                                markdown=browse.markdown, html=browse.html,
                                url=browse.url,
                            )
                            crawl = CrawlResult(success=True, page=page,
                                               source_url=browse.url)
                        else:
                            crawl = CrawlResult(
                                success=False, status=CrawlStatus.ERROR,
                                status_detail=f"浏览器访问失败: {browse.error}",
                                source_url=url,
                            )
                        actions_taken.append(f"browser({url}) → {crawl.status.value}")
                    else:
                        actions_taken.append("retry_browser: 无URL")
                        break
                else:
                    actions_taken.append("retry_browser: 不可用")
                    break

            elif action == "give_up":
                actions_taken.append(f"give_up: {reason}")
                break

            # 本轮执行后如果成功了，直接返回
            if crawl.success:
                return ResolveResult(
                    success=True, page=crawl.page,
                    rounds=round_num, actions_taken=actions_taken,
                )

        # 循环结束仍未成功
        return ResolveResult(
            success=False, error=reason or crawl.status_detail or "超出最大重试次数",
            rounds=self.max_rounds, actions_taken=actions_taken,
        )

    def _browser_available(self) -> bool:
        if self.browser is None:
            return False
        try:
            from browser_agent import BrowserAgent
            return BrowserAgent.is_available()
        except ImportError:
            return False


# ---------------------------------------------------------------------------
# 便捷函数
# ---------------------------------------------------------------------------

async def smart_resolve(
    query: str,
    llm_call: LLMCallable,
    source: WikiSource = WikiSource.WIKIPEDIA_ZH,
    context: str = "",
) -> ResolveResult:
    """一次性智能解析"""
    async with WikiSearcher() as wiki:
        resolver = SmartResolver(llm_call=llm_call, wiki_searcher=wiki)
        return await resolver.resolve(query, source, context)
