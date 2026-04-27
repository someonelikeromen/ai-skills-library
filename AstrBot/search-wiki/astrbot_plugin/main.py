"""
AstrBot 百科爬虫插件 (增强版)
==============================
集成 SmartResolver — AI 自主决策循环:
  1. /wiki <关键词> — 搜索百科
  2. /wiki_page <来源> <标题> — 获取页面
  3. LLM Tool: search_wiki — AI 自动搜索
  4. LLM Tool: smart_wiki — AI 智能获取 (含消歧义自动处理)
"""

import sys
from pathlib import Path

_skill_dir = str(Path(__file__).parent.parent)
if _skill_dir not in sys.path:
    sys.path.insert(0, _skill_dir)

from wiki_crawler import WikiSearcher, WikiSource, quick_search, quick_get_page
from smart_resolver import SmartResolver, smart_resolve

from astrbot.api.event import filter, AstrMessageEvent, MessageEventResult
from astrbot.api.star import Context, Star, register
from astrbot.api import logger

_SOURCE_MAP = {
    "萌娘": WikiSource.MOEGIRL, "moegirl": WikiSource.MOEGIRL,
    "百度": WikiSource.BAIDU, "baidu": WikiSource.BAIDU,
    "维基": WikiSource.WIKIPEDIA_ZH, "wikipedia": WikiSource.WIKIPEDIA_ZH,
    "wiki_zh": WikiSource.WIKIPEDIA_ZH, "wiki_en": WikiSource.WIKIPEDIA_EN,
    "en": WikiSource.WIKIPEDIA_EN,
}


@register("astrbot_plugin_wiki_crawler", "new-maker",
          "多平台百科搜索 + AI 智能消歧义 (萌娘/百度/维基)", "2.0.0")
class WikiCrawlerPlugin(Star):
    def __init__(self, context: Context):
        super().__init__(context)

    # ---- /wiki <关键词> ----
    @filter.command("wiki")
    async def wiki_search_cmd(self, event: AstrMessageEvent, keyword: str = ""):
        if not keyword:
            yield event.plain_result("用法: /wiki <关键词>\n例: /wiki 初音未来")
            return
        result = await quick_search(keyword, limit=5)
        if result.total_count == 0:
            yield event.plain_result(f"未找到与「{keyword}」相关的百科结果。")
            return
        lines = [f"🔍 百科搜索: {keyword} (共 {result.total_count} 条)\n"]
        labels = {
            WikiSource.MOEGIRL: "🌸 萌娘百科", WikiSource.BAIDU: "📘 百度百科",
            WikiSource.WIKIPEDIA_ZH: "🌐 维基百科(中)", WikiSource.WIKIPEDIA_EN: "🌐 维基百科(英)",
        }
        for source, items in result.results.items():
            if not items:
                continue
            lines.append(f"\n**{labels.get(source, source.value)}**")
            for r in items:
                snippet = r.clean_snippet[:80] + "..." if len(r.clean_snippet) > 80 else r.clean_snippet
                lines.append(f"  • {r.title}")
                if snippet:
                    lines.append(f"    {snippet}")
        yield event.plain_result("\n".join(lines))

    # ---- /wiki_page <来源> <标题> ----
    @filter.command("wiki_page")
    async def wiki_page_cmd(self, event: AstrMessageEvent, args: str = ""):
        parts = args.strip().split(maxsplit=1)
        if len(parts) < 2:
            yield event.plain_result("用法: /wiki_page <来源> <标题>\n来源: 萌娘|百度|维基|wiki_en")
            return
        source = _SOURCE_MAP.get(parts[0].lower())
        if not source:
            yield event.plain_result(f"未知来源「{parts[0]}」")
            return
        page = await quick_get_page(source, parts[1])
        if not page:
            yield event.plain_result(f"未找到页面: {parts[1]}")
            return
        content = page.markdown[:2000]
        if len(page.markdown) > 2000:
            content += f"\n\n...(已截断，共 {len(page.markdown)} 字符)"
        yield event.plain_result(f"📖 **{page.title}**\n来源: {page.source.value}\n\n{content}")

    # ---- LLM Tool: search_wiki ----
    @filter.llm_tool(name="search_wiki")
    async def search_wiki_tool(self, event: AstrMessageEvent,
                               keyword: str) -> MessageEventResult:
        """
        在多个百科平台搜索关键词，返回搜索结果列表。

        Args:
            keyword (string): 要搜索的关键词
        """
        result = await quick_search(keyword, limit=5)
        if result.total_count == 0:
            yield event.plain_result(f"未找到与「{keyword}」相关的百科结果。")
            return
        lines = [f"搜索「{keyword}」共找到 {result.total_count} 条结果:"]
        for source, items in result.results.items():
            for r in items:
                lines.append(f"- [{source.value}] {r.title}: {r.clean_snippet[:100]}")
        yield event.plain_result("\n".join(lines))

    # ---- LLM Tool: smart_wiki (AI 智能获取) ----
    @filter.llm_tool(name="smart_wiki")
    async def smart_wiki_tool(self, event: AstrMessageEvent,
                              title: str,
                              source: str = "维基",
                              context: str = "") -> MessageEventResult:
        """
        智能获取百科页面。自动处理多义词消歧义、403反爬等问题。
        如果遇到多义词会根据上下文自动选择最相关的义项。

        Args:
            title (string): 要查询的词条标题
            source (string): 百科来源: 萌娘、百度、维基、wiki_en。默认维基
            context (string): 查询的上下文描述，帮助在多义词时选择正确义项
        """
        wiki_source = _SOURCE_MAP.get(source.lower(), WikiSource.WIKIPEDIA_ZH)

        # 使用 AstrBot 的 LLM 作为 AI 决策者
        async def llm_call(prompt: str) -> str:
            # 通过 context 调用 AstrBot 内置的 LLM
            try:
                llm_mgr = self.context.get_llm_tool_manager()
                resp = await llm_mgr.llm_instance.text_chat(prompt)
                return resp.completion_text if resp else ""
            except Exception:
                return '{"satisfied": false, "action": "give_up", "reason": "LLM不可用"}'

        result = await smart_resolve(title, llm_call=llm_call,
                                     source=wiki_source, context=context)
        if result.success and result.page:
            content = result.page.markdown[:3000]
            if len(result.page.markdown) > 3000:
                content += f"\n\n...(共 {len(result.page.markdown)} 字符)"
            extra = f"\n[经过 {result.rounds} 轮决策]" if result.rounds > 0 else ""
            yield event.plain_result(
                f"# {result.page.title}\n来源: {result.page.source.value}{extra}\n\n{content}"
            )
        else:
            yield event.plain_result(f"获取失败: {result.error}\n行动日志: {result.actions_taken}")
