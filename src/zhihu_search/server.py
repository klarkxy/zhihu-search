"""FastMCP 服务器：暴露知乎搜索、用户数据与异步任务工具。

工具映射：
    search   → 知乎搜索 (scope=zhihu) 或 全网搜索 (scope=web)
    ask      → 直答（OpenAI 兼容 chat completions）
    trending → 热榜
    quota    → 知乎开放平台官方每日额度
    user_*   → 本人（或 OAuth 授权用户）的公开内容、关注与收藏
    question_* → 适合回答的问题推荐，以及问题下的回答摘要
    creator_* / user_content_* → 本人全文、评论与创作统计
    knowledge_* → 知识库列表、内容与检索（上传留在本机 CLI）
    pdf_*    → PDF 解析任务创建/查询（上传留在本机 CLI）
    ppt_*    → PPT 生成任务创建/查询
    other    → 按当前会话展开、收起或重置上述低频工具

本模块只做「MCP 协议适配」一件事；业务逻辑在 commands.py，格式化在 formatters.py。
"""

from __future__ import annotations

import asyncio
import os
from typing import Annotated, Any, Literal

from fastmcp import Context, FastMCP
from fastmcp.tools import ToolResult
from mcp.types import ToolAnnotations
from pydantic import Field

from . import commands, credentials, formatters, research
from .research_render import ReportRejected, render_report
from .upstream.http_client import ZhihuRestClient


MCP_INSTRUCTIONS = (
    "Zhihu Open Platform tools. The default set is search (Zhihu site or web), "
    "ask (Zhida AI-generated answers), and trending (current Zhihu hot list). "
    "Low-frequency tools for authorized user data, questions, creator statistics, "
    "knowledge bases, PDF/PPT tasks, and the research workflow are not listed under "
    "the default profile: they need a wider --tools profile at server startup, or, "
    "when the other tool is available, other(action='enable') within the session. "
    "research returns an evidence packet; research_render checks a host-written "
    "structure and builds a local report. "
    "知乎开放平台工具。默认工具集为 search 搜索知乎站内或全网、ask 调用知乎直答生成回答、"
    "trending 获取知乎热榜。用户数据、问题、创作统计、知识库、PDF/PPT 与研究等低频工具"
    "不在默认档位中：需要在启动服务时选择更宽的 --tools 档位，或者在 other 工具可用时"
    "通过 other(action='enable') 按会话展开。"
    "research 返回证据包，research_render 校验宿主写出的结构并生成本地报告。"
)

CORE_READ_ONLY_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    openWorldHint=True,
)

SEARCH_TOOL_DESCRIPTION = (
    "搜索知乎站内或全网内容。scope='zhihu' 走知乎站内搜索（count 1-10）；"
    "scope='web' 走全网搜索（count 1-20），可选 filter 表达式，但 filter 不能限定 zhihu.com。"
    "站内搜索可用 sort_field 配合 sort_order、sort_min、sort_max 按赞同数、评论数或时间"
    "排序与过滤（sort_order 为 none 时只过滤）；scope='web' 不支持排序参数。"
    "返回标题、链接、作者、赞同数和摘要等结构化结果。"
)

ASK_TOOL_DESCRIPTION = (
    "调用知乎直答生成回答。结果由 AI 综合生成，不是原始社区帖子。"
    "model='fast' 响应最快；'thinking' 推理更深；'agent' 会自行搜索或调用工具，耗时较长。"
    "模型可用性取决于账号授权。"
)

TRENDING_TOOL_DESCRIPTION = (
    "获取当前知乎热榜，返回标题、链接、缩略图与摘要列表（limit 最大 30）。"
)


mcp = FastMCP("zhihu-search", instructions=MCP_INSTRUCTIONS)

# 单例客户端；进程内只创建一次。
_client: ZhihuRestClient | None = None

