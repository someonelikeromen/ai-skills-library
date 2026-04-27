# AI Skills Library

AI 技能插件库 — 可供 AstrBot / Cursor / 其他 AI 助手使用的工具技能集合。

## 目录结构

```
AstrBot/                     # AstrBot 插件
└── search-wiki/             # 百科搜索技能
    ├── wiki_crawler.py      # 核心爬虫 (萌娘/百度/维基)
    ├── smart_resolver.py    # AI Agent Loop 智能解析
    ├── astrbot_plugin/      # AstrBot 插件封装
    │   ├── main.py
    │   ├── metadata.yaml
    │   └── requirements.txt
    ├── browser-agent/       # Playwright 浏览器代理 (可选)
    │   └── browser_agent.py
    ├── test_wiki_crawler.py
    ├── test_smart.py
    └── SKILL.md
```

## 技能列表

### 🔍 search-wiki — 百科智能搜索

多平台百科搜索与内容获取，支持 AI 自主消歧义。

- **平台**: 萌娘百科 / 百度百科 / 维基百科 (中/英)
- **输出**: Markdown 格式
- **特性**: 
  - AI Agent Loop — 自动处理多义词/消歧义
  - 双路线 — httpx (轻量) + Playwright (可选后备)
  - 结构化错误返回 (403/404/消歧义/空页面)

详见 [search-wiki/SKILL.md](AstrBot/search-wiki/SKILL.md)

## 安装 (AstrBot)

```bash
# 将 astrbot_plugin 目录复制到 AstrBot 的插件目录
cp -r AstrBot/search-wiki/astrbot_plugin data/plugins/astrbot_plugin_wiki_crawler

# 同时复制核心模块
cp AstrBot/search-wiki/wiki_crawler.py data/plugins/astrbot_plugin_wiki_crawler/
cp AstrBot/search-wiki/smart_resolver.py data/plugins/astrbot_plugin_wiki_crawler/

# 安装依赖
pip install httpx markdownify beautifulsoup4 loguru
```

## License

MIT
