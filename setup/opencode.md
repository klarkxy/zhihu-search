# OpenCode 配置

先看[通用安装说明](README.md)。如果当前 OpenCode 环境支持 Skill，优先安装
Skill；下面的 MCP 配置只适合高频、持续调用。

## 可选：配置 MCP

在 `~/.config/opencode/opencode.json`（或 `opencode.jsonc`）的 `mcp` 中加入：

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "zhihu": {
      "type": "local",
      "command": ["uvx", "zhihu-search", "serve"],
      "enabled": true
    }
  }
}
```

保留原有配置，不要把 Access Secret 或 OAuth token 写进文件。默认
`search` 档位只有 3 个搜索工具；需要在会话内展开低频工具选 `compact`，
知识库选 `knowledge`，用户数据选 `user`，问题发现选
`questions`，创作能力选 `creator`，PDF/PPT 选 `office`，
全部 25 个 MCP 工具选 `full`。确认后发布到知乎用 `sync`，它不会进入
`compact`，`other` 也不会展开它。详细语义见
[MCP 高频集成](README.md#2-mcp高频集成)。

## 重启与验证

关闭并重新打开 OpenCode，然后发送：

> 用 zhihu 搜索知乎上的“RAG 评测方法”，返回 3 条结果并附链接。

工具未出现或调用失败时，查看[通用排障](README.md#维护与排障)。