SEARCH_MCP_TOOL_NAMES = frozenset({"search", "ask", "trending"})
CORE_MCP_TOOL_NAMES = frozenset(SEARCH_MCP_TOOL_NAMES | {"other"})
USER_MCP_TOOL_NAMES = frozenset(
    {
        "user_contents",
        "user_followees",
        "user_collections",
        "user_favlists",
        "favlist_contents",
    }
)
QUESTION_MCP_TOOL_NAMES = frozenset(
    {
        "question_recommendations",
        "question_answers",
    }
)
CREATOR_MCP_TOOL_NAMES = frozenset(
    {
        "user_content_detail",
        "user_content_comments",
        "creator_account_stats",
        "creator_content_stats",
    }
)
KNOWLEDGE_MCP_TOOL_NAMES = frozenset(
    {
        "knowledge_bases",
        "knowledge_items",
        "knowledge_search",
    }
)
OFFICE_MCP_TOOL_NAMES = frozenset(
    {
        "pdf_create",
        "pdf_status",
        "ppt_create",
        "ppt_status",
    }
)
ACCOUNT_MCP_TOOL_NAMES = frozenset({"quota"})
RESEARCH_MCP_TOOL_NAMES = frozenset({"research", "research_render"})
OPTIONAL_MCP_TOOL_NAMES = (
    USER_MCP_TOOL_NAMES
    | QUESTION_MCP_TOOL_NAMES
    | CREATOR_MCP_TOOL_NAMES
    | KNOWLEDGE_MCP_TOOL_NAMES
    | OFFICE_MCP_TOOL_NAMES
    | ACCOUNT_MCP_TOOL_NAMES
    | RESEARCH_MCP_TOOL_NAMES
)
SYNC_MCP_TOOL_NAMES = frozenset(
    {
        "sync_save",
        "sync_list",
        "sync_get",
        "sync_prepare",
        "sync_preview",
        "sync_publish",
        "sync_upload_image",
    }
)
ALL_MCP_TOOL_NAMES = CORE_MCP_TOOL_NAMES | OPTIONAL_MCP_TOOL_NAMES
KNOWN_MCP_TOOL_NAMES = ALL_MCP_TOOL_NAMES | SYNC_MCP_TOOL_NAMES
MCP_TOOL_PROFILES = {
    # ``search`` 既是档位名也是工具名；解析时一律按档位展开。
    # 档位包含同名工具本身，因此不会遮蔽任何工具。
    "search": SEARCH_MCP_TOOL_NAMES,
    # ``research`` 同理：档位 = 搜索三件套 + 两个研究工具。
    "research": SEARCH_MCP_TOOL_NAMES | RESEARCH_MCP_TOOL_NAMES,
    "compact": CORE_MCP_TOOL_NAMES,
    "knowledge": CORE_MCP_TOOL_NAMES | KNOWLEDGE_MCP_TOOL_NAMES,
    "user": CORE_MCP_TOOL_NAMES | USER_MCP_TOOL_NAMES,
    "questions": CORE_MCP_TOOL_NAMES | QUESTION_MCP_TOOL_NAMES,
    "creator": CORE_MCP_TOOL_NAMES | CREATOR_MCP_TOOL_NAMES,
    "office": CORE_MCP_TOOL_NAMES | OFFICE_MCP_TOOL_NAMES,
    "full": ALL_MCP_TOOL_NAMES,
    "sync": CORE_MCP_TOOL_NAMES | SYNC_MCP_TOOL_NAMES,
}
_session_expandable_tool_names = OPTIONAL_MCP_TOOL_NAMES

PaginationOffset = (
    Annotated[int, Field(ge=0)]
    | Annotated[str, Field(min_length=1)]
)


def _effective_mcp_tool_selection(selection: str | None) -> str:
    return (
        selection
        if selection is not None
        else os.environ.get("ZHIHU_MCP_TOOLS", "search")
    )


def _parse_mcp_tool_selection(value: str) -> tuple[frozenset[str], bool]:
    """Expand a comma-separated mix of profile names and tool names.

    Returns the resolved allowlist plus whether ``other`` may reveal every
    optional tool. Only a profile that ships ``other`` (``compact`` and wider)
    grants that. ``search`` and ``research`` do not, so ``search,other,pdf_status``
    stays a strict allowlist as it was in 3.x, when ``search`` was only a tool.
    """
    parts = [part.strip() for part in value.strip().lower().split(",") if part.strip()]
    if not parts:
        raise ValueError("MCP 工具选择不能为空")

    names: set[str] = set()
    unknown: set[str] = set()
    other_reveals_all = False
    for part in parts:
        profile = MCP_TOOL_PROFILES.get(part)
        if profile is not None:
            names |= profile
            other_reveals_all = other_reveals_all or "other" in profile
        elif part in KNOWN_MCP_TOOL_NAMES:
            names.add(part)
        else:
            unknown.add(part)

    if unknown:
        raise ValueError(
            f"未知 MCP 工具或档位：{', '.join(sorted(unknown))}；"
            f"可用档位：{', '.join(sorted(MCP_TOOL_PROFILES))}；"
            f"可用工具：{', '.join(sorted(KNOWN_MCP_TOOL_NAMES.difference(MCP_TOOL_PROFILES)))}"
        )
    return frozenset(names), other_reveals_all


def resolve_mcp_tool_names(selection: str | None = None) -> frozenset[str]:
    """Resolve profile names, tool names, or any comma-separated mix of both.

    An explicit CLI selection wins over ``ZHIHU_MCP_TOOLS``. The search
    profile is the safe default because it keeps MCP discovery down to the
    three read-only search tools.
    """
    return _parse_mcp_tool_selection(_effective_mcp_tool_selection(selection))[0]


def configure_mcp_tools(selection: str | None = None) -> frozenset[str]:
    """Apply one process-wide MCP tool allowlist before the server starts."""
    global _session_expandable_tool_names

    names, other_reveals_all = _parse_mcp_tool_selection(
        _effective_mcp_tool_selection(selection)
    )
    _session_expandable_tool_names = (
        OPTIONAL_MCP_TOOL_NAMES if other_reveals_all else names & OPTIONAL_MCP_TOOL_NAMES
    )
    mcp.enable(names=set(names), components={"tool"}, only=True)
    return names


def _oauth_token_from_env(use_configured_user: bool) -> str | None:
    """Resolve a server-side user token without exposing the credential."""
    if not use_configured_user:
        return None
    token = os.environ.get("ZHIHU_OAUTH_TOKEN")
    if not token:
        raise ValueError("ZHIHU_OAUTH_TOKEN 未配置")
    return token


def _get_client() -> ZhihuRestClient:
    """懒加载客户端。第一次调用时读取凭证。"""
    global _client
    if _client is None:
        creds = credentials.load()
        _client = ZhihuRestClient(creds.access_secret)
    return _client


async def aclose_all() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


# ----------------------------------------------------------------------
# 响应装配
# ----------------------------------------------------------------------


