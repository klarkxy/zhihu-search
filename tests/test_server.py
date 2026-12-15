"""server.py 单元测试：凭证缺失时返回结构化错误。"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from fastmcp import Client
from fastmcp.exceptions import NotFoundError
from fastmcp.tools import ToolResult

from zhihu_search import server
from zhihu_search.commands import CommandResult
from zhihu_search.credentials import CredentialsError


@pytest.fixture(autouse=True)
def reset_client() -> None:
    """Reset the client and global visibility transform between tests."""
    server._client = None
    server.configure_mcp_tools("full")
    yield
    server._client = None
    server.configure_mcp_tools("full")


def _mock_credentials_error(*args: object, **kwargs: object) -> None:
    raise CredentialsError("未找到知乎 Access Secret")


@pytest.mark.asyncio
async def test_search_returns_structured_error_on_missing_creds() -> None:
    """search 在凭证缺失时返回结构化错误而非抛异常。"""
    with patch.object(server, "_get_client", side_effect=_mock_credentials_error):
        result = await server.search(query="测试")

    assert isinstance(result, ToolResult)
    assert result.is_error is True
    assert len(result.content) > 0
    assert result.content[0].type == "text"
    assert "未找到" in result.content[0].text


@pytest.mark.asyncio
async def test_ask_returns_structured_error_on_missing_creds() -> None:
    """ask 在凭证缺失时返回结构化错误。"""
    with patch.object(server, "_get_client", side_effect=_mock_credentials_error):
        result = await server.ask(query="什么是RAG")

    assert isinstance(result, ToolResult)
    assert result.is_error is True
    assert len(result.content) > 0
    assert "未找到" in result.content[0].text


@pytest.mark.asyncio
async def test_trending_returns_structured_error_on_missing_creds() -> None:
    """trending 在凭证缺失时返回结构化错误。"""
    with patch.object(server, "_get_client", side_effect=_mock_credentials_error):
        result = await server.trending()

    assert isinstance(result, ToolResult)
    assert result.is_error is True
    assert len(result.content) > 0
    assert "未找到" in result.content[0].text


@pytest.mark.asyncio
async def test_quota_returns_structured_error_on_missing_creds() -> None:
    """quota 与其他官方接口共用 Access Secret 错误边界。"""
    with patch.object(server, "_get_client", side_effect=_mock_credentials_error):
        result = await server.quota()

    assert isinstance(result, ToolResult)
    assert result.is_error is True
    assert "未找到" in result.content[0].text


@pytest.mark.asyncio
async def test_new_tool_catalog_is_registered() -> None:
    tools = await server.mcp.list_tools()
    names = {tool.name for tool in tools}
    assert names == server.ALL_MCP_TOOL_NAMES
    user_schema = next(tool for tool in tools if tool.name == "user_contents").parameters
    assert "oauth_token" not in user_schema["properties"]
    assert "use_configured_oauth_user" in user_schema["properties"]
    assert user_schema["properties"]["limit"]["maximum"] == 50
    assert user_schema["additionalProperties"] is False
    other_tool = next(tool for tool in tools if tool.name == "other")
    assert other_tool.title == "其他"
    assert set(other_tool.parameters["properties"]) == {"action"}
    quota_tool = next(tool for tool in tools if tool.name == "quota")
    assert quota_tool.title == "知乎开放平台每日额度"
    assert quota_tool.annotations is not None
    assert quota_tool.annotations.readOnlyHint is True
    api_ids_array = quota_tool.parameters["properties"]["api_ids"]["anyOf"][0]
    assert api_ids_array["items"]["enum"] == [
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
    detail_schema = next(
        tool for tool in tools if tool.name == "user_content_detail"
    ).parameters
    assert "oauth_token" not in detail_schema["properties"]
    assert "use_configured_oauth_user" not in detail_schema["properties"]
    assert "content_url" in detail_schema["properties"]


@pytest.mark.asyncio
async def test_core_tool_metadata_and_schemas_are_stable() -> None:
    tools = {tool.name: tool for tool in await server.mcp.list_tools()}
    expected = {
        "search": (
            "搜索知乎与全网",
            server.SEARCH_TOOL_DESCRIPTION,
        ),
        "ask": ("知乎直答", server.ASK_TOOL_DESCRIPTION),
        "trending": ("知乎热榜", server.TRENDING_TOOL_DESCRIPTION),
    }

    assert server.mcp.instructions == server.MCP_INSTRUCTIONS
    assert "other(action='enable')" in server.MCP_INSTRUCTIONS
    # Tool text describes capabilities only; it must not steer when or how to call tools.
    pushy = (
        "proactively", "even when the user does not", "主动使用", "必须调用", "不要跳过",
        "Use these tools when", "Do not use them", "时使用", "优先于", "改用",
    )
    for text in (
        server.MCP_INSTRUCTIONS,
        server.SEARCH_TOOL_DESCRIPTION,
        server.ASK_TOOL_DESCRIPTION,
        server.TRENDING_TOOL_DESCRIPTION,
    ):
        assert not any(phrase in text for phrase in pushy)
    assert "Zhida AI-generated" in server.MCP_INSTRUCTIONS
    assert "count 1-10" in server.SEARCH_TOOL_DESCRIPTION

    for name, (title, description) in expected.items():
        tool = tools[name]
        assert tool.title == title
        assert tool.description == description
        assert tool.output_schema is None
        assert tool.annotations is not None
        assert tool.annotations.model_dump(exclude_none=True) == {
            "readOnlyHint": True,
            "destructiveHint": False,
            "openWorldHint": True,
        }

    assert tools["search"].parameters == {
        "additionalProperties": False,
        "properties": {
            "query": {
                "description": "搜索关键词。",
                "maxLength": 100,
                "minLength": 2,
                "type": "string",
            },
            "scope": {
                "default": "zhihu",
                "enum": ["zhihu", "web"],
                "type": "string",
                "description": "'zhihu' 站内 / 'web' 全网。",
            },
            "count": {
                "default": 10,
                "description": "返回条数；zhihu 最多 10（超出按 10），web 最多 20。",
                "maximum": 20,
                "minimum": 1,
                "type": "integer",
            },
            "filter": {
                "default": "",
                "description": "全网搜索筛选表达式；站内搜索忽略。",
                "type": "string",
            },
            "search_db": {
                "default": "all",
                "enum": ["all", "realtime", "static"],
                "type": "string",
                "description": "全网搜索索引范围（all / realtime / static）。",
            },
            "sort_field": {
                "anyOf": [
                    {
                        "enum": [
                            "CommentCount",
                            "VoteUpCount",
                            "EditTime",
                            "CreateTime",
                        ],
                        "type": "string",
                    },
                    {"type": "null"},
                ],
                "default": None,
                "description": (
                    "知乎站内搜索排序字段：CommentCount 评论数、VoteUpCount 赞同数、"
                    "EditTime 发布时间、CreateTime 创建时间。仅 scope='zhihu' 生效。"
                ),
            },
            "sort_order": {
                "anyOf": [
                    {"enum": ["asc", "desc", "none"], "type": "string"},
                    {"type": "null"},
                ],
                "default": None,
                "description": (
                    "排序方向：asc 升序、desc 降序（默认）、none 只过滤并保留原排序。"
                    "必须配合 sort_field 使用。"
                ),
            },
            "sort_min": {
                "anyOf": [
                    {"minimum": 0, "type": "integer"},
                    {"type": "null"},
                ],
                "default": None,
                "description": (
                    "排序字段的过滤下界（含）；时间字段用秒级 Unix 时间戳。"
                    "必须配合 sort_field 使用。"
                ),
            },
            "sort_max": {
                "anyOf": [
                    {"minimum": 0, "type": "integer"},
                    {"type": "null"},
                ],
                "default": None,
                "description": (
                    "排序字段的过滤上界（含）；时间字段用秒级 Unix 时间戳。"
                    "必须配合 sort_field 使用。"
                ),
            },
        },
        "required": ["query"],
        "type": "object",
    }
    assert tools["ask"].parameters == {
        "additionalProperties": False,
        "properties": {
            "query": {
                "description": "问题内容。",
                "minLength": 1,
                "type": "string",
            },
            "model": {
                "default": "fast",
                "enum": ["fast", "thinking", "agent"],
                "type": "string",
                "description": "模型档位（fast / thinking / agent）。",
            },
        },
        "required": ["query"],
        "type": "object",
    }
    assert tools["trending"].parameters == {
        "additionalProperties": False,
        "properties": {
            "limit": {
                "default": 30,
                "description": "热榜条数。",
                "maximum": 30,
                "minimum": 1,
                "type": "integer",
            }
        },
        "type": "object",
    }


def test_mcp_tool_profiles_and_custom_allowlist(monkeypatch) -> None:
    monkeypatch.delenv("ZHIHU_MCP_TOOLS", raising=False)
    assert server.resolve_mcp_tool_names() == server.SEARCH_MCP_TOOL_NAMES

    monkeypatch.setenv("ZHIHU_MCP_TOOLS", "search,other")
    # ``search`` 解析为档位（搜索三件套），与 other 取并集。
    assert server.resolve_mcp_tool_names() == frozenset(
        {"search", "ask", "trending", "other"}
    )
    # An explicit CLI value wins over the environment selection.
    assert server.resolve_mcp_tool_names("compact") == server.CORE_MCP_TOOL_NAMES
    assert server.resolve_mcp_tool_names("full") == server.ALL_MCP_TOOL_NAMES
    assert server.resolve_mcp_tool_names("ask,trending") == frozenset(
        {"ask", "trending"}
    )


def test_default_search_profile_has_three_tools_and_no_other() -> None:
    names = server.resolve_mcp_tool_names("search")
    assert names == frozenset({"search", "ask", "trending"})
    assert "other" not in names
    assert server.resolve_mcp_tool_names("research") == frozenset(
        {"search", "ask", "trending", "research", "research_render"}
    )
    assert "other" not in server.resolve_mcp_tool_names("research")


def test_search_and_research_names_expand_as_profiles() -> None:
    """``search`` 与 ``research`` 同时是档位名和工具名，解析时一律按档位处理。"""
    assert server.resolve_mcp_tool_names("search,pdf_status") == frozenset(
        {"search", "ask", "trending", "pdf_status"}
    )
    assert server.resolve_mcp_tool_names("research,quota") == frozenset(
        {"search", "ask", "trending", "research", "research_render", "quota"}
    )


def test_unknown_selection_lists_profile_names_only_as_profiles() -> None:
    with pytest.raises(ValueError) as excinfo:
        server.resolve_mcp_tool_names("typo")
    profiles, tools = str(excinfo.value).split("可用工具：")
    assert "search" in profiles and "research" in profiles
    listed_tools = set(tools.split(", "))
    assert "ask" in listed_tools
    assert not listed_tools & {"search", "research"}


def test_capability_profiles_add_one_group_to_the_core_set() -> None:
    assert server.resolve_mcp_tool_names("knowledge") == (
        server.CORE_MCP_TOOL_NAMES | server.KNOWLEDGE_MCP_TOOL_NAMES
    )
    assert server.resolve_mcp_tool_names("user") == (
        server.CORE_MCP_TOOL_NAMES | server.USER_MCP_TOOL_NAMES
    )
    assert server.resolve_mcp_tool_names("office") == (
        server.CORE_MCP_TOOL_NAMES | server.OFFICE_MCP_TOOL_NAMES
    )
    assert server.resolve_mcp_tool_names("questions") == (
        server.CORE_MCP_TOOL_NAMES | server.QUESTION_MCP_TOOL_NAMES
    )
    assert server.resolve_mcp_tool_names("creator") == (
        server.CORE_MCP_TOOL_NAMES | server.CREATOR_MCP_TOOL_NAMES
    )


def test_profiles_and_tool_names_can_be_mixed_and_unioned() -> None:
    assert server.resolve_mcp_tool_names("knowledge,user") == (
        server.CORE_MCP_TOOL_NAMES
        | server.KNOWLEDGE_MCP_TOOL_NAMES
        | server.USER_MCP_TOOL_NAMES
    )
    assert server.resolve_mcp_tool_names("compact,knowledge_search") == (
        server.CORE_MCP_TOOL_NAMES | {"knowledge_search"}
    )
    assert server.resolve_mcp_tool_names("knowledge,office") == (
        server.CORE_MCP_TOOL_NAMES
        | server.KNOWLEDGE_MCP_TOOL_NAMES
        | server.OFFICE_MCP_TOOL_NAMES
    )


def test_capability_groups_partition_the_optional_tools() -> None:
    groups = (
        server.USER_MCP_TOOL_NAMES,
        server.QUESTION_MCP_TOOL_NAMES,
        server.CREATOR_MCP_TOOL_NAMES,
        server.KNOWLEDGE_MCP_TOOL_NAMES,
        server.OFFICE_MCP_TOOL_NAMES,
        server.ACCOUNT_MCP_TOOL_NAMES,
        server.RESEARCH_MCP_TOOL_NAMES,
    )
    assert set().union(*groups) == server.OPTIONAL_MCP_TOOL_NAMES
    assert sum(len(group) for group in groups) == len(server.OPTIONAL_MCP_TOOL_NAMES)


def test_profile_name_collisions_are_limited_to_self_including_profiles() -> None:
    # Profile lookup wins while parsing. ``search`` and ``research`` are both
    # profile names and tool names; each profile contains its eponymous tool,
    # so parsing them as profiles never hides a tool. Any other collision
    # would shadow a tool and is not allowed.
    collisions = set(server.MCP_TOOL_PROFILES) & server.ALL_MCP_TOOL_NAMES
    assert collisions == {"search", "research"}
    for name in collisions:
        assert name in server.MCP_TOOL_PROFILES[name]


@pytest.mark.parametrize("selection", ["", "search,unknown"])
def test_invalid_mcp_tool_selection_fails(selection: str) -> None:
    with pytest.raises(ValueError):
        server.resolve_mcp_tool_names(selection)


def test_stdio_server_disables_unicode_banner() -> None:
    with (
        patch.object(server.mcp, "run") as run,
        patch.object(server, "aclose_all", new=AsyncMock()),
    ):
        server.main("compact")

    run.assert_called_once_with(transport="stdio", show_banner=False)


@pytest.mark.asyncio
async def test_compact_profile_hides_optional_tools() -> None:
    server.configure_mcp_tools("compact")
    tools = await server.mcp.list_tools()
    assert {tool.name for tool in tools} == server.CORE_MCP_TOOL_NAMES

    with pytest.raises(NotFoundError):
        await server.mcp.call_tool("user_contents", {})


@pytest.mark.asyncio
async def test_search_profile_shows_only_three_tools_without_other() -> None:
    """默认 search 档位只展示三个搜索工具，other 不在列表中。"""
    server.configure_mcp_tools("search")
    tools = await server.mcp.list_tools()
    assert {tool.name for tool in tools} == {"search", "ask", "trending"}

    with pytest.raises(NotFoundError):
        await server.mcp.call_tool("other", {})


@pytest.mark.asyncio
async def test_research_profile_adds_research_tools_without_other() -> None:
    server.configure_mcp_tools("research")
    tools = await server.mcp.list_tools()
    assert {tool.name for tool in tools} == {
        "search",
        "ask",
        "trending",
        "research",
        "research_render",
    }


@pytest.mark.asyncio
async def test_search_web_scope_rejects_sort_field() -> None:
    """scope='web' 传 sort_field 必须报错，不能静默忽略。"""
    with patch.object(server, "_get_client", return_value=object()):
        result = await server.search(
            query="测试排序",
            scope="web",
            sort_field="VoteUpCount",
        )

    assert result.is_error is True
    assert "scope='zhihu'" in result.content[0].text


@pytest.mark.asyncio
async def test_search_web_scope_rejects_sort_order_alone() -> None:
    """scope='web' 只传 sort_order 也必须报错，不能静默忽略。"""
    with patch.object(server, "_get_client", return_value=object()):
        result = await server.search(
            query="测试排序", scope="web", sort_order="asc"
        )

    assert result.is_error is True
    assert "scope='zhihu'" in result.content[0].text


@pytest.mark.asyncio
async def test_search_sort_bounds_require_sort_field() -> None:
    """传了 sort_min/sort_max 却没传 sort_field 必须报错。"""
    with patch.object(server, "_get_client", return_value=object()):
        result = await server.search(query="测试排序", sort_min=10)

    assert result.is_error is True
    assert "sort_field" in result.content[0].text


@pytest.mark.asyncio
async def test_search_passes_sort_arguments_to_commands() -> None:
    run_search = AsyncMock(
        return_value=CommandResult(success=True, data={"Items": []})
    )
    with (
        patch.object(server, "_get_client", return_value=object()),
        patch("zhihu_search.server.commands.run_search", new=run_search),
    ):
        result = await server.search(
            query="测试排序",
            sort_field="EditTime",
            sort_order="none",
            sort_min=1700000000,
        )

    assert result.is_error is False
    kwargs = run_search.await_args.kwargs
    assert kwargs["sort_field"] == "EditTime"
    assert kwargs["sort_order"] == "none"
    assert kwargs["sort_min"] == 1700000000
    assert kwargs["sort_max"] is None


@pytest.mark.asyncio
async def test_other_expands_and_collapses_optional_tools_per_session() -> None:
    server.configure_mcp_tools("compact")

    async with Client(server.mcp) as client:
        initial = {tool.name for tool in await client.list_tools()}
        assert initial == server.CORE_MCP_TOOL_NAMES

        enabled = await client.call_tool("other", {"action": "enable"})
        assert enabled.is_error is False
        expanded = {tool.name for tool in await client.list_tools()}
        assert expanded == server.ALL_MCP_TOOL_NAMES

        with patch.object(server, "_get_client", side_effect=_mock_credentials_error):
            low_frequency = await client.call_tool(
                "user_contents",
                {},
                raise_on_error=False,
            )
        assert low_frequency.is_error is True
        assert "未找到" in low_frequency.content[0].text

        disabled = await client.call_tool("other", {"action": "disable"})
        assert disabled.is_error is False
        collapsed = {tool.name for tool in await client.list_tools()}
        assert collapsed == server.CORE_MCP_TOOL_NAMES


@pytest.mark.asyncio
async def test_other_visibility_isolated_between_sessions() -> None:
    server.configure_mcp_tools("compact")

    async with Client(server.mcp) as first, Client(server.mcp) as second:
        await first.call_tool("other", {"action": "enable"})
        first_names = {tool.name for tool in await first.list_tools()}
        second_names = {tool.name for tool in await second.list_tools()}

    assert first_names == server.ALL_MCP_TOOL_NAMES
    assert second_names == server.CORE_MCP_TOOL_NAMES


@pytest.mark.asyncio
async def test_custom_allowlist_cannot_be_broadened_by_other() -> None:
    # 纯工具名（不含档位名）是严格 allowlist，other 不能展开列表外工具。
    server.configure_mcp_tools("ask,other")

    async with Client(server.mcp) as client:
        await client.call_tool("other", {"action": "enable"})
        after_enable = {tool.name for tool in await client.list_tools()}
        await client.call_tool("other", {"action": "disable"})
        after_disable = {tool.name for tool in await client.list_tools()}

    assert after_enable == {"ask", "other"}
    assert after_disable == {"ask", "other"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "selection,startup",
    [
        ("search,other,pdf_status", {"search", "ask", "trending", "other", "pdf_status"}),
        (
            "research,other",
            {"search", "ask", "trending", "research", "research_render", "other"},
        ),
    ],
)
async def test_profiles_without_other_keep_explicit_other_strict(selection, startup) -> None:
    """search/research 档位不含 other；显式加上的 other 不能越过启动集合。"""
    server.configure_mcp_tools(selection)

    async with Client(server.mcp) as client:
        assert {tool.name for tool in await client.list_tools()} == startup
        await client.call_tool("other", {"action": "enable"})
        assert {tool.name for tool in await client.list_tools()} == startup


@pytest.mark.asyncio
async def test_capability_profile_still_lets_other_reveal_every_tool() -> None:
    server.configure_mcp_tools("knowledge")

    async with Client(server.mcp) as client:
        start = {tool.name for tool in await client.list_tools()}
        assert start == server.CORE_MCP_TOOL_NAMES | server.KNOWLEDGE_MCP_TOOL_NAMES

        await client.call_tool("other", {"action": "enable"})
        assert {
            tool.name for tool in await client.list_tools()
        } == server.ALL_MCP_TOOL_NAMES


@pytest.mark.asyncio
async def test_mixing_a_profile_with_a_tool_name_keeps_profile_semantics() -> None:
    server.configure_mcp_tools("compact,knowledge_search")

    async with Client(server.mcp) as client:
        assert {tool.name for tool in await client.list_tools()} == (
            server.CORE_MCP_TOOL_NAMES | {"knowledge_search"}
        )
        await client.call_tool("other", {"action": "enable"})
        assert {
            tool.name for tool in await client.list_tools()
        } == server.ALL_MCP_TOOL_NAMES


@pytest.mark.asyncio
async def test_other_only_toggles_optional_tools_in_custom_allowlist() -> None:
    # 纯工具名严格 allowlist：other 只能在已允许的名称内展开或收起。
    allowed = {"ask", "other", "pdf_status"}
    server.configure_mcp_tools(",".join(sorted(allowed)))

    async with Client(server.mcp) as client:
        assert {tool.name for tool in await client.list_tools()} == allowed
        await client.call_tool("other", {"action": "disable"})
        assert {tool.name for tool in await client.list_tools()} == {
            "ask",
            "other",
        }
        await client.call_tool("other", {"action": "enable"})
        assert {tool.name for tool in await client.list_tools()} == allowed


@pytest.mark.asyncio
async def test_other_reset_restores_full_startup_profile() -> None:
    server.configure_mcp_tools("full")

    async with Client(server.mcp) as client:
        await client.call_tool("other", {"action": "disable"})
        assert {
            tool.name for tool in await client.list_tools()
        } == server.CORE_MCP_TOOL_NAMES

        await client.call_tool("other", {"action": "reset"})
        assert {
            tool.name for tool in await client.list_tools()
        } == server.ALL_MCP_TOOL_NAMES


@pytest.mark.asyncio
async def test_user_contents_returns_structured_error_on_missing_creds() -> None:
    with patch.object(server, "_get_client", side_effect=_mock_credentials_error):
        result = await server.user_contents()

    assert isinstance(result, ToolResult)
    assert result.is_error is True
    assert "未找到" in result.content[0].text


@pytest.mark.asyncio
async def test_pdf_create_returns_structured_error_on_missing_creds() -> None:
    with patch.object(server, "_get_client", side_effect=_mock_credentials_error):
        result = await server.pdf_create(file_id="file_x")

    assert isinstance(result, ToolResult)
    assert result.is_error is True
    assert "未找到" in result.content[0].text


@pytest.mark.asyncio
async def test_fastmcp_call_preserves_error_status() -> None:
    """Regression: returning a dict made FastMCP report protocol success."""
    with patch.object(server, "_get_client", side_effect=_mock_credentials_error):
        result = await server.mcp.call_tool("search", {"query": "测试"})

    assert result.is_error is True
    assert "未找到" in result.content[0].text


@pytest.mark.asyncio
async def test_configured_oauth_user_is_resolved_server_side(
    monkeypatch,
) -> None:
    monkeypatch.setenv("ZHIHU_OAUTH_TOKEN", "server-side-token")
    fake_client = object()
    run_user_contents = AsyncMock(
        return_value=CommandResult(success=True, data={"Items": []})
    )
    with (
        patch.object(server, "_get_client", return_value=fake_client),
        patch(
            "zhihu_search.server.commands.run_user_contents",
            new=run_user_contents,
        ),
    ):
        result = await server.user_contents(use_configured_oauth_user=True)

    assert result.is_error is False
    kwargs = run_user_contents.await_args.kwargs
    assert kwargs["oauth_token"] == "server-side-token"
    assert kwargs["client"] is fake_client


@pytest.mark.asyncio
async def test_configured_oauth_user_requires_environment_token(
    monkeypatch,
) -> None:
    monkeypatch.delenv("ZHIHU_OAUTH_TOKEN", raising=False)
    with patch.object(server, "_get_client", return_value=object()):
        result = await server.user_contents(use_configured_oauth_user=True)

    assert result.is_error is True
    assert "ZHIHU_OAUTH_TOKEN" in result.content[0].text
