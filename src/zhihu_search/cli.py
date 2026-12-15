"""命令行入口。

用法：
    zhihu-search [flags...] [command [args...]]

Flags:
    --version, --check-token, --save-token <s>, --clear-token,
    --quota, --probe

Commands (默认: serve):
    install-skill      通过 npx skills 安装 Agent Skill
    serve              启动可配置工具目录的 stdio MCP 服务器
    openwebui          启动 OpenAPI 工具服务器
    search <query>     搜索知乎内容
    ask <query>        向知乎直答提问
    trending           查看知乎热榜
    quota              查询官方每日额度
    user-*             查询本人（或 OAuth 授权用户）的公开内容、关注与收藏
    question-*         推荐问题或读取问题回答摘要
    user-content-*     读取本人创作全文与评论
    creator-*          查询本人账号或单篇创作数据
    knowledge-*        查询知识库、上传文件、检索文档
    pdf-* / ppt-*      上传文件、创建任务、查询任务状态
    oauth-*            生成授权 URL、交换 OAuth access token

使用 ``zhihu-search <command> --help`` 查看子命令详细参数。
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import __version__, commands, credentials, formatters, openapi_credentials, research
from .research_render import ReportRejected, write_report
from .upstream.http_client import OFFICIAL_QUOTA_IDS


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="zhihu-search",
        description=(
            "知乎开放平台的统一 CLI + MCP 封装。"
            "默认启动 stdio MCP 服务器；也可通过子命令直接搜索、提问、查看热榜。"
        ),
    )
    p.add_argument(
        "--version",
        action="version",
        version=f"zhihu-search {__version__}",
    )
    p.add_argument(
        "--check-token",
        action="store_true",
        help="打印凭证来源并退出。",
    )
    p.add_argument(
        "--save-token",
        metavar="SECRET",
        help="保存 Access Secret 到默认凭证文件并退出。",
    )
    p.add_argument(
        "--clear-token",
        action="store_true",
        help="删除凭证文件并退出。",
    )
    p.add_argument(
        "--quota",
        action="store_true",
        help="查询知乎开放平台官方每日额度并退出（等同 quota）。",
    )
    p.add_argument(
        "--probe",
        action="store_true",
        help="调用 hot_list(limit=1) 一次，打印响应。用于端到端验证。",
    )
    p.add_argument(
        "--save-openapi",
        metavar="TEXT",
        help="解析并保存知乎发布授权说明（含 App Key 与 App Secret），然后退出。",
    )
    p.add_argument(
        "--save-openapi-file",
        metavar="PATH",
        help="从本地文本文件读取发布授权说明并保存，然后退出。",
    )
    p.add_argument(
        "--check-openapi",
        action="store_true",
        help="检查发布 OpenAPI 凭证是否存在。不输出 App Secret，也不发请求。",
    )
    p.add_argument(
        "--clear-openapi",
        action="store_true",
        help="删除本机保存的发布 OpenAPI 凭证。不删除官方共享文件。",
    )

    p.add_argument("--allow-paid", action="store_true", help="显式允许已确认价格的 API 扣余额；仍受每日调用上限保护。")
    p.add_argument("--daily-call-limit", type=int, help="本地北京时间每日业务请求上限，默认 1000（1-100000）。")

    # 子命令
    sub = p.add_subparsers(
        dest="command",
        metavar=(
            "{install-skill,search,ask,research,research-render,trending,user-*,question-*,"
            "creator-*,knowledge-*,quota,pdf-*,ppt-*,oauth-*,sync-*,serve,openwebui}"
        ),
    )

    # --- Skill 安装 ---
    install_skill = sub.add_parser(
        "install-skill",
        help="通过 npx skills 安装 zhihu-search Agent Skill。",
    )
    install_skill.add_argument(
        "--agent",
        action="append",
        default=None,
        metavar="NAME",
        help=(
            "目标 Agent，可重复指定；默认 codex。"
            "例如：--agent codex --agent claude-code。"
        ),
    )
    install_skill.add_argument(
        "--project",
        action="store_true",
        help="安装到当前项目；默认安装到用户级全局目录。",
    )
    install_skill.add_argument(
        "--copy",
        action="store_true",
        help="复制 Skill 文件，不使用 skills CLI 的默认链接方式。",
    )

    # --- serve（显式入口）---
    serve = sub.add_parser("serve", help="启动 stdio MCP 服务器（默认）。")
    serve.add_argument(
        "--tools",
        metavar="PROFILE_OR_LIST",
        default=None,
        help=(
            "工具开关：档位 search（默认）、research、compact、knowledge、"
            "user、questions、creator、office、full、sync，或逗号分隔的档位"
            "与工具名混写（如 knowledge,user）；也可设置 ZHIHU_MCP_TOOLS。"
        ),
    )

    # --- openwebui ---
    ow = sub.add_parser("openwebui", help="启动 Open WebUI OpenAPI 工具服务器。")
    ow.add_argument("--host", default="127.0.0.1", help="监听地址。")
    ow.add_argument("--port", type=int, default=8000, help="监听端口。")
    ow.add_argument(
        "--api-key",
        default=None,
        help="可选 API key。设置后工具接口要求 Authorization: Bearer <key>。",
    )

    def _add_sync_content_flags(parser: argparse.ArgumentParser, *, require_body: bool) -> None:
        parser.add_argument("--type", choices=["article", "question", "pin"], help="内容形态。")
        parser.add_argument("--title", default="", help="标题。")
        parser.add_argument("--body", default=None, help="正文。与 --body-file 二选一。")
        parser.add_argument("--body-file", default=None, help="从 UTF-8 文件读取正文；用 - 表示标准输入。")
        parser.add_argument("--body-format", choices=["markdown", "html"], default="markdown")
        parser.add_argument("--draft-file", default=None, help="完整草稿 JSON。")
        parser.add_argument("--id", default=None, help="已有草稿 ID。")
        parser.add_argument("--revision", type=int, default=None, help="更新已有草稿时的 revision。")
        parser.add_argument("--images-json", default=None, help="已上传图片的 JSON 数组。")
        parser.add_argument("--link-card-json", default=None, help="想法链接卡片 JSON。")
        parser.add_argument("--comment-permission", default=None)
        parser.add_argument("--creation-statement", default=None)
        parser.add_argument("--table-of-contents", action="store_true")
        parser.add_argument("--topics", action="append", default=None, help="知乎话题链接，可重复。")
        parser.add_argument("--ring", default=None, help="想法的知乎圈子链接。")
        parser.add_argument("--format", choices=["markdown", "json"], default="markdown")
        parser.set_defaults(_sync_require_body=require_body)

    sync_save = sub.add_parser("sync-save", help="保存知乎文章、提问或想法草稿。")
    _add_sync_content_flags(sync_save, require_body=True)
    sync_list = sub.add_parser("sync-list", help="列出本地同步草稿。")
    sync_list.add_argument("--offset", type=int, default=0)
    sync_list.add_argument("--format", choices=["markdown", "json"], default="markdown")
    sync_get = sub.add_parser("sync-get", help="读取一份本地同步草稿。")
    sync_get.add_argument("draft_id")
    sync_get.add_argument("--format", choices=["markdown", "json"], default="markdown")
    sync_prepare = sub.add_parser("sync-prepare", help="校验草稿并在通过时签发预览令牌。")
    _add_sync_content_flags(sync_prepare, require_body=False)
    sync_prepare.add_argument("draft_id", nargs="?", default=None)
    sync_preview = sub.add_parser("sync-preview", help="生成本地预览 HTML。")
    sync_preview.add_argument("draft_id")
    sync_preview.add_argument("--output", default=None, help="预览目录；默认写到配置目录。")
    sync_preview.add_argument("--open", action="store_true", help="尝试用系统浏览器打开预览。")
    sync_preview.add_argument("--format", choices=["markdown", "json"], default="markdown")
    sync_publish = sub.add_parser("sync-publish", help="用户确认预览后发布到知乎。")
    sync_publish.add_argument("draft_id")
    sync_publish.add_argument("--confirm", action="store_true", help="确认已经核对最新预览。")
    sync_publish.add_argument("--preview-token", required=True, help="sync-prepare 或 sync-preview 返回的令牌。")
    sync_publish.add_argument("--output", default=None, help="可选，写入 publish 请求与响应。")
    sync_publish.add_argument("--format", choices=["markdown", "json"], default="markdown")
    sync_upload = sub.add_parser("sync-upload-image", help="上传一张本地图片到知乎。")
    sync_upload.add_argument("path", help="本地图片路径。")
    sync_upload.add_argument("--scene", required=True, choices=["article", "question", "pin"])
    sync_upload.add_argument("--format", choices=["markdown", "json"], default="markdown")

    # --- search ---
    sp = sub.add_parser("search", help="搜索知乎内容。")
    sp.add_argument("query", help="搜索关键词，2-100 字符。")
    sp.add_argument(
        "--scope", choices=["zhihu", "web"], default="zhihu",
        help="搜索范围：zhihu（站内）/ web（全网）。",
    )
    sp.add_argument(
        "--count", type=int, default=10,
        help="返回条数（zhihu 上限 10，web 上限 20）。",
    )
    sp.add_argument(
        "--filter", default="",
        help="高级筛选表达式，仅 scope=web 时生效。",
    )
    sp.add_argument(
        "--search-db",
        choices=["all", "realtime", "static"],
        default="all",
        help="全网搜索索引范围，仅 scope=web 时生效。",
    )
    sp.add_argument(
        "--sort-field",
        choices=["CommentCount", "VoteUpCount", "EditTime", "CreateTime"],
        default=None,
        help="知乎站内搜索排序字段（区分大小写），仅 scope=zhihu 时生效。",
    )
    sp.add_argument(
        "--sort-order",
        choices=["asc", "desc", "none"],
        default=None,
        help="排序方向，默认 desc；none 表示只按范围过滤、保留原排序。须配合 --sort-field。",
    )
    sp.add_argument(
        "--sort-min",
        type=int,
        default=None,
        help="排序字段过滤下界（含），非负整数；时间字段用秒级 Unix 时间戳。须配合 --sort-field。",
    )
    sp.add_argument(
        "--sort-max",
        type=int,
        default=None,
        help="排序字段过滤上界（含），非负整数；时间字段用秒级 Unix 时间戳。须配合 --sort-field。",
    )
    sp.add_argument(
        "--format", choices=["markdown", "json"], default="markdown",
        help="输出格式。",
    )

    rp = sub.add_parser(
        "research",
        help="按预算检索并返回证据包。不生成报告，也不发布。",
    )
    rp.add_argument("workflow", choices=["deep", "observe", "recent"])
    rp.add_argument("question", help="研究问题，2-500 个字符。长问题请用 --angle 拆开。")
    rp.add_argument("--angle", action="append", default=[], dest="angles", help="2-100 字的检索角度，可重复，最多 4 个。")
    rp.add_argument(
        "--source",
        action="append",
        default=[],
        dest="sources",
        choices=["zhihu", "web", "knowledge"],
        help="检索来源，可重复。省略时按工作流使用默认来源。",
    )
    rp.add_argument("--count", type=int, default=5, help="每个查询的条数，1-10。")
    rp.add_argument("--max-calls", type=int, default=None, help="本次最多发送的上游调用数，1-12。不能提高每日上限。")
    rp.add_argument("--window-days", type=int, default=None, help="仅 recent 使用，默认 30，范围 1-90。")
    rp.add_argument("--as-of", type=int, default=None, help="窗口截止的 Unix 秒。省略则用系统时钟。")
    rp.add_argument("--host", action="append", default=[], dest="hosts", help="全网 host 过滤，可重复。不能写 zhihu.com。")
    rp.add_argument("--follow-questions", action="store_true", help="对搜索到的知乎问题再取一页回答摘要。")
    rp.add_argument("--no-follow-questions", action="store_true", help="不取回答摘要。observe 默认会取。")
    rp.add_argument("--knowledge-base-id", action="append", default=[], dest="knowledge_base_ids")
    rp.add_argument(
        "--recall-scope",
        action="append",
        default=[],
        dest="recall_scopes",
        choices=["personal", "subscription", "public"],
    )
    rp.add_argument("--format", choices=["markdown", "json"], default="markdown")

    rr = sub.add_parser(
        "research-render",
        help="校验宿主写的结构化结果，生成本地 Markdown、JSON 和单文件 HTML。",
    )
    rr.add_argument("evidence", help="research --format json 保存的证据包，或其中的 data 对象。")
    rr.add_argument("synthesis", help="宿主撰写的 zhihu-search.report.v1 JSON。")
    rr.add_argument("--out", required=True, help="输出目录。只写 report.md、report.json、report.html。")

    # --- ask ---
    ap = sub.add_parser("ask", help="向知乎直答提问。")
    ap.add_argument("query", help="问题内容。")
    ap.add_argument(
        "--model", choices=["fast", "thinking", "agent"], default="fast",
        help="模型档位：fast（快速）/ thinking（深度思考）/ agent（Agent）。",
    )
    ap.add_argument(
        "--format", choices=["markdown", "json"], default="markdown",
        help="输出格式。",
    )

    # --- trending ---
    tp = sub.add_parser("trending", help="查看知乎热榜。")
    tp.add_argument(
        "--limit", type=int, default=30,
        help="返回条数，上限 30。",
    )
    tp.add_argument(
        "--format", choices=["markdown", "json"], default="markdown",
        help="输出格式。",
    )

    # --- 官方每日额度 ---
    qp = sub.add_parser("quota", help="查询知乎开放平台官方每日额度。")
    qp.add_argument(
        "--api-id",
        action="append",
        default=[],
        dest="api_ids",
        choices=OFFICIAL_QUOTA_IDS,
        help="只查询指定额度项，可重复；省略则返回全部额度。",
    )
    qp.add_argument(
        "--format", choices=["markdown", "json"], default="markdown",
        help="输出格式。",
    )

    # --- 知乎用户数据 ---
    ucp = sub.add_parser("user-contents", help="获取本人（或 OAuth 授权用户）的公开创作内容。")
    ucp.add_argument(
        "--content-type",
        choices=["all", "answer", "article", "zvideo", "pin", "question"],
        default="all",
        help="内容类型。",
    )
    ucp.add_argument(
        "--offset", default="0",
        help="分页偏移；可直接使用返回的 Paging.NextOffset。",
    )
    ucp.add_argument("--limit", type=int, default=20, help="返回数量，最大 50。")
    ucp.add_argument(
        "--sort-field", choices=["like_count", "ts"], default="ts",
        help="排序字段。",
    )
    ucp.add_argument(
        "--sort-order", choices=["asc", "desc"], default="desc",
        help="排序方向。",
    )
    ucp.add_argument(
        "--oauth-token", default="",
        help=(
            "可选：已授权用户的 OAuth token；优先建议设置"
            " ZHIHU_OAUTH_TOKEN，均留空则查询本人。"
        ),
    )
    ucp.add_argument(
        "--format", choices=["markdown", "json"], default="markdown",
        help="输出格式。",
    )

    ufp = sub.add_parser("user-followees", help="获取本人（或 OAuth 授权用户）的公开关注列表。")
    ufp.add_argument(
        "--offset", default="0",
        help="分页偏移；可直接使用返回的 Paging.NextOffset。",
    )
    ufp.add_argument("--limit", type=int, default=20, help="返回数量，最大 50。")
    ufp.add_argument(
        "--oauth-token", default="",
        help="可选 OAuth token；也可设置 ZHIHU_OAUTH_TOKEN。",
    )
    ufp.add_argument(
        "--format", choices=["markdown", "json"], default="markdown",
        help="输出格式。",
    )

    ucol = sub.add_parser("user-collections", help="获取用户近期公开收藏。")
    ucol.add_argument("--limit", type=int, default=20, help="返回数量。")
    ucol.add_argument(
        "--oauth-token", default="",
        help="可选 OAuth token；也可设置 ZHIHU_OAUTH_TOKEN。",
    )
    ucol.add_argument(
        "--format", choices=["markdown", "json"], default="markdown",
        help="输出格式。",
    )

    ufl = sub.add_parser("user-favlists", help="获取用户收藏夹列表。")
    ufl.add_argument("--limit", type=int, default=20, help="返回数量。")
    ufl.add_argument(
        "--oauth-token", default="",
        help="可选 OAuth token；也可设置 ZHIHU_OAUTH_TOKEN。",
    )
    ufl.add_argument(
        "--format", choices=["markdown", "json"], default="markdown",
        help="输出格式。",
    )

    flc = sub.add_parser("favlist-contents", help="获取指定收藏夹的公开内容。")
    flc_id = flc.add_mutually_exclusive_group(required=True)
    flc_id.add_argument("--url-token", type=int, help="收藏夹 URL 标识。")
    flc_id.add_argument("--id", type=int, help="收藏夹 ID。")
    flc.add_argument(
        "--offset", default="0",
        help="分页偏移；可直接使用返回的 Paging.NextOffset。",
    )
    flc.add_argument("--limit", type=int, default=20, help="返回数量。")
    flc.add_argument(
        "--oauth-token", default="",
        help="可选 OAuth token；也可设置 ZHIHU_OAUTH_TOKEN。",
    )
    flc.add_argument(
        "--format", choices=["markdown", "json"], default="markdown",
        help="输出格式。",
    )

    # --- 问题发现与创作能力（仅当前 Access Secret）---
    qrec = sub.add_parser(
        "question-recommendations",
        help="按画像或主题推荐适合回答的知乎问题。",
    )
    qrec.add_argument(
        "--query",
        default="",
        help="主题关键词。省略时按当前账号画像推荐；空白字符串会被拒绝。",
    )
    qrec.add_argument(
        "--count",
        type=int,
        default=5,
        help="返回数量，范围 1-20，默认 5。",
    )
    qrec.add_argument(
        "--format", choices=["markdown", "json"], default="markdown",
        help="输出格式。",
    )

    qans = sub.add_parser(
        "question-answers",
        help="获取一个知乎问题下的回答摘要。",
    )
    qans.add_argument(
        "question_url",
        help=(
            "https://www.zhihu.com/question/{id} 问题链接；也接受问题下的 "
            "/question/{qid}/answer/{aid} 回答链接（自动提取所属问题并返回该问题的回答列表，不单独定位该回答）。"
        ),
    )
    qans.add_argument(
        "--offset",
        default="0",
        help="非负 Int64 偏移；使用上一页 Paging.NextOffset，不要自行累加。",
    )
    qans.add_argument("--limit", type=int, default=20, help="返回数量，范围 1-50。")
    qans.add_argument(
        "--format", choices=["markdown", "json"], default="markdown",
        help="输出格式。",
    )

    ucd = sub.add_parser(
        "user-content-detail",
        help="获取当前账号已发布创作的全文。",
    )
    ucd.add_argument(
        "content_url",
        help="本人的回答、专栏文章、想法或视频链接。",
    )
    ucd.add_argument(
        "--format", choices=["markdown", "json"], default="markdown",
        help="输出格式。",
    )

    ucm = sub.add_parser(
        "user-content-comments",
        help="获取当前账号创作内容下的评论。",
    )
    ucm.add_argument("content_url", help="本人的回答、专栏文章、想法或视频链接。")
    ucm.add_argument(
        "--offset",
        default="0",
        help="非负 Int64 偏移；使用上一页 Paging.NextOffset。",
    )
    ucm.add_argument("--limit", type=int, default=20, help="根评论数量，范围 1-50。")
    ucm.add_argument(
        "--order",
        choices=["score", "reverse", "ascending"],
        default="score",
        help="score 热度，reverse 时间倒序，ascending 时间正序。",
    )
    ucm.add_argument(
        "--format", choices=["markdown", "json"], default="markdown",
        help="输出格式。",
    )

    cas = sub.add_parser(
        "creator-account-stats",
        help="获取当前账号的创作数据。",
    )
    cas.add_argument(
        "--content-type",
        choices=["all", "answer", "article", "pin", "zvideo"],
        default="all",
        help="统计的内容类型。",
    )
    cas.add_argument(
        "--start-date",
        default="",
        help="开始日期 YYYY-MM-DD，必须与 --end-date 同时提供。",
    )
    cas.add_argument(
        "--end-date",
        default="",
        help="结束日期 YYYY-MM-DD，不得早于开始日期。",
    )
    cas.add_argument(
        "--format", choices=["markdown", "json"], default="markdown",
        help="输出格式。",
    )

    ccs = sub.add_parser(
        "creator-content-stats",
        help="获取当前账号单篇创作的数据。",
    )
    ccs.add_argument("content_url", help="本人的回答、专栏文章、想法或视频链接。")
    ccs.add_argument(
        "--start-date",
        default="",
        help="开始日期 YYYY-MM-DD，必须与 --end-date 同时提供。",
    )
    ccs.add_argument(
        "--end-date",
        default="",
        help="结束日期 YYYY-MM-DD，不得早于开始日期。",
    )
    ccs.add_argument(
        "--format", choices=["markdown", "json"], default="markdown",
        help="输出格式。",
    )

    # --- 知识库 ---
    kbl = sub.add_parser("knowledge-bases", help="获取当前用户的知识库列表。")
    kbl.add_argument(
        "--scope",
        choices=["all", "created", "subscribed"],
        default="all",
        help="知识库范围。",
    )
    kbl.add_argument(
        "--format", choices=["markdown", "json"], default="markdown",
        help="输出格式。",
    )

    kbi = sub.add_parser("knowledge-items", help="获取指定知识库的内容列表。")
    kbi.add_argument("knowledge_base_id", help="知识库 ID。")
    kbi.add_argument(
        "--cursor",
        default="",
        help="分页游标；可直接使用返回的 NextCursor。",
    )
    kbi.add_argument("--limit", type=int, default=20, help="返回数量，最大 20。")
    kbi.add_argument(
        "--format", choices=["markdown", "json"], default="markdown",
        help="输出格式。",
    )

    kbu = sub.add_parser(
        "knowledge-upload",
        help="上传本机文件到知识库并同步解析。",
    )
    kbu.add_argument(
        "file",
        help="本机文件路径（最大 100MB；支持 pdf/md/txt/office/图片等）。",
    )
    kbu.add_argument(
        "--knowledge-base-id",
        default="",
        help="目标知识库 ID；省略则使用默认知识库。",
    )
    kbu.add_argument(
        "--format", choices=["markdown", "json"], default="markdown",
        help="输出格式。",
    )

    kbs = sub.add_parser("knowledge-search", help="在知识库中检索相关文档片段。")
    kbs.add_argument("query", help="检索问题。")
    kbs.add_argument(
        "--knowledge-base-id",
        action="append",
        default=[],
        dest="knowledge_base_ids",
        metavar="ID",
        help="知识库 ID，可重复；与 --recall-scope 至少提供一类。",
    )
    kbs.add_argument(
        "--recall-scope",
        action="append",
        default=[],
        dest="recall_scopes",
        choices=["personal", "subscription", "public"],
        help="召回范围，可重复；与 --knowledge-base-id 至少提供一类。",
    )
    kbs.add_argument("--limit", type=int, default=10, help="返回文档数，最大 10。")
    kbs.add_argument(
        "--format", choices=["markdown", "json"], default="markdown",
        help="输出格式。",
    )

    # --- PDF / PPT 异步任务 ---
    pdu = sub.add_parser("pdf-upload", help="上传本机 PDF 文件并返回 file_id。")
    pdu.add_argument("file", help="本机 PDF 文件路径（最大 100MB）。")
    pdu.add_argument(
        "--format", choices=["markdown", "json"], default="markdown",
        help="输出格式。",
    )

    pdc = sub.add_parser("pdf-create", help="使用 file_id 创建 PDF 解析任务。")
    pdc.add_argument("file_id", help="pdf-upload 返回的 file_id。")
    pdc.add_argument("--idempotency-key", default="", help="可选幂等键。")
    pdc.add_argument(
        "--format", choices=["markdown", "json"], default="markdown",
        help="输出格式。",
    )

    pds = sub.add_parser("pdf-status", help="查询 PDF 解析任务状态。")
    pds.add_argument("task_id", help="PDF 解析任务 ID。")
    pds.add_argument(
        "--format", choices=["markdown", "json"], default="markdown",
        help="输出格式。",
    )

    ptc = sub.add_parser("ppt-create", help="根据知乎内容创建 PPT 生成任务。")
    ptc.add_argument("resource_url", help="知乎回答或专栏文章链接。")
    ptc.add_argument("--pages", type=int, default=12, help="生成页数，范围 6-21。")
    ptc.add_argument("--idempotency-key", default="", help="可选幂等键。")
    ptc.add_argument(
        "--format", choices=["markdown", "json"], default="markdown",
        help="输出格式。",
    )

    pts = sub.add_parser("ppt-status", help="查询 PPT 生成任务状态。")
    pts.add_argument("task_id", help="PPT 生成任务 ID。")
    pts.add_argument(
        "--format", choices=["markdown", "json"], default="markdown",
        help="输出格式。",
    )

    # --- OAuth（不依赖开放平台 Access Secret）---
    oau = sub.add_parser("oauth-url", help="生成知乎 OAuth 授权 URL。")
    oau.add_argument("app_id", help="知乎 OAuth app_id。")
    oau.add_argument("redirect_uri", help="申请时登记的回调地址。")

    oat = sub.add_parser("oauth-token", help="用 authorization_code 换取 access token。")
    oat.add_argument("app_id", help="知乎 OAuth app_id。")
    oat.add_argument("redirect_uri", help="申请时登记的回调地址。")
    oat.add_argument("code", help="回调参数 authorization_code 的值。")
    oat.add_argument(
        "--app-key",
        default=None,
        help=(
            "OAuth app_key。为避免出现在命令历史中，建议改用"
            " ZHIHU_OAUTH_APP_KEY 环境变量。"
        ),
    )

    return p


# ---------------------------------------------------------------------------
# 凭证与诊断工具（保持不变）
# ---------------------------------------------------------------------------


def _print_credentials_info(creds: credentials.Credentials) -> None:
    # This output is often captured by an Agent or CI log.  The source is
    # enough to diagnose precedence without disclosing any part of the secret
    # or the user-specific credentials path.
    print(f"OK  Access Secret 已配置（来源：{creds.source}）")


async def _probe() -> int:
    """调用一次 hot_list(limit=1) 验证全链路。"""
    creds = credentials.load()
    from .upstream.http_client import ZhihuRestClient

    client = ZhihuRestClient(creds.access_secret)
    try:
        result = await client.hot_list(limit=1)
    finally:
        await client.aclose()
    items = (result.data or {}).get("Items") or []
    if not items:
        print("(返回为空 items)")
        return 1
    item = items[0]
    print(f"\n第 1 条：{item.get('Title')}\n链接：{item.get('Url')}")
    return 0


# ---------------------------------------------------------------------------
# 输出工具
# ---------------------------------------------------------------------------

def _print_json(result: commands.CommandResult, kind: str) -> int:
    """JSON 输出：stdout 只输出 JSON，不混任何提示文本。"""
    payload: dict = {"success": result.success, "kind": kind}
    if result.success:
        payload["data"] = result.data or {}
    else:
        payload["error"] = result.error
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if result.success else 1


def _print_markdown(result: commands.CommandResult, kind: str, **fmt_kw: object) -> int:
    """Markdown 输出。"""
    if not result.success:
        print(f"[错误] {result.error}", file=sys.stderr)
        return 1

    text = ""
    if kind == "search":
        text = formatters.format_search_items(result.data, **fmt_kw)
    elif kind == "research":
        text = research.format_evidence_packet(result.data)
    elif kind == "ask":
        text = formatters.format_zhida_answer(result.data)
    elif kind == "trending":
        text = formatters.format_hot_items(result.data)
    elif kind == "quota":
        text = formatters.format_quota(result.data)
    elif kind == "user_contents":
        text = formatters.format_content_items(result.data, heading="知乎用户内容")
    elif kind == "user_followees":
        text = formatters.format_followees(result.data)
    elif kind == "user_collections":
        text = formatters.format_content_items(result.data, heading="知乎近期收藏")
    elif kind == "user_favlists":
        text = formatters.format_favlists(result.data)
    elif kind == "favlist_contents":
        text = formatters.format_content_items(result.data, heading="知乎收藏夹内容")
    elif kind == "question_recommendations":
        text = formatters.format_question_recommendations(result.data)
    elif kind == "question_answers":
        text = formatters.format_question_answers(result.data)
    elif kind == "user_content_detail":
        text = formatters.format_content_detail(result.data)
    elif kind == "user_content_comments":
        text = formatters.format_content_comments(result.data)
    elif kind == "creator_account_stats":
        text = formatters.format_creator_account_stats(result.data)
    elif kind == "creator_content_stats":
        text = formatters.format_creator_content_stats(result.data)
    elif kind == "knowledge_bases":
        text = formatters.format_knowledge_bases(result.data)
    elif kind == "knowledge_items":
        text = formatters.format_knowledge_items(result.data)
    elif kind == "knowledge_upload":
        text = formatters.format_knowledge_upload(result.data)
    elif kind == "knowledge_search":
        text = formatters.format_knowledge_search(result.data)
    elif kind == "pdf_upload":
        text = formatters.format_upload_result(result.data)
    elif kind in {"pdf_create", "pdf_status"}:
        text = formatters.format_task_status(result.data, "PDF")
    elif kind in {"ppt_create", "ppt_status"}:
        text = formatters.format_task_status(result.data, "PPT")

    if text:
        print(text)
    return 0


def _resolve_oauth_token(value: str) -> str | None:
    """Prefer an explicit token, then the non-persistent environment value."""
    return value or os.environ.get("ZHIHU_OAUTH_TOKEN") or None


# ---------------------------------------------------------------------------
# 子命令异步入口
# ---------------------------------------------------------------------------


def _follow_flag(args: argparse.Namespace) -> bool | None:
    if args.follow_questions and args.no_follow_questions:
        raise ValueError("不能同时使用 --follow-questions 和 --no-follow-questions。")
    if args.follow_questions:
        return True
    if args.no_follow_questions:
        return False
    return None


async def _run_research(args: argparse.Namespace) -> int:
    result = await commands.run_research(
        workflow=args.workflow,
        question=args.question,
        angles=args.angles or None,
        sources=args.sources or None,
        count=args.count,
        max_calls=args.max_calls,
        window_days=args.window_days,
        hosts=args.hosts or None,
        follow_questions=_follow_flag(args),
        knowledge_base_ids=args.knowledge_base_ids or None,
        recall_scopes=args.recall_scopes or None,
        as_of=args.as_of,
    )
    if args.format == "json":
        return _print_json(result, "research")
    return _print_markdown(result, "research")


def _load_json_object(path: str) -> dict:
    file = Path(path)
    if file.stat().st_size > 2_000_000:
        raise ValueError("JSON 超过 2MB，拒绝读取。")
    value = json.loads(file.read_text(encoding="utf-8"))
    if isinstance(value, dict) and set(value) >= {"success", "kind", "data"} and isinstance(value.get("data"), dict):
        return value["data"]
    if not isinstance(value, dict):
        raise ValueError(f"{path} 必须是 JSON 对象。")
    return value


def _run_research_render(args: argparse.Namespace) -> int:
    try:
        evidence = _load_json_object(args.evidence)
        synthesis = _load_json_object(args.synthesis)
        rendered = write_report(evidence, synthesis, args.out)
    except (OSError, json.JSONDecodeError, ValueError, ReportRejected) as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 1
    print(f"已写到 {rendered['directory']}")
    print("report.md、report.json、report.html")
    print("这是本地报告，没有发布到知乎。")
    return 0


async def _run_search(args: argparse.Namespace) -> int:
    result = await commands.run_search(
        query=args.query,
        scope=args.scope,
        count=args.count,
        filter=args.filter,
        search_db=args.search_db,
        sort_field=args.sort_field,
        sort_order=args.sort_order,
        sort_min=args.sort_min,
        sort_max=args.sort_max,
    )
    if args.format == "json":
        return _print_json(result, "search")
    return _print_markdown(result, "search", scope=args.scope)


async def _run_ask(args: argparse.Namespace) -> int:
    result = await commands.run_ask(query=args.query, model=args.model)
    if args.format == "json":
        return _print_json(result, "ask")
    return _print_markdown(result, "ask")


async def _run_trending(args: argparse.Namespace) -> int:
    result = await commands.run_trending(limit=args.limit)
    if args.format == "json":
        return _print_json(result, "trending")
    return _print_markdown(result, "trending")


async def _run_quota(args: argparse.Namespace) -> int:
    result = await commands.run_quota(api_ids=args.api_ids or None)
    if args.format == "json":
        return _print_json(result, "quota")
    return _print_markdown(result, "quota")


async def _show_quota() -> int:
    result = await commands.run_quota()
    return _print_markdown(result, "quota")


async def _run_user_contents(args: argparse.Namespace) -> int:
    result = await commands.run_user_contents(
        content_type=args.content_type,
        offset=args.offset,
        limit=args.limit,
        sort_field=args.sort_field,
        sort_order=args.sort_order,
        oauth_token=_resolve_oauth_token(args.oauth_token),
    )
    if args.format == "json":
        return _print_json(result, "user_contents")
    return _print_markdown(result, "user_contents")


async def _run_user_followees(args: argparse.Namespace) -> int:
    result = await commands.run_user_followees(
        offset=args.offset,
        limit=args.limit,
        oauth_token=_resolve_oauth_token(args.oauth_token),
    )
    if args.format == "json":
        return _print_json(result, "user_followees")
    return _print_markdown(result, "user_followees")


async def _run_user_collections(args: argparse.Namespace) -> int:
    result = await commands.run_user_collections(
        limit=args.limit,
        oauth_token=_resolve_oauth_token(args.oauth_token),
    )
    if args.format == "json":
        return _print_json(result, "user_collections")
    return _print_markdown(result, "user_collections")


async def _run_user_favlists(args: argparse.Namespace) -> int:
    result = await commands.run_user_favlists(
        limit=args.limit,
        oauth_token=_resolve_oauth_token(args.oauth_token),
    )
    if args.format == "json":
        return _print_json(result, "user_favlists")
    return _print_markdown(result, "user_favlists")


def _optional_theme(value: str) -> str | None:
    """空字符串表示省略主题；空白字符串留给客户端拒绝。"""
    if value == "":
        return None
    return value


def _optional_date(value: str) -> str | None:
    return value or None


async def _run_question_recommendations(args: argparse.Namespace) -> int:
    result = await commands.run_question_recommendations(
        query=_optional_theme(args.query),
        count=args.count,
    )
    if args.format == "json":
        return _print_json(result, "question_recommendations")
    return _print_markdown(result, "question_recommendations")


async def _run_question_answers(args: argparse.Namespace) -> int:
    result = await commands.run_question_answers(
        question_url=args.question_url,
        offset=args.offset,
        limit=args.limit,
    )
    if args.format == "json":
        return _print_json(result, "question_answers")
    return _print_markdown(result, "question_answers")


async def _run_user_content_detail(args: argparse.Namespace) -> int:
    result = await commands.run_user_content_detail(content_url=args.content_url)
    if args.format == "json":
        return _print_json(result, "user_content_detail")
    return _print_markdown(result, "user_content_detail")


async def _run_user_content_comments(args: argparse.Namespace) -> int:
    result = await commands.run_user_content_comments(
        content_url=args.content_url,
        offset=args.offset,
        limit=args.limit,
        order=args.order,
    )
    if args.format == "json":
        return _print_json(result, "user_content_comments")
    return _print_markdown(result, "user_content_comments")


async def _run_creator_account_stats(args: argparse.Namespace) -> int:
    result = await commands.run_creator_account_stats(
        content_type=args.content_type,
        start_date=_optional_date(args.start_date),
        end_date=_optional_date(args.end_date),
    )
    if args.format == "json":
        return _print_json(result, "creator_account_stats")
    return _print_markdown(result, "creator_account_stats")


async def _run_creator_content_stats(args: argparse.Namespace) -> int:
    result = await commands.run_creator_content_stats(
        content_url=args.content_url,
        start_date=_optional_date(args.start_date),
        end_date=_optional_date(args.end_date),
    )
    if args.format == "json":
        return _print_json(result, "creator_content_stats")
    return _print_markdown(result, "creator_content_stats")


async def _run_favlist_contents(args: argparse.Namespace) -> int:
    result = await commands.run_favlist_contents(
        favlist_url_token=args.url_token,
        favlist_id=args.id,
        offset=args.offset,
        limit=args.limit,
        oauth_token=_resolve_oauth_token(args.oauth_token),
    )
    if args.format == "json":
        return _print_json(result, "favlist_contents")
    return _print_markdown(result, "favlist_contents")


async def _run_knowledge_bases(args: argparse.Namespace) -> int:
    result = await commands.run_knowledge_bases(scope=args.scope)
    if args.format == "json":
        return _print_json(result, "knowledge_bases")
    return _print_markdown(result, "knowledge_bases")


async def _run_knowledge_items(args: argparse.Namespace) -> int:
    result = await commands.run_knowledge_items(
        knowledge_base_id=args.knowledge_base_id,
        cursor=args.cursor,
        limit=args.limit,
    )
    if args.format == "json":
        return _print_json(result, "knowledge_items")
    return _print_markdown(result, "knowledge_items")


async def _run_knowledge_upload(args: argparse.Namespace) -> int:
    result = await commands.run_knowledge_upload(
        file_path=args.file,
        knowledge_base_id=args.knowledge_base_id or None,
    )
    if args.format == "json":
        return _print_json(result, "knowledge_upload")
    return _print_markdown(result, "knowledge_upload")


async def _run_knowledge_search(args: argparse.Namespace) -> int:
    result = await commands.run_knowledge_search(
        query=args.query,
        knowledge_base_ids=args.knowledge_base_ids or None,
        recall_scopes=args.recall_scopes or None,
        limit=args.limit,
    )
    if args.format == "json":
        return _print_json(result, "knowledge_search")
    return _print_markdown(result, "knowledge_search")


async def _run_pdf_upload(args: argparse.Namespace) -> int:
    result = await commands.run_pdf_upload(file_path=args.file)
    if args.format == "json":
        return _print_json(result, "pdf_upload")
    return _print_markdown(result, "pdf_upload")


async def _run_pdf_create(args: argparse.Namespace) -> int:
    result = await commands.run_pdf_create(
        file_id=args.file_id,
        idempotency_key=args.idempotency_key or None,
    )
    if args.format == "json":
        return _print_json(result, "pdf_create")
    return _print_markdown(result, "pdf_create")


async def _run_pdf_status(args: argparse.Namespace) -> int:
    result = await commands.run_pdf_status(task_id=args.task_id)
    if args.format == "json":
        return _print_json(result, "pdf_status")
    return _print_markdown(result, "pdf_status")


async def _run_ppt_create(args: argparse.Namespace) -> int:
    result = await commands.run_ppt_create(
        resource_url=args.resource_url,
        num_pages=args.pages,
        idempotency_key=args.idempotency_key or None,
    )
    if args.format == "json":
        return _print_json(result, "ppt_create")
    return _print_markdown(result, "ppt_create")


async def _run_ppt_status(args: argparse.Namespace) -> int:
    result = await commands.run_ppt_status(task_id=args.task_id)
    if args.format == "json":
        return _print_json(result, "ppt_status")
    return _print_markdown(result, "ppt_status")


def _run_oauth_url(args: argparse.Namespace) -> int:
    from .oauth import build_authorize_url

    print(build_authorize_url(app_id=args.app_id, redirect_uri=args.redirect_uri))
    return 0


async def _run_oauth_token(args: argparse.Namespace) -> int:
    from .oauth import exchange_access_token

    app_key = args.app_key or os.environ.get("ZHIHU_OAUTH_APP_KEY")
    if not app_key:
        print(
            "FAIL  缺少 OAuth app_key；请设置 ZHIHU_OAUTH_APP_KEY"
            " 或显式传 --app-key。",
            file=sys.stderr,
        )
        return 1
    payload = await exchange_access_token(
        app_id=args.app_id,
        app_key=app_key,
        redirect_uri=args.redirect_uri,
        code=args.code,
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _run_install_skill(args: argparse.Namespace) -> int:
    """通过官方 skills CLI 安装仓库内发布的 Skill。"""
    npx = shutil.which("npx")
    if not npx:
        print(
            "FAIL  找不到 npx；请先安装 Node.js，再重新运行此命令。",
            file=sys.stderr,
        )
        return 1

    command = [
        npx,
        "--yes",
        "skills",
        "add",
        "klarkxy/zhihu-search",
        "--skill",
        "zhihu-search",
    ]
    if not args.project:
        command.append("--global")
    for agent in args.agent or ["codex"]:
        command.extend(["--agent", agent])
    if args.copy:
        command.append("--copy")
    command.append("--yes")

    scope = "当前项目的 .agents/skills" if args.project else "用户级 Skill 目录"
    print(f"正在把 zhihu-search Skill 安装到{scope}……")
    try:
        completed = subprocess.run(command, check=False)
    except OSError as exc:
        print(f"FAIL  无法启动 npx skills：{exc}", file=sys.stderr)
        return 2
    if completed.returncode != 0:
        print(
            f"FAIL  npx skills 安装失败（退出码 {completed.returncode}）。",
            file=sys.stderr,
        )
        # Windows 批处理可能把 npm 的负退出状态表现为超大无符号整数；
        # 对外保持本 CLI 的稳定错误码，同时保留上面的原始状态用于诊断。
        return 2

    print("OK  Skill 已安装；请重新打开 Agent 任务以加载它。")
    return 0


def _load_sync_draft(args: argparse.Namespace) -> dict | None:
    if getattr(args, "draft_file", None):
        try:
            payload = json.loads(Path(args.draft_file).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"无法读取草稿文件：{exc}") from exc
        if not isinstance(payload, dict):
            raise RuntimeError("草稿文件必须是 JSON 对象。")
        return payload
    has_inline = bool(getattr(args, "type", None) or args.body or args.body_file)
    if not has_inline:
        return None
    body = args.body
    if args.body_file:
        if args.body_file == "-":
            body = sys.stdin.read()
        else:
            try:
                body = Path(args.body_file).read_text(encoding="utf-8")
            except OSError as exc:
                raise RuntimeError(f"无法读取正文文件：{exc}") from exc
    draft: dict = {
        "type": args.type,
        "title": args.title or "",
        "body": body or "",
        "format": args.body_format,
    }
    if args.images_json:
        draft["images"] = json.loads(args.images_json)
    if args.link_card_json:
        draft["link_card"] = json.loads(args.link_card_json)
    settings: dict = {}
    if args.comment_permission:
        settings["comment_permission"] = args.comment_permission
    if args.creation_statement:
        settings["creation_statement"] = args.creation_statement
    if args.table_of_contents:
        settings["table_of_contents_enabled"] = True
    if args.topics:
        settings["topics"] = args.topics
    if args.ring:
        settings["ring"] = args.ring
    if settings:
        draft["settings"] = settings
    return draft


def _print_sync(result: commands.CommandResult, kind: str, output_format: str) -> int:
    if output_format == "json":
        return _print_json(result, kind)
    if not result.success:
        print(f"[错误] {result.error}", file=sys.stderr)
        return 1
    print(_format_sync_markdown(kind, result.data or {}))
    return 0


def _format_sync_markdown(kind: str, data: dict) -> str:
    if kind == "sync_prepare" or kind == "sync_preview":
        prepared = data.get("prepared") or {}
        counts = prepared.get("counts") or {}
        lines = [
            f"草稿 {data.get('record', {}).get('id')} 修订 {data.get('record', {}).get('revision')}",
            f"可以发布：{'是' if prepared.get('can_publish') else '否'}",
            f"标题 {counts.get('title_chars', 0)} 字，正文 {counts.get('body_chars', 0)} 字",
        ]
        if data.get("preview_token"):
            lines.append(f"预览令牌：{data['preview_token']}")
        if data.get("preview_path"):
            lines.append(f"预览文件：{data['preview_path']}")
        for issue in prepared.get("issues") or []:
            lines.append(f"- [{issue.get('severity')}] {issue.get('code')}：{issue.get('message')}")
        if prepared.get("html"):
            lines.extend(["", prepared["html"]])
        return "\n".join(lines)
    if kind == "sync_publish":
        published = data.get("published") or {}
        return (
            f"已发布{published.get('type') or ''}：{published.get('url')}\n"
            f"content_token：{published.get('content_token')}"
        )
    if kind == "sync_upload_image":
        lines = [f"图片：{data.get('url')}", f"media_id：{data.get('media_id')}"]
        for warning in data.get("warnings") or []:
            lines.append(f"注意：{warning}")
        return "\n".join(lines)
    return json.dumps(data, ensure_ascii=False, indent=2)


def _sync_error_result(exc: Exception) -> commands.CommandResult:
    return commands.CommandResult(success=False, error=str(exc))


def _dispatch_sync(args: argparse.Namespace) -> int:
    from .sync import service

    output_format = getattr(args, "format", "markdown")
    try:
        if args.command == "sync-list":
            data = service.list_drafts(args.offset)
            return _print_sync(commands.CommandResult(success=True, data=data), "sync_list", output_format)
        if args.command == "sync-get":
            data = service.get_draft(args.draft_id)
            return _print_sync(commands.CommandResult(success=True, data=data), "sync_get", output_format)
        if args.command == "sync-save":
            draft = _load_sync_draft(args)
            if draft is None:
                raise service.SyncServiceError("bad-request", "请用 --draft-file 或 --type 与正文提供草稿。")
            data = service.save_draft(draft, draft_id=args.id, expected_revision=args.revision)
            return _print_sync(commands.CommandResult(success=True, data=data), "sync_save", output_format)
        if args.command == "sync-prepare":
            draft = _load_sync_draft(args)
            draft_id = args.draft_id or args.id
            if draft is None and not draft_id:
                raise service.SyncServiceError("bad-request", "请提供草稿 ID，或用 --type 与正文创建草稿。")
            data = service.prepare_saved(draft_id, draft, expected_revision=args.revision)
            return _print_sync(commands.CommandResult(success=True, data=data), "sync_prepare", output_format)
        if args.command == "sync-preview":
            data = service.preview_draft(
                args.draft_id,
                output_dir=Path(args.output) if args.output else None,
                open_browser=args.open,
            )
            return _print_sync(commands.CommandResult(success=True, data=data), "sync_preview", output_format)
        if args.command == "sync-publish":
            data = asyncio.run(
                service.publish_draft(
                    args.draft_id,
                    confirmed=args.confirm,
                    preview_token=args.preview_token,
                    output_dir=Path(args.output) if args.output else None,
                )
            )
            return _print_sync(commands.CommandResult(success=True, data=data), "sync_publish", output_format)
        if args.command == "sync-upload-image":
            raw = Path(args.path).read_bytes()
            data = asyncio.run(
                service.upload_image(
                    file_name=Path(args.path).name,
                    content_base64=base64.b64encode(raw).decode("ascii"),
                    scene=args.scene,
                )
            )
            return _print_sync(commands.CommandResult(success=True, data=data), "sync_upload_image", output_format)
    except service.SyncServiceError as exc:
        return _print_sync(_sync_error_result(exc), args.command.replace("-", "_"), output_format)
    except RuntimeError as exc:
        return _print_sync(_sync_error_result(exc), args.command.replace("-", "_"), output_format)
    return 2


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    if args.allow_paid:
        os.environ["ZHIHU_ALLOW_PAID"] = "true"
    if args.daily_call_limit is not None:
        if not 1 <= args.daily_call_limit <= 100000:
            print("FAIL  daily-call-limit 必须为 1-100000 的整数", file=sys.stderr)
            return 1
        os.environ["ZHIHU_DAILY_CALL_LIMIT"] = str(args.daily_call_limit)

    # --- flags（优先处理，与旧版行为一致） ---
    if args.save_token:
        path = credentials.save(args.save_token)
        print(f"OK  已保存到 {path}")
        return 0

    if args.clear_token:
        if credentials.clear():
            print("OK  凭证文件已删除")
        else:
            print("OK  凭证文件本来就不存在")
        return 0

    if args.check_token:
        try:
            creds = credentials.load()
        except credentials.CredentialsError as e:
            print(f"FAIL  {e}", file=sys.stderr)
            return 1
        _print_credentials_info(creds)
        return 0

    if args.save_openapi and args.save_openapi_file:
        print("FAIL  --save-openapi 与 --save-openapi-file 只能使用一个", file=sys.stderr)
        return 2
    if args.save_openapi or args.save_openapi_file:
        try:
            if args.save_openapi_file:
                text = Path(args.save_openapi_file).read_text(encoding="utf-8")
            else:
                text = args.save_openapi
            openapi_credentials.save_authorization(text)
        except (OSError, openapi_credentials.OpenApiCredentialsError) as exc:
            print(f"FAIL  {exc}", file=sys.stderr)
            return 1
        print("OK  已保存知乎发布凭证（未显示 App Secret）")
        return 0

    if args.clear_openapi:
        if openapi_credentials.clear():
            print("OK  已删除本地发布凭证")
        else:
            print("OK  本地发布凭证本来就不存在")
        print("共享凭证文件未改动。")
        return 0

    if args.check_openapi:
        status = openapi_credentials.describe()
        if not status["configured"]:
            print(f"FAIL  {status['detail']}", file=sys.stderr)
            return 1
        print(f"OK  发布凭证已配置（来源：{status['source']}，App Key：{status['app_key']}）")
        return 0

    if args.quota:
        try:
            return asyncio.run(_show_quota())
        except credentials.CredentialsError as e:
            print(f"FAIL  {e}", file=sys.stderr)
            return 1

    if args.probe:
        try:
            return asyncio.run(_probe())
        except credentials.CredentialsError as e:
            print(f"FAIL  {e}", file=sys.stderr)
            return 1
        except Exception as e:
            print(f"FAIL  探测失败：{e}", file=sys.stderr)
            return 2

    # --- 子命令（未指定则默认 serve） ---
    if args.command is None or args.command == "serve":
        from .server import main as server_main

        try:
            server_main(tool_selection=getattr(args, "tools", None))
        except ValueError as e:
            print(f"FAIL  MCP 工具配置错误：{e}", file=sys.stderr)
            return 2
        return 0

    if args.command == "openwebui":
        from .openwebui import main as openwebui_main

        openwebui_main(host=args.host, port=args.port, api_key=args.api_key)
        return 0

    if args.command == "install-skill":
        return _run_install_skill(args)

    try:
        if args.command and args.command.startswith("sync-"):
            return _dispatch_sync(args)
        if args.command == "oauth-url":
            return _run_oauth_url(args)
        if args.command == "oauth-token":
            return asyncio.run(_run_oauth_token(args))
        if args.command == "search":
            return asyncio.run(_run_search(args))
        if args.command == "research":
            return asyncio.run(_run_research(args))
        if args.command == "research-render":
            return _run_research_render(args)
        if args.command == "ask":
            return asyncio.run(_run_ask(args))
        if args.command == "trending":
            return asyncio.run(_run_trending(args))
        if args.command == "quota":
            return asyncio.run(_run_quota(args))
        if args.command == "user-contents":
            return asyncio.run(_run_user_contents(args))
        if args.command == "user-followees":
            return asyncio.run(_run_user_followees(args))
        if args.command == "user-collections":
            return asyncio.run(_run_user_collections(args))
        if args.command == "user-favlists":
            return asyncio.run(_run_user_favlists(args))
        if args.command == "favlist-contents":
            return asyncio.run(_run_favlist_contents(args))
        if args.command == "question-recommendations":
            return asyncio.run(_run_question_recommendations(args))
        if args.command == "question-answers":
            return asyncio.run(_run_question_answers(args))
        if args.command == "user-content-detail":
            return asyncio.run(_run_user_content_detail(args))
        if args.command == "user-content-comments":
            return asyncio.run(_run_user_content_comments(args))
        if args.command == "creator-account-stats":
            return asyncio.run(_run_creator_account_stats(args))
        if args.command == "creator-content-stats":
            return asyncio.run(_run_creator_content_stats(args))
        if args.command == "knowledge-bases":
            return asyncio.run(_run_knowledge_bases(args))
        if args.command == "knowledge-items":
            return asyncio.run(_run_knowledge_items(args))
        if args.command == "knowledge-upload":
            return asyncio.run(_run_knowledge_upload(args))
        if args.command == "knowledge-search":
            return asyncio.run(_run_knowledge_search(args))
        if args.command == "pdf-upload":
            return asyncio.run(_run_pdf_upload(args))
        if args.command == "pdf-create":
            return asyncio.run(_run_pdf_create(args))
        if args.command == "pdf-status":
            return asyncio.run(_run_pdf_status(args))
        if args.command == "ppt-create":
            return asyncio.run(_run_ppt_create(args))
        if args.command == "ppt-status":
            return asyncio.run(_run_ppt_status(args))
    except credentials.CredentialsError as e:
        print(f"FAIL  凭证错误：{e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"FAIL  命令执行失败：{e}", file=sys.stderr)
        return 2

    # 不应到达这里
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