def _ok(
    text: str,
    _result: commands.CommandResult | None = None,
) -> ToolResult:
    """正常返回业务文本。"""
    return ToolResult(content=text.rstrip(), is_error=False)


def _err(
    message: str,
    _result: commands.CommandResult | None = None,
) -> ToolResult:
    """错误返回。"""
    return ToolResult(content=f"[错误] {message}", is_error=True)


# ----------------------------------------------------------------------
# 工具
# ----------------------------------------------------------------------


@mcp.tool(
    name="search",
    title="搜索知乎与全网",
    description=SEARCH_TOOL_DESCRIPTION,
    annotations=CORE_READ_ONLY_ANNOTATIONS,
)
async def search(
    query: Annotated[
        str,
        Field(min_length=2, max_length=100, description="搜索关键词。"),
    ],
    scope: Literal["zhihu", "web"] = "zhihu",
    count: Annotated[
        int,
        Field(ge=1, le=20, description="返回条数；zhihu 最多 10（超出按 10），web 最多 20。"),
    ] = 10,
    filter: Annotated[
        str,
        Field(description="全网搜索筛选表达式；站内搜索忽略。"),
    ] = "",
    search_db: Literal["all", "realtime", "static"] = "all",
    sort_field: Annotated[
        Literal["CommentCount", "VoteUpCount", "EditTime", "CreateTime"] | None,
        Field(
            description=(
                "知乎站内搜索排序字段：CommentCount 评论数、VoteUpCount 赞同数、"
                "EditTime 发布时间、CreateTime 创建时间。仅 scope='zhihu' 生效。"
            )
        ),
    ] = None,
    sort_order: Annotated[
        Literal["asc", "desc", "none"] | None,
        Field(
            description=(
                "排序方向：asc 升序、desc 降序（默认）、none 只过滤并保留原排序。"
                "必须配合 sort_field 使用。"
            )
        ),
    ] = None,
    sort_min: Annotated[
        int | None,
        Field(
            ge=0,
            description=(
                "排序字段的过滤下界（含）；时间字段用秒级 Unix 时间戳。"
                "必须配合 sort_field 使用。"
            ),
        ),
    ] = None,
    sort_max: Annotated[
        int | None,
        Field(
            ge=0,
            description=(
                "排序字段的过滤上界（含）；时间字段用秒级 Unix 时间戳。"
                "必须配合 sort_field 使用。"
            ),
        ),
    ] = None,
) -> ToolResult:
    """搜索知乎内容。

    Args:
        query: 搜索关键词，2-100 字符。
        scope: 'zhihu' 站内 / 'web' 全网。
        count: 返回条数（zhihu 最多 10，超出按 10；web 1-20；默认 10）。
        filter: 高级筛选表达式，仅 scope='web' 生效，例如
            ``host=="example.com" AND publish_time>=1778494631``。
        search_db: 全网搜索索引范围（all / realtime / static）。
        sort_field: 站内搜索排序字段（区分大小写）。
        sort_order: 排序方向，默认 desc；none 表示只按范围过滤、保留原排序。须配合 sort_field。
        sort_min: 过滤下界（含），须配合 sort_field。
        sort_max: 过滤上界（含），须配合 sort_field。
    """
    try:
        client = _get_client()
    except credentials.CredentialsError as e:
        return _err(str(e))
    result = await commands.run_search(
        query=query, scope=scope, count=count, filter=filter, search_db=search_db,
        sort_field=sort_field, sort_order=sort_order,
        sort_min=sort_min, sort_max=sort_max,
        client=client,
    )
    if not result.success:
        return _err(result.error or "未知错误", result)
    return _ok(formatters.format_search_items(result.data, scope), result)


@mcp.tool(
    name="ask",
    title="知乎直答",
    description=ASK_TOOL_DESCRIPTION,
    annotations=CORE_READ_ONLY_ANNOTATIONS,
)
async def ask(
    query: Annotated[str, Field(min_length=1, description="问题内容。")],
    model: Literal["fast", "thinking", "agent"] = "fast",
) -> ToolResult:
    """调用知乎直答回答问题。

    Args:
        query: 用户问题（中文或英文均可）。
        model: 模型档位（fast / thinking / agent）。
    """
    try:
        client = _get_client()
    except credentials.CredentialsError as e:
        return _err(str(e))
    result = await commands.run_ask(
        query=query, model=model,
        client=client,
    )
    if not result.success:
        return _err(result.error or "未知错误", result)
    return _ok(formatters.format_zhida_answer(result.data), result)


@mcp.tool(
    name="trending",
    title="知乎热榜",
    description=TRENDING_TOOL_DESCRIPTION,
    annotations=CORE_READ_ONLY_ANNOTATIONS,
)
async def trending(
    limit: Annotated[int, Field(ge=1, le=30, description="热榜条数。")] = 30,
) -> ToolResult:
    """获取知乎热榜。

    Args:
        limit: 返回条数 1-30，默认 30。
    """
    try:
        client = _get_client()
    except credentials.CredentialsError as e:
        return _err(str(e))
    result = await commands.run_trending(
        limit=limit,
        client=client,
    )
    if not result.success:
        return _err(result.error or "未知错误", result)
    return _ok(formatters.format_hot_items(result.data), result)


