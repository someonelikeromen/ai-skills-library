---
name: wiki-crawler
description: 多平台百科爬虫与搜索技能。支持萌娘百科、百度百科、维基百科(中/英)的搜索和页面抓取。返回解析后的 Markdown 格式内容，支持图片下载嵌入。当用户需要查询百科资料、获取角色/概念/事物的百科信息、进行设定考据时使用。
---

# 百科爬虫技能 — Wiki Crawler

## 能力概述

从三大百科平台搜索和获取页面内容：
- **萌娘百科** (zh.moegirl.org.cn) — ACG / 二次元相关
- **百度百科** (baike.baidu.com) — 中文综合百科
- **维基百科** (zh/en.wikipedia.org) — 中英文维基

返回内容为 **解析后的 Markdown 格式**，可选下载图片到本地嵌入。

## 文件结构

```
.cursor/skills/wiki-crawler/
├── SKILL.md                  # 本文件 — 技能描述
├── wiki_crawler.py           # 核心爬虫模块 (Python async)
├── test_wiki_crawler.py      # 测试套件
└── astrbot_plugin/           # AstrBot 插件封装
    ├── main.py               # 插件入口 (指令 + LLM Tool)
    ├── metadata.yaml         # AstrBot 插件元数据
    └── requirements.txt      # 插件依赖
```

## 依赖

- `httpx` — 异步 HTTP 请求
- `markdownify` — HTML → Markdown 转换
- `beautifulsoup4` — HTML 解析与清理
- `loguru` — 日志

## 快速用法

### 1. 聚合搜索（所有平台并发）

```python
from wiki_crawler import quick_search

result = await quick_search("初音未来", limit=5)
for source, items in result.results.items():
    for r in items:
        print(f"[{source.value}] {r.title} — {r.clean_snippet}")
```

### 2. 获取页面内容（Markdown 格式）

```python
from wiki_crawler import quick_get_page, WikiSource

# 获取维基百科页面 → Markdown
page = await quick_get_page(WikiSource.WIKIPEDIA_ZH, "Python")
print(page.markdown)     # Markdown 格式正文
print(page.summary)      # 纯文本摘要
print(page.categories)   # 分类列表

# 获取并下载图片
page = await quick_get_page(WikiSource.WIKIPEDIA_ZH, "Python", download_images=True)
print(page.images)       # 本地图片路径列表
```

### 3. 复用连接（批量操作）

```python
from wiki_crawler import WikiSearcher, WikiSource

async with WikiSearcher() as s:
    # 搜索
    results = await s.search_all("人工智能", limit=3)

    # 单平台搜索
    moegirl = await s.search_moegirl("崩坏星穹铁道")
    baidu   = await s.search_baidu("Python")
    wiki    = await s.search_wikipedia("Artificial Intelligence", lang="en")

    # 获取页面 (Markdown + HTML)
    page = await s.get_page(WikiSource.WIKIPEDIA_ZH, "人工智能")
    page = await s.get_page(WikiSource.MOEGIRL, "初音未来", download_images=True)
```

## 返回数据结构

### SearchResult
| 字段 | 类型 | 说明 |
|------|------|------|
| `title` | str | 词条标题 |
| `snippet` | str | 匹配片段 (可能含 HTML) |
| `clean_snippet` | str | 纯文本片段 (属性) |
| `url` | str | 词条链接 |
| `source` | WikiSource | 来源平台 |

### PageContent
| 字段 | 类型 | 说明 |
|------|------|------|
| `title` | str | 页面标题 |
| `markdown` | str | **Markdown 格式正文** |
| `html` | str | 原始 HTML |
| `summary` | str | 纯文本摘要 (前 500 字) |
| `url` | str | 页面链接 |
| `categories` | list[str] | 分类 |
| `images` | list[str] | 已下载的本地图片路径 |
| `source` | WikiSource | 来源平台 |

### WikiSource 枚举
- `WikiSource.MOEGIRL` — 萌娘百科
- `WikiSource.BAIDU` — 百度百科
- `WikiSource.WIKIPEDIA_ZH` — 中文维基百科
- `WikiSource.WIKIPEDIA_EN` — 英文维基百科

## 技术细节

- **网络库**: httpx (async)，双客户端 (浏览器 UA → 百度 / API UA → MediaWiki)
- **HTML→MD**: markdownify + BeautifulSoup 预处理 (清理编辑链接、引用标记等)
- **搜索 API**: MediaWiki `action=query&list=search`
- **页面 API**: MediaWiki `action=parse` (返回完整渲染 HTML)
- **百度百科**: 无公开 API，HTML 爬虫 + 正则解析
- **图片下载**: 异步并发下载，MD5 哈希命名去重

## 测试

```bash
# 全部测试 (离线 + 在线)
python -m pytest .cursor/skills/wiki-crawler/test_wiki_crawler.py -v

# 仅离线 Mock 测试
python -m pytest .cursor/skills/wiki-crawler/test_wiki_crawler.py -v -m "not online"

# 仅在线集成测试
python -m pytest .cursor/skills/wiki-crawler/test_wiki_crawler.py -v -m online
```

## 注意事项

1. 萌娘百科有反爬限制，高频请求可能返回空结果
2. 百度百科反爬较严，偶尔 403，已做容错处理
3. 维基百科需要非浏览器 UA（已内置 API 专用 UA）
4. 图片下载默认关闭，需要时传入 `download_images=True`
5. 所有平台搜索/获取失败时静默返回空结果，不抛异常

## AstrBot 插件

已封装为标准 AstrBot 插件，位于 `astrbot_plugin/` 子目录。

### 安装方式

将 `astrbot_plugin/` 目录复制到 AstrBot 的 `data/plugins/astrbot_plugin_wiki_crawler/`，
同时将 `wiki_crawler.py` 复制到同级目录或确保其在 Python 路径中。

### 聊天指令

| 指令 | 说明 | 示例 |
|------|------|------|
| `/wiki <关键词>` | 多平台搜索百科 | `/wiki 初音未来` |
| `/wiki_page <来源> <标题>` | 获取页面 Markdown | `/wiki_page 维基 Python` |

来源可选: `萌娘` / `百度` / `维基` / `wiki_en`

### LLM Tool (AI 自动调用)

| 工具名 | 说明 | 参数 |
|--------|------|------|
| `search_wiki` | 搜索多个百科平台 | `keyword: string` |
| `get_wiki_page` | 获取页面内容 | `title: string, source: string` |

AI 对话中会自动识别需要查百科的场景并调用这些工具。

