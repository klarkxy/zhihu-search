# Agent 安装与验证指南

这份指南给“代用户安装和验收”的 Agent 使用。默认目标是一个简单的闭环：

1. 安装 Skill；
2. 让用户在自己的终端保存凭证；
3. 用一条真实请求确认 Skill 能被发现并返回来源。

只有用户明确需要高频、常驻集成时才继续配置 MCP。CLI、DSH 和 OpenWebUI
都是特定场景入口，放在后面处理。

## 先守住安全边界

- 不要让用户在聊天中粘贴任何密钥。
- Access Secret 只保存在本机凭证文件或进程环境中。
- `ZHIHU_OAUTH_TOKEN` 只放在服务端；模型只接收
  `use_configured_oauth_user` 布尔开关。
- `pdf-upload`、`knowledge-upload`、`oauth-url`、`oauth-token` 只允许从
  CLI/Python 调用。
- MCP 不接收本机文件路径、OAuth `app_key` 或 OAuth token。

完成标准不是“命令退出码为 0”，而是目标入口真实调用成功，并且密钥没有
进入聊天、日志或客户端配置。

## 1. 安装并验证 Skill

先确认 `uvx`、`npx` 和凭证状态：

```bash
uvx --version
npx --version
uvx zhihu-search --version
uvx zhihu-search --check-token
```