@mcp.tool(
    name="quota",
    title="知乎开放平台每日额度",
    description=(
        "查询当前 Access Secret 在自然日内的官方总额度、已用额度和剩余额度。"
        "不传 api_ids 时返回全部额度项；查询本身不消耗业务额度。"
    ),
    annotations=CORE_READ_ONLY_ANNOTATIONS,
)
async def quota(
    api_ids: Annotated[
            list[
                Literal[
                    "global_search",
                    "zhihu_search",
                    "hot_list",
                    "question_discovery",
                    "question_answers",
                    "zhida_openai",
                    "tools",
                    "knowledge",
                    "user_data",
                    "creator",
                ]
            ]
        | None,
        Field(description="要查询的官方额度项；省略则返回全部。"),
    ] = None,
) -> ToolResult:
    try:
        client = _get_client()
    except credentials.CredentialsError as e:
        return _err(str(e))
    result = await commands.run_quota(api_ids=api_ids, client=client)
    if not result.success:
        return _err(result.error or "未知错误", result)
    return _ok(formatters.format_quota(result.data), result)


@mcp.tool(
    name="user_contents",
    description=(
        "获取本人（或 OAuth 授权用户）的公开创作内容。默认查询调用方本人；设置"
        " use_configured_oauth_user=true 时使用服务端 ZHIHU_OAUTH_TOKEN。"
        "支持 Paging.NextOffset 翻页。"
    ),
)
async def user_contents(
    content_type: Annotated[
        Literal["all", "answer", "article", "zvideo", "pin", "question"],
        Field(description="内容类型。"),
    ] = "all",
    offset: Annotated[
        PaginationOffset,
        Field(description="分页偏移，可直接传 Paging.NextOffset。"),
    ] = 0,
    limit: Annotated[int, Field(ge=1, le=50, description="返回数量。")] = 20,
    sort_field: Literal["like_count", "ts"] = "ts",
    sort_order: Literal["asc", "desc"] = "desc",
    use_configured_oauth_user: Annotated[
        bool,
        Field(
            description=(
                "true 使用服务端 ZHIHU_OAUTH_TOKEN；false 查询调用方本人。"
            )
        ),
    ] = False,
) -> ToolResult:
    try:
        client = _get_client()
        oauth_token = _oauth_token_from_env(use_configured_oauth_user)
    except (credentials.CredentialsError, ValueError) as e:
        return _err(str(e))
    result = await commands.run_user_contents(
        content_type=content_type,
        offset=offset,
        limit=limit,
        sort_field=sort_field,
        sort_order=sort_order,
        oauth_token=oauth_token,
        client=client,
    )
    if not result.success:
        return _err(result.error or "未知错误", result)
    return _ok(
        formatters.format_content_items(result.data, heading="知乎用户内容"),
        result,
    )


@mcp.tool(
    name="user_followees",
    description="获取本人（或 OAuth 授权用户）的公开关注列表；可用 Paging.NextOffset 翻页。",
)
async def user_followees(
    offset: Annotated[
        PaginationOffset,
        Field(description="分页偏移，可直接传 Paging.NextOffset。"),
    ] = 0,
    limit: Annotated[int, Field(ge=1, le=50, description="返回数量。")] = 20,
    use_configured_oauth_user: Annotated[
        bool,
        Field(description="true 使用服务端 ZHIHU_OAUTH_TOKEN。"),
    ] = False,
) -> ToolResult:
    try:
        client = _get_client()
        oauth_token = _oauth_token_from_env(use_configured_oauth_user)
    except (credentials.CredentialsError, ValueError) as e:
        return _err(str(e))
    result = await commands.run_user_followees(
        offset=offset,
        limit=limit,
        oauth_token=oauth_token,
        client=client,
    )
    if not result.success:
        return _err(result.error or "未知错误", result)
    return _ok(formatters.format_followees(result.data), result)


@mcp.tool(
    name="user_collections",
    description="获取本人（或 OAuth 授权用户）的近期公开收藏；官方接口只提供 limit，不保证完整分页。",
)
async def user_collections(
    limit: Annotated[
        int,
        Field(ge=1, description="返回数量；官方未公布最大值。"),
    ] = 20,
    use_configured_oauth_user: Annotated[
        bool,
        Field(description="true 使用服务端 ZHIHU_OAUTH_TOKEN。"),
    ] = False,
) -> ToolResult:
    try:
        client = _get_client()
        oauth_token = _oauth_token_from_env(use_configured_oauth_user)
    except (credentials.CredentialsError, ValueError) as e:
        return _err(str(e))
    result = await commands.run_user_collections(
        limit=limit,
        oauth_token=oauth_token,
        client=client,
    )
    if not result.success:
        return _err(result.error or "未知错误", result)
    return _ok(
        formatters.format_content_items(result.data, heading="知乎近期收藏"),
        result,
    )


@mcp.tool(
    name="user_favlists",
    description="获取知乎用户收藏夹列表；返回 UrlToken 可用于 favlist_contents。",
)
async def user_favlists(
    limit: Annotated[
        int,
        Field(ge=1, description="返回数量；官方未公布最大值。"),
    ] = 20,
    use_configured_oauth_user: Annotated[
        bool,
        Field(description="true 使用服务端 ZHIHU_OAUTH_TOKEN。"),
    ] = False,
) -> ToolResult:
    try:
        client = _get_client()
        oauth_token = _oauth_token_from_env(use_configured_oauth_user)
    except (credentials.CredentialsError, ValueError) as e:
        return _err(str(e))
    result = await commands.run_user_favlists(
        limit=limit,
        oauth_token=oauth_token,
        client=client,
    )
    if not result.success:
        return _err(result.error or "未知错误", result)
    return _ok(formatters.format_favlists(result.data), result)


