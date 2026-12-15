"""共用业务层：CLI 与 MCP 都通过此模块调用知乎 API。

每个函数封装了凭证加载 → 客户端创建 → API 调用 → 错误翻译全流程：
返回 ``CommandResult``，调用方再决定如何输出（markdown、json 或 MCP 响应）。

使用方式（CLI）：
    from zhihu_search import commands
    result = await commands.run_search("RAG")
    if result.success:
        print(result.data)

使用方式（MCP — 复用现有客户端）：
    result = await commands.run_search("RAG", client=mcp_client)
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Optional

from . import credentials, research
from .upstream.base import InvalidArguments, McpError
from .upstream.http_client import ApiResult, ZhihuRestClient, compile_sort_by


@dataclass
class CommandResult:
    """一次命令调用的完整结果。"""

    success: bool
    data: Any | None = None
    error: Optional[str] = None
    #: 原始响应 headers（诊断用）
    headers: dict[str, str] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------


def _make_client(client: ZhihuRestClient | None) -> tuple[ZhihuRestClient, bool]:
    """如果未提供 client，创建一个新的；返回 (client, owns_client)。"""
    if client is not None:
        return client, False
    try:
        creds = credentials.load()
    except credentials.CredentialsError:
        raise
    return ZhihuRestClient(creds.access_secret), True


async def _try_close(client: ZhihuRestClient, owns: bool) -> None:
    """如果 client 是自建的，释放它。"""
    if owns:
        try:
            await client.aclose()
        except Exception:
            pass


_CommandCall = Callable[[ZhihuRestClient], Awaitable[ApiResult]]


async def _run_command(
    call: _CommandCall,
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """运行一个已绑定参数的客户端调用并统一处理错误和资源释放。"""
    own, owns = _make_client(client)

    try:
        result = await call(own)
        return CommandResult(
            success=True,
            data=result.data,
            headers=result.headers,
        )
    except McpError as exc:
        return CommandResult(success=False, error=str(exc))
    except Exception as exc:
        return CommandResult(success=False, error=f"未预期错误：{exc}")
    finally:
        await _try_close(own, owns)


# ---------------------------------------------------------------------------
# 直答模型映射
# ---------------------------------------------------------------------------

_MODEL_MAP: dict[str, str] = {
    "fast": "zhida-fast-1p5",
    "thinking": "zhida-thinking-1p5",
    "agent": "zhida-agent",
}


# ---------------------------------------------------------------------------
# 命令
# ---------------------------------------------------------------------------


async def run_search(
    query: str,
    scope: str = "zhihu",
    count: int = 10,
    filter: str = "",
    search_db: str = "all",
    sort_field: str | None = None,
    sort_order: str | None = None,
    sort_min: int | None = None,
    sort_max: int | None = None,
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """搜索知乎内容。

    Args:
        query: 搜索关键词。
        scope: ``zhihu``（站内）或 ``web``（全网）。
        count: 返回条数。
        filter: 高级筛选，仅 ``scope='web'`` 生效。
        search_db: 全网搜索索引范围（``all`` / ``realtime`` / ``static``）。
        sort_field: 知乎搜索排序字段，仅 ``scope='zhihu'`` 生效。
        sort_order: 排序方向（``asc`` / ``desc`` / ``none``），默认 ``desc``；须与 sort_field 同用。
        sort_min: 排序字段过滤下界（非负整数，须与 sort_field 同用）。
        sort_max: 排序字段过滤上界（非负整数，须与 sort_field 同用）。
        client: 可复用的客户端实例（MCP 场景传入）。

    Returns:
        :class:`CommandResult`，success 为 True 时 data 含 API 响应体。
    """
    sort_given = any(
        value is not None for value in (sort_field, sort_order, sort_min, sort_max)
    )

    async def call(own: ZhihuRestClient) -> ApiResult:
        if scope == "zhihu":
            sort_by = None
            if sort_field is not None:
                sort_by = compile_sort_by(
                    sort_field,
                    "desc" if sort_order is None else sort_order,
                    sort_min,
                    sort_max,
                )
            elif sort_given:
                raise InvalidArguments(
                    "sort_order / sort_min / sort_max 必须配合 sort_field 一起使用"
                )
            return await own.zhihu_search(
                query=query, count=count, sort_by=sort_by
            )
        if sort_given:
            raise InvalidArguments(
                "排序参数仅 scope='zhihu' 的站内搜索生效；"
                "全网搜索请使用 filter 表达式"
            )
        return await own.global_search(
            query=query,
            count=count,
            filter=filter,
            search_db=search_db,
        )

    return await _run_command(call, client)


async def run_research(
    *,
    workflow: str,
    question: str,
    angles: list[str] | None = None,
    sources: list[str] | None = None,
    count: int = 5,
    max_calls: int | None = None,
    window_days: int | None = None,
    hosts: list[str] | None = None,
    follow_questions: bool | None = None,
    knowledge_base_ids: list[str] | None = None,
    recall_scopes: list[str] | None = None,
    as_of: int | None = None,
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """Retrieve a bounded evidence packet. This does not synthesize or render a report."""
    try:
        plan = research.prepare(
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
        )
    except McpError as exc:
        return CommandResult(success=False, error=str(exc))
    own, owns = _make_client(client)
    try:
        data = await research.execute(plan, own)
        return CommandResult(success=True, data=data)
    except McpError as exc:
        return CommandResult(success=False, error=str(exc))
    except Exception as exc:
        return CommandResult(success=False, error=f"未预期错误：{exc}")
    finally:
        await _try_close(own, owns)


async def run_ask(
    query: str,
    model: str = "fast",
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """调用知乎直答。

    Args:
        query: 问题。
        model: ``fast`` / ``thinking`` / ``agent``。
        client: 可复用的客户端实例。

    Returns:
        :class:`CommandResult`，data 含 ``content``、``reasoning_content`` 等字段。
    """
    mapped = _MODEL_MAP.get(model, "zhida-fast-1p5")
    return await _run_command(
        lambda own: own.zhida(query=query, model=mapped),
        client,
    )


async def run_trending(
    limit: int = 30,
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """获取知乎热榜。

    Args:
        limit: 返回条数。
        client: 可复用的客户端实例。

    Returns:
        :class:`CommandResult`，data 含 ``Items`` 列表。
    """
    return await _run_command(
        lambda own: own.hot_list(limit=limit),
        client,
    )


async def run_quota(
    api_ids: list[str] | None = None,
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """查询当前 Access Secret 的官方自然日额度。"""
    return await _run_command(
        lambda own: own.quota(api_ids=api_ids),
        client,
    )


async def run_user_contents(
    content_type: str = "all",
    offset: int | str = 0,
    limit: int = 20,
    sort_field: str = "ts",
    sort_order: str = "desc",
    oauth_token: str | None = None,
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """获取当前授权用户的内容列表。"""
    return await _run_command(
        lambda own: own.user_contents(
            content_type=content_type,
            offset=offset,
            limit=limit,
            sort_field=sort_field,
            sort_order=sort_order,
            oauth_token=oauth_token,
        ),
        client,
    )


async def run_user_followees(
    offset: int | str = 0,
    limit: int = 20,
    oauth_token: str | None = None,
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """获取当前授权用户关注的人。"""
    return await _run_command(
        lambda own: own.user_followees(
            offset=offset,
            limit=limit,
            oauth_token=oauth_token,
        ),
        client,
    )


async def run_user_collections(
    limit: int = 20,
    oauth_token: str | None = None,
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """获取当前授权用户最近创建的收藏夹。"""
    return await _run_command(
        lambda own: own.user_collections(limit=limit, oauth_token=oauth_token),
        client,
    )


async def run_user_favlists(
    limit: int = 20,
    oauth_token: str | None = None,
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """获取当前授权用户最近收藏的收藏夹。"""
    return await _run_command(
        lambda own: own.user_favlists(limit=limit, oauth_token=oauth_token),
        client,
    )


async def run_question_recommendations(
    query: str | None = None,
    count: int = 5,
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """按画像或主题推荐适合回答的问题。``query`` 为 None 时按画像推荐。"""
    return await _run_command(
        lambda own: own.question_recommendations(query=query, count=count),
        client,
    )


async def run_question_answers(
    question_url: str,
    offset: int | str = 0,
    limit: int = 20,
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """获取一个知乎问题下的回答摘要。"""
    return await _run_command(
        lambda own: own.question_answers(
            question_url,
            offset=offset,
            limit=limit,
        ),
        client,
    )


async def run_user_content_detail(
    content_url: str,
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """获取当前 Access Secret 所属用户的创作全文。"""
    return await _run_command(
        lambda own: own.user_content_detail(content_url),
        client,
    )


async def run_user_content_comments(
    content_url: str,
    offset: int | str = 0,
    limit: int = 20,
    order: str = "score",
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """获取当前账号创作内容下的评论。"""
    return await _run_command(
        lambda own: own.user_content_comments(
            content_url,
            offset=offset,
            limit=limit,
            order=order,
        ),
        client,
    )


async def run_creator_account_stats(
    content_type: str = "all",
    start_date: str | None = None,
    end_date: str | None = None,
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """获取当前账号的创作统计。"""
    return await _run_command(
        lambda own: own.creator_account_stats(
            content_type=content_type,
            start_date=start_date,
            end_date=end_date,
        ),
        client,
    )


async def run_creator_content_stats(
    content_url: str,
    start_date: str | None = None,
    end_date: str | None = None,
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """获取当前账号单篇创作的统计。"""
    return await _run_command(
        lambda own: own.creator_content_stats(
            content_url,
            start_date=start_date,
            end_date=end_date,
        ),
        client,
    )


async def run_favlist_contents(
    *,
    favlist_url_token: int | None = None,
    favlist_id: int | None = None,
    offset: int | str = 0,
    limit: int = 20,
    oauth_token: str | None = None,
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """获取指定收藏夹的内容。"""
    return await _run_command(
        lambda own: own.favlist_contents(
            favlist_url_token=favlist_url_token,
            favlist_id=favlist_id,
            offset=offset,
            limit=limit,
            oauth_token=oauth_token,
        ),
        client,
    )


async def run_knowledge_bases(
    scope: str = "all",
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """获取当前用户创建或订阅的知识库。"""
    return await _run_command(
        lambda own: own.knowledge_bases(scope=scope),
        client,
    )


async def run_knowledge_items(
    knowledge_base_id: str,
    cursor: str = "",
    limit: int = 20,
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """分页获取指定知识库中的内容。"""
    return await _run_command(
        lambda own: own.knowledge_items(
            knowledge_base_id,
            cursor=cursor,
            limit=limit,
        ),
        client,
    )


async def run_knowledge_upload(
    file_path: str,
    knowledge_base_id: str | None = None,
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """上传本地文件到知识库。"""
    return await _run_command(
        lambda own: own.upload_knowledge_file(
            file_path=file_path,
            knowledge_base_id=knowledge_base_id,
        ),
        client,
    )


async def run_knowledge_search(
    query: str,
    knowledge_base_ids: list[str] | None = None,
    recall_scopes: list[str] | None = None,
    limit: int = 10,
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """在知识库中检索相关文档片段。"""
    return await _run_command(
        lambda own: own.knowledge_search(
            query=query,
            knowledge_base_ids=knowledge_base_ids,
            recall_scopes=recall_scopes,
            limit=limit,
        ),
        client,
    )


async def run_pdf_upload(
    file_path: str,
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """上传本地 PDF 文件。"""
    return await _run_command(
        lambda own: own.upload_pdf(file_path=file_path),
        client,
    )


async def run_pdf_create(
    file_id: str,
    idempotency_key: str | None = None,
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """创建 PDF 解析任务。"""
    return await _run_command(
        lambda own: own.create_pdf_parse_task(
            file_id=file_id,
            idempotency_key=idempotency_key,
        ),
        client,
    )


async def run_pdf_status(
    task_id: str,
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """查询 PDF 解析任务。"""
    return await _run_command(
        lambda own: own.get_pdf_parse_task(task_id=task_id),
        client,
    )


async def run_ppt_create(
    resource_url: str,
    num_pages: int = 12,
    idempotency_key: str | None = None,
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """创建 PPT 生成任务。"""
    return await _run_command(
        lambda own: own.create_ppt_generation_task(
            resource_url=resource_url,
            num_pages=num_pages,
            idempotency_key=idempotency_key,
        ),
        client,
    )


async def run_ppt_status(
    task_id: str,
    client: ZhihuRestClient | None = None,
) -> CommandResult:
    """查询 PPT 生成任务。"""
    return await _run_command(
        lambda own: own.get_ppt_generation_task(task_id=task_id),
        client,
    )
