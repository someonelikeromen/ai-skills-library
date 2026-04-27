---
name: browser-agent
description: 基于 Playwright 的实时浏览器代理。可选后备路线，当 httpx 无法处理 JS 渲染页面或复杂反爬时使用。提供页面导航、链接点击、截图、内容提取等能力。
---

# 浏览器代理 — Browser Agent

## 能力概述

Playwright 驱动的无头浏览器代理，作为 wiki-crawler 的**可选后备路线**：
- 访问 JS 渲染的页面
- 绕过复杂反爬机制
- 截图当前页面
- 提取页面链接列表

## 依赖

- `playwright` (可选) — `pip install playwright && playwright install chromium`

**无 Playwright 时系统仍可正常工作**，走 httpx 路线。

## 用法

```python
from browser_agent import BrowserAgent

if BrowserAgent.is_available():
    async with BrowserAgent() as agent:
        result = await agent.open_url("https://baike.baidu.com/item/Python")
        print(result.markdown)
        print(result.links)

        result = await agent.click_link("编程语言")
        print(result.url)
```

## 文件结构

```
.cursor/skills/browser-agent/
├── SKILL.md              # 本文件
├── browser_agent.py      # Playwright 浏览器代理
└── test_browser_agent.py # 测试
```