@mcp.tool(
    name="favlist_contents",
    description=(
        "获取指定收藏夹的公开内容。favlist_url_token 与 favlist_id 必须二选一；"
        "user_favlists 返回的 UrlToken 可直接作为 favlist_url_token。"
    ),
)
async def favlist_contents(
    favlist_url_token: Annotated[
        int | None,
        Field(ge=1, description="收藏夹 UrlToken；与 favlist_id 二选一。"),
    ] = None,
    favlist_id: Annotated[
        int | None,
        Field(ge=1, description="收藏夹 ID；与 favlist_url_token 二选一。"),
    ] = None,
    offset: Annotated[
        PaginationOffset,
        Field(description="分页偏移，可直接传 Paging.NextOffset。"),
    ] = 0,
    limit: Annotated[
        int,
        Field(ge=1, description="返回数量；官方未公布最大值。"),
    ] = 20,
    use_configured_oauth_user: Annotated[
        bool,
        Field(description="true 使用服务端 ZHIHU_OAUTH_TOKEN。"),
    ] = False,
) -> ToolResult:
    try:
        client = _get_client()
        oauth_token = _oauth_token_from_env(use_configured_oauth_user)
    except (credentials.CredentialsError, ValueError) as e:
        return _err(str(e))
    result = await commands.run_favlist_contents(
        favlist_url_token=favlist_url_token,
        favlist_id=favlist_id,
        offset=offset,
        limit=limit,
        oauth_token=oauth_token,
        client=client,
    )
    if not result.success:
        return _err(result.error or "未知错误", result)
    return _ok(
        formatters.format_content_items(result.data, heading="知乎收藏夹内容"),
        result,
    )


@mcp.tool(
    name="question_recommendations",
    description=(
        "推荐适合当前账号回答的知乎问题。省略 query 时按画像推荐，并不会把空字符串"
        "发给上游；传入主题时按主题推荐。不支持翻页，返回条数可以少于 count。"
        "使用 question_discovery 额度；免费模式须有足够额度，付费模式因计费未确认而阻止。不接受 OAuth 身份切换。"
    ),
)
async def question_recommendations(
    query: Annotated[
        str | None,
        Field(
            description=(
                "主题关键词。省略则按当前账号画像推荐；空白字符串无效。"
            )
        ),
    ] = None,
    count: Annotated[
        int,
        Field(ge=1, le=20, description="返回数量，默认 5。"),
    ] = 5,
) -> ToolResult:
    try:
        client = _get_client()
    except credentials.CredentialsError as e:
        return _err(str(e))
    result = await commands.run_question_recommendations(
        query=query,
        count=count,
        client=client,
    )
    if not result.success:
        return _err(result.error or "未知错误", result)
    return _ok(formatters.format_question_recommendations(result.data), result)


@mcp.tool(
    name="question_answers",
    description=(
        "获取一个知乎问题下的回答摘要。Summary 不是回答全文，也不是 AI 摘要。"
        "IsEnd=false 时 NextOffset 即下一页 offset；缺少 NextOffset 表示没有下一页。"
        "偏移不等于已返回条数。使用 question_discovery 额度。"
    ),
)
async def question_answers(
    question_url: Annotated[
        str,
        Field(
            min_length=1,
            description=(
                "https://www.zhihu.com/question/{id} 问题链接；也接受问题下的 "
                "/question/{qid}/answer/{aid} 回答链接（自动提取所属问题并返回该问题的回答列表，不单独定位该回答）。"
            ),
        ),
    ],
    offset: Annotated[
        int,
        Field(ge=0, description="非负 Int64 偏移，使用上一页 NextOffset。"),
    ] = 0,
    limit: Annotated[int, Field(ge=1, le=50, description="返回数量。")] = 20,
) -> ToolResult:
    try:
        client = _get_client()
    except credentials.CredentialsError as e:
        return _err(str(e))
    result = await commands.run_question_answers(
        question_url=question_url,
        offset=offset,
        limit=limit,
        client=client,
    )
    if not result.success:
        return _err(result.error or "未知错误", result)
    return _ok(formatters.format_question_answers(result.data), result)


@mcp.tool(
    name="user_content_detail",
    description=(
        "读取当前 Access Secret 所属账号已发布回答、文章、想法或视频的全文。"
        "不接受 OAuth 身份切换，也不能指定他人。视频只返回关联正文。"
        "正文可能含 HTML，展示结果已做文本清洗。与 creator 额度共用。"
    ),
)
async def user_content_detail(
    content_url: Annotated[
        str,
        Field(min_length=1, description="本人的回答、文章、想法或视频链接。"),
    ],
) -> ToolResult:
    try:
        client = _get_client()
    except credentials.CredentialsError as e:
        return _err(str(e))
    result = await commands.run_user_content_detail(
        content_url=content_url,
        client=client,
    )
    if not result.success:
        return _err(result.error or "未知错误", result)
    return _ok(formatters.format_content_detail(result.data), result)


