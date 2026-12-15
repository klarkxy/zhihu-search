# Agent 安装与验证指南

本指南供代用户安装与验收 `zhihu-search` 的 Agent 使用，核心原则是闭环验证且绝不泄露凭证。

> **DeepSeek Harness (DSH) 用户**：本仓库不再提供 DSH 插件，请引导用户前往 [`@klarkxy/dsh-zhihu`](https://github.com/klarkxy/dsh-plugins/tree/main/plugins/dsh-zhihu)（详见 [`setup/dsh.md`](setup/dsh.md)）。

## 安全边界（不可违反）

- 禁止让用户在聊天中粘贴任何密钥；Access Secret 仅由用户在本地终端通过 `uvx zhihu-search --save-token "<secret>"` 写入。
- `ZHIHU_OAUTH_TOKEN` 仅驻留服务端，模型侧只使用 `use_configured_oauth_user` 布尔开关。
- `pdf-upload`、`knowledge-upload`、`oauth-url`、`oauth-token` 仅限 CLI/Python 调用；MCP 不接收本地路径、OAuth `app_key` 或 token。

## 标准闭环

1. **检查环境与凭证**：`uvx --version`、`npx --version`、`uvx zhihu-search --check-token`（离线不扣额度；`--probe` 会消耗 1 次 `hot_list` 额度，仅在需要连通性验证时执行一次）。
2. **默认安装 Skill**：执行 `uvx zhihu-search install-skill`（或按需加 `--agent <name>` / `--project`），重载客户端后用真实中文社区研究问题验证能返回来源链接。
3. **仅在高频场景配置 MCP**：使用 `uvx zhihu-search serve`（默认 `search` 档位只有 `search`、`ask`、`trending` 3 个工具；按需可选能力档位：`research`、`compact`、`knowledge`、`user`、`questions`、`creator`、`office`、`full`，以及独立同步发布档位 `sync`；`search` 与 `research` 档位不含 `other`，`full` 与 `other` 均不含 `sync_*` 工具；从 3.x 升级、想保留旧默认行为时改用 `--tools compact`）；各客户端配置见 [`setup/README.md`](setup/README.md)。

## 错误目录与排障

| 现象 / 报错文本 | 原因 | 可执行修复 |
| --- | --- | --- |
| `Token 已过期或无效`（HTTP 401/403 或业务码 20001） | Access Secret 过期、错误，或被失效的环境变量覆盖 | 让用户在本地终端运行 `uvx zhihu-search --save-token "<新密钥>"`；注意环境变量 `ZHIHU_ACCESS_SECRET` 优先于凭证文件（若已设旧环境变量须先更新或取消），再用 `uvx zhihu-search --probe` 验证上游连通 |
| 触发限流（30001 / 429）或 `Code=30002` | 超过速率限制、每日额度不足或接口未开通权限 | 检查每日额度并稍后重试；确认开放平台应用已开通对应接口权限 |
| `ZHIHU_OAUTH_TOKEN 未配置` 或 OAuth 换票失败 | 服务端未配置或已过期的用户 OAuth 令牌 | 让用户在本地 CLI 运行 `oauth-url` / `oauth-token` 获取新令牌（命令仅向标准输出打印 JSON，不会自动写入环境）；由用户在 MCP 服务端进程环境中自行设置 `ZHIHU_OAUTH_TOKEN`，切勿将输出粘贴到对话 |
| `pdf-status` / `ppt-status` 返回 `pending`、`running` 或 `failed` | PDF/PPT 解析与生成均为单次显式状态查询，不自动紧密轮询 | `pending` / `running` 时按明确间隔再次单次查询；返回 `failed`（失败）立即停止，不再继续轮询（通用环境与凭证排障见 [`setup/README.md`](setup/README.md)） |