找不到 `uvx` 时，引导用户安装 [uv](https://docs.astral.sh/uv/)；找不到 `npx`
时安装 [Node.js](https://nodejs.org/)。凭证缺失时，
让用户打开[知乎开放平台个人中心](https://developer.zhihu.com/profile)，并只在
自己的终端执行：

```bash
uvx zhihu-search --save-token "<Access Secret>"
uvx zhihu-search --check-token
```

`--check-token` 不发起上游请求，只显示配置状态和来源，不输出 Secret 片段或
用户凭证路径。`--probe` 是可选项：它会真实调用一次 `hot_list(limit=1)` 并消耗
一次 `hot_list` 额度，只在需要确认端到端连通且还没有成功业务调用时执行一次，
不要作为每次查询前的预检，也不要循环探测。

默认进行用户级 Skill 安装：

```bash
uvx zhihu-search install-skill
```

该命令通过 `npx skills` 安装给 Codex。其他客户端可重复使用
`--agent <名称>`；只有用户明确要求项目隔离时才加 `--project`。

安装后让目标 Agent 重新加载 Skill，再发送：

> 帮我查一下最近主流的 RAG 评测方法在中文开发者社区的讨论，返回 2 条并附来源链接。

在支持 Skill 自动触发的客户端中，验收以下结果：

- 没有生硬点名知乎也能识别这是中文社区研究需求；
- 只走一条匹配的 `search` 路由；
- 返回非空结果、标题和可检查的来源链接；
- 没有为了这次查询额外安装或启动 MCP。

如果当前会话已经暴露匹配的知乎 MCP 工具，Skill 可以直接复用；调用成功后
不要再运行一遍 CLI。

## 2. 仅在高频需求下配置 MCP

先确认用户确实需要常驻集成，并了解目标客户端的进程生命周期。普通、低频
查询停在上一节即可。

默认服务配置：

```text
command: uvx
args:    zhihu-search serve
```

| 档位 | 行为 |
|---|---|
| `search`（默认） | `search`、`ask`、`trending` |
| `research` | search 加 `research`、`research_render` |
| `compact` | search 加 `other` |
| `knowledge` | compact 加 3 个知识库工具 |
| `user` | compact 加 5 个用户数据工具 |
| `questions` | compact 加问题推荐和问题回答摘要 |
| `creator` | compact 加全文、评论和 2 个创作统计工具 |
| `office` | compact 加 4 个 PDF/PPT 工具 |
| `full` | 22 个上游业务/账号工具、2 个本地研究工具，加 `other`，共 25 个 |

从 3.x 升级、想保留旧默认行为的用户改用 `--tools compact`。

档位和工具名可用逗号组合；只写工具名时是严格 allowlist。`search` 和
`research` 同时是档位名和工具名，解析时一律按档位处理（档位包含同名
工具）。`other` 只能在当前
会话和启动允许范围内执行 `enable`、`disable`、`reset`；`search` 和
`research` 档位不含 `other`。
`ZHIHU_MCP_TOOLS` 可以设置默认值，但 `--tools` 优先。

按客户端读取具体配置：

| 客户端 | 指南 |
|---|---|
| Codex | [setup/codex.md](setup/codex.md) |
| Claude Code | [setup/claude-code.md](setup/claude-code.md) |
| OpenCode | [setup/opencode.md](setup/opencode.md) |
| HanaAgent / OpenHanako | [setup/hanako-agent.md](setup/hanako-agent.md) |

### 配置验收清单

1. 保留所有已有 MCP server，只新增或更新 `zhihu`。
2. 不把任何知乎凭证写进客户端配置。
3. 写入前后都解析 JSON 或 TOML，避免损坏用户原有配置。
4. 在目标用户上下文中检查注册结果；不要只把“已添加”的提示当成成功证据。
5. 新建或重新打开客户端任务，让工具目录重新加载。
6. 用一条真实资料查询确认 `search` 成功并返回链接。

工具数量应为：search 3 个、research 5 个、compact 4 个、knowledge 7 个、
office 8 个、user 9 个、questions 6 个、creator 8 个、full 25 个。
`sync` 是另外 11 个
（4 个核心加 7 个同步工具），不改变上面的数量。不要擅自结束用户的客户端进程。

## 发布到知乎

只有用户明确要把已有内容发到知乎时才做这一步。发布凭证和搜索 Access Secret
不是同一项，申请页是 <https://www.zhihu.com/playground/zhihu-sync>。让用户在
自己的终端保存整段授权说明，不要把 App Secret 贴进聊天：

```bash
uvx zhihu-search --save-openapi "<授权说明全文>"
uvx zhihu-search --check-openapi
```

先校验和预览，把预览给用户看。用户明确确认后才能执行
`sync-publish --confirm`。生成预览不算确认。MCP 只有在用户要常驻使用时才加
`--tools sync`。视频不支持。

## 3. DeepSeek Harness：改用独立插件

目标客户端是 DSH 时，安装
[`@klarkxy/dsh-zhihu`](https://github.com/klarkxy/dsh-plugins/tree/main/plugins/dsh-zhihu)。
本仓库不再提供 DSH 安装包。

```bash
dsh plugin --profile web add @klarkxy/dsh-zhihu
dsh plugin --profile web remove dsh-plugin-zhihu-search
```

重启目标 profile，在插件设置里填写 Access Secret（`ZHIHU_ACCESS_TOKEN`），
再做一次真实查询。不要把密钥写进 profile patch 或聊天。完整步骤见
[setup/dsh.md](setup/dsh.md)。

## 4. 直接 CLI 和 OpenWebUI

客户端不支持 Skill，或用户明确需要脚本调用时，直接运行：

```bash
uvx zhihu-search search "RAG 评测方法" --count 2
```

只有用户明确需要 HTTP OpenAPI 工具服务器时，才考虑 OpenWebUI：

```bash
uvx zhihu-search openwebui \
  --host 0.0.0.0 --port 8000 --api-key "<服务访问口令>"
```

无访问口令时只能监听 localhost 或受控私网。

## 排障与清理

| 症状 | 建议处理 |
|---|---|
| 找不到 `uvx` | 安装 uv 并重新打开终端 |
| `--probe` 失败 | 检查凭证和网络，避免循环请求 |
| MCP 工具数不对 | 检查 `--tools`、`ZHIHU_MCP_TOOLS` 后重启客户端 |
| 返回 `Code=30002` | 用 `--quota` 查看官方剩余额度，再检查接口权限 |
| OAuth 用户调用失败 | 在服务端配置 `ZHIHU_OAUTH_TOKEN` |
| PDF/PPT 长期处理中 | 稍后再查状态，不要紧密轮询 |

明确收到删除凭证的请求后，才运行：

```bash
uvx zhihu-search --clear-token
```

`uvx` 是按需运行，不需要另外卸载 Python 包。