@mcp.tool(
    name="user_content_comments",
    description=(
        "分页读取当前账号已发布创作下的根评论及附带子评论。子评论不保证完整。"
        "order 为 score、reverse 或 ascending。IsEnd=false 时 NextOffset 即下一页 offset；"
        "缺少或不递增的 NextOffset 表示没有下一页，短页或空页不代表结束。"
        "不接受 OAuth 身份切换。与 creator 额度共用。"
    ),
)
async def user_content_comments(
    content_url: Annotated[
        str,
        Field(min_length=1, description="本人的回答、文章、想法或视频链接。"),
    ],
    offset: Annotated[
        int,
        Field(ge=0, description="非负 Int64 偏移，使用上一页 NextOffset。"),
    ] = 0,
    limit: Annotated[int, Field(ge=1, le=50, description="根评论数量。")] = 20,
    order: Annotated[
        Literal["score", "reverse", "ascending"],
        Field(description="score 热度，reverse 时间倒序，ascending 时间正序。"),
    ] = "score",
) -> ToolResult:
    try:
        client = _get_client()
    except credentials.CredentialsError as e:
        return _err(str(e))
    result = await commands.run_user_content_comments(
        content_url=content_url,
        offset=offset,
        limit=limit,
        order=order,
        client=client,
    )
    if not result.success:
        return _err(result.error or "未知错误", result)
    return _ok(formatters.format_content_comments(result.data), result)


@mcp.tool(
    name="creator_account_stats",
    description=(
        "读取当前账号的创作指标、创作数量、粉丝概览和可用受众画像。"
        "content_type 为 all、answer、article、pin 或 zvideo。"
        "start_date 与 end_date 必须同时提供或同时省略，格式 YYYY-MM-DD。"
        "未返回的指标表示上游未提供，不等于 0；比例字段为原始小数。不接受 OAuth 身份切换。"
    ),
)
async def creator_account_stats(
    content_type: Annotated[
        Literal["all", "answer", "article", "pin", "zvideo"],
        Field(description="统计的内容类型。"),
    ] = "all",
    start_date: Annotated[
        str | None,
        Field(description="开始日期 YYYY-MM-DD，须与 end_date 成对提供。"),
    ] = None,
    end_date: Annotated[
        str | None,
        Field(description="结束日期 YYYY-MM-DD，不得早于 start_date。"),
    ] = None,
) -> ToolResult:
    try:
        client = _get_client()
    except credentials.CredentialsError as e:
        return _err(str(e))
    result = await commands.run_creator_account_stats(
        content_type=content_type,
        start_date=start_date or None,
        end_date=end_date or None,
        client=client,
    )
    if not result.success:
        return _err(result.error or "未知错误", result)
    return _ok(formatters.format_creator_account_stats(result.data), result)


@mcp.tool(
    name="creator_content_stats",
    description=(
        "读取当前账号单篇已发布创作的阅读、互动、转粉和可用受众画像。"
        "空 Items 不等于各项指标为零。日期规则与账号统计相同。"
        "未返回的指标表示上游未提供，不等于 0。不接受 OAuth 身份切换。"
    ),
)
async def creator_content_stats(
    content_url: Annotated[
        str,
        Field(min_length=1, description="本人的回答、文章、想法或视频链接。"),
    ],
    start_date: Annotated[
        str | None,
        Field(description="开始日期 YYYY-MM-DD，须与 end_date 成对提供。"),
    ] = None,
    end_date: Annotated[
        str | None,
        Field(description="结束日期 YYYY-MM-DD，不得早于 start_date。"),
    ] = None,
) -> ToolResult:
    try:
        client = _get_client()
    except credentials.CredentialsError as e:
        return _err(str(e))
    result = await commands.run_creator_content_stats(
        content_url=content_url,
        start_date=start_date or None,
        end_date=end_date or None,
        client=client,
    )
    if not result.success:
        return _err(result.error or "未知错误", result)
    return _ok(formatters.format_creator_content_stats(result.data), result)


@mcp.tool(
    name="knowledge_bases",
    description=(
        "获取当前用户创建或订阅的知乎直答知识库。"
        "首次使用前需先登录 https://zhida.zhihu.com/repositories/square 完成初始化。"
    ),
)
async def knowledge_bases(
    scope: Literal["all", "created", "subscribed"] = "all",
) -> ToolResult:
    try:
        client = _get_client()
    except credentials.CredentialsError as e:
        return _err(str(e))
    result = await commands.run_knowledge_bases(scope=scope, client=client)
    if not result.success:
        return _err(result.error or "未知错误", result)
    return _ok(formatters.format_knowledge_bases(result.data), result)


@mcp.tool(
    name="knowledge_items",
    description=(
        "分页获取指定知识库中的内容。cursor 可直接传上一页 NextCursor；"
        "HasMore 表示是否还有下一页。"
    ),
)
async def knowledge_items(
    knowledge_base_id: Annotated[
        str,
        Field(min_length=1, description="知识库 ID。"),
    ],
    cursor: Annotated[
        str,
        Field(description="不透明分页游标；可直接传 NextCursor。"),
    ] = "",
    limit: Annotated[int, Field(ge=1, le=20, description="每页数量。")] = 20,
) -> ToolResult:
    try:
        client = _get_client()
    except credentials.CredentialsError as e:
        return _err(str(e))
    result = await commands.run_knowledge_items(
        knowledge_base_id=knowledge_base_id,
        cursor=cursor,
        limit=limit,
        client=client,
    )
    if not result.success:
        return _err(result.error or "未知错误", result)
    return _ok(formatters.format_knowledge_items(result.data), result)


