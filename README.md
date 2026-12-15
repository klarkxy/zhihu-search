# zhihu-search

知乎开放平台的开源 Python 客户端，提供 **Agent Skill**、**CLI**、**MCP Server** 与 **OpenAPI** 四种入口，支持知乎与全网搜索、知乎直答、热榜、额度查询、问题发现、创作与知识库能力。

> **DeepSeek Harness (DSH) 用户**：本仓库不再内置 DSH 插件，请改用独立维护的 [`@klarkxy/dsh-zhihu`](https://github.com/klarkxy/dsh-plugins/tree/main/plugins/dsh-zhihu)（安装说明见 [`setup/dsh.md`](setup/dsh.md)）。

## 核心特性

- **Skill 优先（按需调用，无常驻进程）**：提供标准 `skills/zhihu-search/`，自动按需选择搜索、直答或热榜，已有匹配 MCP 工具时直接复用不重复查询。
- **轻量 MCP Server**：默认 `search` 档位仅暴露 `search`、`ask`、`trending` 3 个搜索工具，避免上下文膨胀；按需可切换 `--tools` 能力档位：`research`、`compact`、`knowledge`、`user`、`questions`、`creator`、`office`、`full` 与独立发布档位 `sync`（`full` 不含 `sync_*`，`other` 亦不展开同步工具）。
- **完整 CLI & Python 接口**：支持本地安全保存 Access Secret、离线检查配置（`--check-token`）与端到端连通探测（`--probe`）。
- **本地额度与安全边界**：Access Secret 仅存本机凭证文件或环境变量；本地文件上传与 OAuth 换票仅限 CLI/Python，不通过 MCP 暴露。

## 快速开始

### 1. 安装 Skill（推荐）

需要 [uv](https://docs.astral.sh/uv/getting-started/installation/) 与 [Node.js](https://nodejs.org/)：

```bash
uvx zhihu-search install-skill
```

按客户端或项目范围安装：

```bash
uvx zhihu-search install-skill --agent codex --agent claude-code
uvx zhihu-search install-skill --project
```

### 2. 配置知乎 Access Secret

在[知乎开放平台个人中心](https://developer.zhihu.com/profile)创建 Access Secret，在本地终端保存并校验（切勿粘贴到聊天或仓库）：

```bash
uvx zhihu-search --save-token "<你的 Access Secret>"
uvx zhihu-search --check-token
```

### 3. 配置 MCP（仅高频调用时需要）

```text
command: uvx
args:    zhihu-search serve
```

可选 `--tools` 能力档位：`search`（默认）、`research`、`compact`、`knowledge`、`user`、`questions`、`creator`、`office`、`full`，以及独立的 `sync` 发布档位（`search` 与 `research` 不含会话内展开开关 `other`；`full` 与 `other` 均不包含 `sync_*` 工具，完整档位说明见 [`setup/README.md`](setup/README.md)）。3.x 及更早版本默认是 `compact`，想保留旧行为时显式写 `--tools compact`。

各客户端详细安装与验收指南见 [`setup/README.md`](setup/README.md)（面向代为配置的 Agent 见 [`AGENT_SETUP.md`](AGENT_SETUP.md)）。完整接口覆盖列表见 [`docs/API_COVERAGE.md`](docs/API_COVERAGE.md)。

## 开发与测试

要求 Python `>= 3.10`：

```bash
uv sync --extra dev
uv run pytest
```

## License

见 [LICENSE](LICENSE)。
