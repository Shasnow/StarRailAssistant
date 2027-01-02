---
name: sra-docs
description: Answers StarRailAssistant (SRA) questions using the online docs site. Use when users ask about SRA usage, tasks, CLI, server API, MCP, extensions, Docker, or troubleshooting. Do not use for editing docs.
---

# SRA Docs

Answer questions about StarRailAssistant from the deployed documentation at `https://starrailassistant.top`.
Fetch the Markdown version of the relevant page first with WebFetch; never guess product behavior.

## Fetching pages

- Chinese (source of truth): `https://starrailassistant.top/<path>.md`
- English mirror: `https://starrailassistant.top/en/<path>.md`
- Homepages: `/index.md`, `/en/index.md`
- Use `.md` URLs with no trailing slash after the file, e.g. `https://starrailassistant.top/getting-started/download.md`.
- Full document index with titles and descriptions: `https://starrailassistant.top/llms.txt`
- Version-specific behavior lives at `https://starrailassistant.top/ann/updates.md`.
- Markdown files may include YAML frontmatter and some MDX/JSX tags; read the body content and do not treat them as errors.
- If a guessed URL is empty or 404, check `llms.txt` for the exact `.md` URL, or run WebSearch with `site:starrailassistant.top <keywords>`, then fetch the best result.

## Where things live

The paths below are `<path>` values; fetch `https://starrailassistant.top/<path>.md` (or `/en/<path>.md` for English).

| Topic | Path |
| --- | --- |
| 安装、发行包、Docker 入口 | `/getting-started/download`, `/guides/docker` |
| 首次使用、界面、任务配置 | `/getting-started/getting-started` |
| 进阶功能、多账号托管、设置项（通知、云游戏、开发者选项等） | `/getting-started/advance` |
| 常见问题、故障排查 | `/getting-started/faq`, `/getting-started/trouble-shooting` |
| 命令行安装与启动方式 | `/cli/simple-usage`, `/cli/argument-and-startup`, `/cli/full-command` |
| 服务端 WebUI、鉴权、MCP | `/server/webui`, `/server/authentication`, `/server/mcp`, `/server/simple-usage` |
| HTTP 接口 | `/reference/api-reference` |
| 公开数据接口（公告、兑换码） | `/reference/public-api` |
| SRA 核心开发（Operator、窗口、模板匹配、OCR、颜色、事件、日志等） | `/reference/sracore/<page>` |
| 扩展（扫描注册、生命周期、本地化、市场、仓库与发布） | `/reference/extension/<page>` |
| 任务/扩展/命令/本地化/攻略开发 | `/tutorials/<page>` |
| 开机自启、Auto-MAS | `/guides/startup`, `/guides/auto-mas` |
| 更新公告、隐私政策 | `/ann/updates`, `/ann/privacy` |
| 功能总览、赞助、加入我们 | `/features`, `/sponsor`, `/join-us` |

## Answer rules

- Answer in the user's language and base the answer on the Chinese page.
- Quote concrete values exactly as documented (key names, commands, paths, UI labels).
- Fetch and read the `.md` version, but link users to the public HTML page, e.g.
  `[下载](https://starrailassistant.top/getting-started/download/)`.
- Separate documented facts from your own inference; if the docs do not cover the question, say so explicitly.