@mcp.tool(
    name="knowledge_search",
    description=(
        "使用 RAG 从指定知识库或召回范围检索文档片段。"
        "knowledge_base_ids 与 recall_scopes 至少提供一个。"
    ),
)
async def knowledge_search(
    query: Annotated[str, Field(min_length=1, description="检索问题。")],
    knowledge_base_ids: Annotated[
        list[str] | None,
        Field(description="知识库 ID 列表。"),
    ] = None,
    recall_scopes: Annotated[
        list[Literal["personal", "subscription", "public"]] | None,
        Field(description="召回范围：personal、subscription、public。"),
    ] = None,
    limit: Annotated[int, Field(ge=1, le=10, description="返回文档数。")] = 10,
) -> ToolResult:
    try:
        client = _get_client()
    except credentials.CredentialsError as e:
        return _err(str(e))
    result = await commands.run_knowledge_search(
        query=query,
        knowledge_base_ids=knowledge_base_ids or None,
        recall_scopes=recall_scopes or None,
        limit=limit,
        client=client,
    )
    if not result.success:
        return _err(result.error or "未知错误", result)
    return _ok(formatters.format_knowledge_search(result.data), result)


@mcp.tool(
    name="pdf_create",
    description=(
        "使用已上传的 file_id 创建 PDF 解析任务。上传只能在运行服务的机器上"
        "通过 CLI zhihu-search pdf-upload 完成；MCP 工具不读取本地文件。"
    ),
)
async def pdf_create(
    file_id: Annotated[
        str,
        Field(min_length=1, description="pdf-upload 返回的 file_id。"),
    ],
    idempotency_key: Annotated[
        str,
        Field(description="可选幂等键；同一键不可用于不同参数。"),
    ] = "",
) -> ToolResult:
    try:
        client = _get_client()
    except credentials.CredentialsError as e:
        return _err(str(e))
    result = await commands.run_pdf_create(
        file_id=file_id,
        idempotency_key=idempotency_key or None,
        client=client,
    )
    if not result.success:
        return _err(result.error or "未知错误", result)
    return _ok(formatters.format_task_status(result.data, "PDF"), result)


@mcp.tool(
    name="pdf_status",
    description="查询 PDF 解析任务状态；成功后 result.url 是短期有效的 JSON 下载链接。",
)
async def pdf_status(
    task_id: Annotated[
        str,
        Field(
            pattern=r"^pdf_[A-Za-z0-9_-]+$",
            description="PDF 解析任务 ID。",
        ),
    ],
) -> ToolResult:
    try:
        client = _get_client()
    except credentials.CredentialsError as e:
        return _err(str(e))
    result = await commands.run_pdf_status(task_id=task_id, client=client)
    if not result.success:
        return _err(result.error or "未知错误", result)
    return _ok(formatters.format_task_status(result.data, "PDF"), result)


@mcp.tool(
    name="ppt_create",
    description="根据知乎回答或专栏文章链接创建 6-21 页的 PPT 生成任务。",
)
async def ppt_create(
    resource_url: Annotated[
        str,
        Field(min_length=1, description="知乎回答或专栏文章 HTTPS 链接。"),
    ],
    num_pages: Annotated[
        int,
        Field(ge=6, le=21, description="生成页数。"),
    ] = 12,
    idempotency_key: Annotated[
        str,
        Field(description="可选幂等键；同一键不可用于不同参数。"),
    ] = "",
) -> ToolResult:
    try:
        client = _get_client()
    except credentials.CredentialsError as e:
        return _err(str(e))
    result = await commands.run_ppt_create(
        resource_url=resource_url,
        num_pages=num_pages,
        idempotency_key=idempotency_key or None,
        client=client,
    )
    if not result.success:
        return _err(result.error or "未知错误", result)
    return _ok(formatters.format_task_status(result.data, "PPT"), result)


@mcp.tool(
    name="ppt_status",
    description="查询 PPT 生成任务状态；成功后 result.url 是短期有效的 PPTX 下载链接。",
)
async def ppt_status(
    task_id: Annotated[
        str,
        Field(
            pattern=r"^ppt_[A-Za-z0-9_-]+$",
            description="PPT 生成任务 ID。",
        ),
    ],
) -> ToolResult:
    try:
        client = _get_client()
    except credentials.CredentialsError as e:
        return _err(str(e))
    result = await commands.run_ppt_status(task_id=task_id, client=client)
    if not result.success:
        return _err(result.error or "未知错误", result)
    return _ok(formatters.format_task_status(result.data, "PPT"), result)


