# Agent 安装与验证指南

本指南供代用户安装与验收 `zhihu-search` 的 Agent 使用，核心原则是闭环验证且绝不泄露凭证。

## 安全边界（不可违反）

- 禁止让用户在聊天中粘贴任何密钥；Access Secret 仅由用户在本地终端通过 `uvx zhihu-search --save-token "<secret>"` 写入。
- `ZHIHU_OAUTH_TOKEN` 仅驻留服务端，模型侧只使用 `use_configured_oauth_user` 布尔开关。
- `pdf-upload`、`knowledge-upload`、`oauth-url`、`oauth-token` 仅限 CLI/Python 调用；MCP 不接收本地路径、OAuth `app_key` 或 token。

## 标准闭环

1. **检查环境与凭证**：`uvx --version`、`npx --version`、`uvx zhihu-search --check-token`（离线不扣额度；`--probe` 会消耗 1 次 `hot_list` 额度，仅在需要连通性验证时执行一次）。
2. **默认安装 Skill**：执行 `uvx zhihu-search install-skill`（或按需加 `--agent <name>` / `--project`），重载客户端后用真实中文社区研究问题验证能返回来源链接。
3. **仅在高频场景配置 MCP**：使用 `uvx zhihu-search serve --tools compact`；各客户端配置见 [`setup/README.md`](setup/README.md)。