@mcp.tool(
    name="research",
    title="研究证据包",
    description=(
        "按 deep、observe 或 recent 检索并返回证据包。deep 默认查知乎和全网，"
        "observe 默认查知乎，recent 默认查知乎，并对全网使用 realtime 与 publish_time 下界。"
        "知识库只在给出 knowledge_base_ids 或 recall_scopes 时检索。"
        "返回引用、时间字段、预算和失败；report 与 html 为 null。不调用直答，不发布。"
        "max_calls 只限制这一次检索，不能改变付费开关或每日上限。"
    ),
    annotations=CORE_READ_ONLY_ANNOTATIONS,
)
async def research_tool(
    question: Annotated[str, Field(min_length=2, max_length=500, description="研究问题。")],
    workflow: Literal["deep", "observe", "recent"] = "deep",
    angles: Annotated[
        list[str] | None,
        Field(description="2-100 字的检索角度，最多 4 个。长问题必须提供。"),
    ] = None,
    sources: Annotated[
        list[Literal["zhihu", "web", "knowledge"]] | None,
        Field(description="省略时使用该工作流的默认来源。"),
    ] = None,
    count: Annotated[int, Field(ge=1, le=10, description="每个查询的条数。")] = 5,
    max_calls: Annotated[
        int | None,
        Field(ge=1, le=12, description="本次上游调用上限。不能提高每日上限。"),
    ] = None,
    window_days: Annotated[
        int | None,
        Field(ge=1, le=90, description="仅 recent 使用，默认 30。"),
    ] = None,
    hosts: Annotated[
        list[str] | None,
        Field(description="全网 host 过滤。不能写 zhihu.com。"),
    ] = None,
    follow_questions: Annotated[
        bool | None,
        Field(description="是否再取一页知乎问题回答摘要。省略时只有 observe 为 true。"),
    ] = None,
    knowledge_base_ids: Annotated[list[str] | None, Field(description="已有知识库 ID。")] = None,
    recall_scopes: Annotated[
        list[Literal["personal", "subscription", "public"]] | None,
        Field(description="知识库召回范围。"),
    ] = None,
    as_of: Annotated[
        int | None,
        Field(description="recent 窗口截止的 Unix 秒。省略则用系统时钟。"),
    ] = None,
) -> ToolResult:
    """Return an evidence packet for a later host-written report."""
    try:
        client = _get_client()
    except credentials.CredentialsError as exc:
        return _err(str(exc))
    result = await commands.run_research(
        workflow=workflow,
        question=question,
        angles=angles,
        sources=sources,
        count=count,
        max_calls=max_calls,
        window_days=window_days,
        hosts=hosts,
        follow_questions=follow_questions,
        knowledge_base_ids=knowledge_base_ids,
        recall_scopes=recall_scopes,
        as_of=as_of,
        client=client,
    )
    if not result.success:
        return _err(result.error or "未知错误", result)
    return _ok(research.format_evidence_packet(result.data), result)


@mcp.tool(
    name="research_render",
    title="校验并渲染研究报告",
    description=(
        "校验宿主写出的 zhihu-search.report.v1，并返回 Markdown 与单文件 HTML。"
        "数字必须能在证据摘录中找到，或带有明确假设。不确定日期不会进入确认时间线。"
        "不访问网络，不发布，也不接受付费或每日上限参数。"
    ),
    annotations=ToolAnnotations(
        readOnlyHint=True,
        destructiveHint=False,
        openWorldHint=False,
    ),
)
async def research_render(
    evidence: Annotated[dict[str, Any], Field(description="research 返回的证据包。")],
    report: Annotated[dict[str, Any], Field(description="宿主撰写的报告结构。")],
) -> ToolResult:
    """Validate host synthesis and render it without searching again."""
    try:
        rendered = render_report(evidence, report)
    except ReportRejected as exc:
        return _err(str(exc))
    text = (
        "已生成本地报告文本。这不是知乎发布稿。\n\n"
        + rendered["markdown"]
        + "\n\n----- HTML -----\n\n"
        + rendered["html"]
    )
    return _ok(text)


@mcp.tool(
    name="other",
    title="其他",
    description=(
        "按当前 MCP 会话展开或收起低频工具。action='enable' 展开：授权用户"
        "自己的创作/关注/收藏数据、问题推荐与回答摘要、本人全文/评论/创作统计、"
        "自建知识库内的私有文档检索、PDF 解析与 PPT 生成、研究证据包与本地报告渲染；"
        "'disable' 收起；'reset' 恢复服务器启动配置。"
    ),
)
async def other(
    ctx: Context,
    action: Literal["enable", "disable", "reset"] = "enable",
) -> ToolResult:
    """Manage low-frequency tools for the current MCP session only."""
    optional = set(_session_expandable_tool_names)
    if action == "enable":
        if not optional:
            return _ok(
                "当前自定义 MCP allowlist 没有包含低频工具，因此没有可展开项。"
            )
        await ctx.enable_components(names=optional, components={"tool"})
        enabled = "、".join(sorted(optional))
        return _ok(
            f"已展开其他工具：{enabled}\n"
            "工具列表已更新，可按名称调用；用 other(action='disable') 收起。"
        )
    if action == "disable":
        if not optional:
            return _ok(
                "当前自定义 MCP allowlist 没有包含低频工具，因此无需收起。"
            )
        await ctx.disable_components(names=optional, components={"tool"})
        return _ok(
            f"已收起 {len(optional)} 个低频工具；其他已允许的工具保持可用。"
        )

    await ctx.reset_visibility()
    return _ok("已恢复服务器启动时的 MCP 工具配置。")


# ----------------------------------------------------------------------
# 入口
# ----------------------------------------------------------------------

# Keep direct ``zhihu_search.server:mcp`` imports aligned with the documented
# default. ``main`` applies the explicit CLI/environment selection afterward.
from .sync.mcp import register as _register_sync_tools

_register_sync_tools(mcp)
configure_mcp_tools("search")


def main(tool_selection: str | None = None) -> None:
    """以 stdio 模式启动 MCP 服务器。"""
    configure_mcp_tools(tool_selection)
    try:
        # FastMCP's decorative banner contains Unicode block characters. On
        # Windows consoles using a legacy code page, those bytes are not valid
        # UTF-8 and Codex rejects the server's stderr before the MCP handshake.
        mcp.run(transport="stdio", show_banner=False)
    finally:
        # mcp.run() 内部由 anyio 管理事件循环；进程退出前关闭全局客户端。
        try:
            asyncio.run(aclose_all())
        except Exception:  # pragma: no cover - 清理失败不应影响退出码
            pass


if __name__ == "__main__":
    main()
