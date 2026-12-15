"""CLI coverage for the expanded Zhihu API catalog."""

from __future__ import annotations

import json
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import AsyncMock, patch

import pytest

from zhihu_search import cli
from zhihu_search.commands import CommandResult
from zhihu_search.credentials import Credentials


def test_parser_accepts_user_contents_contract() -> None:
    args = cli._build_parser().parse_args(
        [
            "user-contents",
            "--content-type",
            "zvideo",
            "--offset",
            "next-20",
            "--limit",
            "25",
            "--sort-field",
            "like_count",
            "--sort-order",
            "asc",
            "--oauth-token",
            "oauth-x",
            "--format",
            "json",
        ]
    )
    assert args.command == "user-contents"
    assert args.content_type == "zvideo"
    assert args.offset == "next-20"
    assert args.limit == 25
    assert args.oauth_token == "oauth-x"


def test_parser_accepts_mcp_tool_profile() -> None:
    args = cli._build_parser().parse_args(["serve", "--tools", "search,other"])
    assert args.command == "serve"
    assert args.tools == "search,other"


def test_parser_accepts_search_sort_arguments() -> None:
    args = cli._build_parser().parse_args(
        [
            "search",
            "RAG 评测",
            "--sort-field",
            "VoteUpCount",
            "--sort-order",
            "none",
            "--sort-min",
            "10",
            "--sort-max",
            "100",
        ]
    )
    assert args.command == "search"
    assert args.sort_field == "VoteUpCount"
    assert args.sort_order == "none"
    assert args.sort_min == 10
    assert args.sort_max == 100


def test_search_sort_order_defaults_to_unset() -> None:
    args = cli._build_parser().parse_args(["search", "RAG 评测"])
    assert args.sort_order is None


def test_search_web_scope_with_sort_order_fails_without_request(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`--scope web --sort-order asc` 报错退出，不发全网搜索。"""
    client = AsyncMock()
    with patch.object(cli.commands, "_make_client", return_value=(client, False)):
        exit_code = cli.main(
            ["search", "RAG 评测", "--scope", "web", "--sort-order", "asc"]
        )

    assert exit_code != 0
    assert "scope='zhihu'" in capsys.readouterr().err
    client.global_search.assert_not_awaited()


def test_search_sort_arguments_reach_run_search() -> None:
    """CLI 把排序参数交给 commands.run_search 组装。"""
    captured = {}

    async def fake_run_search(**kwargs):
        captured.update(kwargs)
        return CommandResult(success=True, data={"Items": []})

    with patch.object(cli.commands, "run_search", new=fake_run_search):
        exit_code = cli.main(
            [
                "search",
                "RAG 评测",
                "--sort-field",
                "EditTime",
                "--sort-order",
                "none",
                "--sort-min",
                "1697408000",
            ]
        )

    assert exit_code == 0
    assert captured["sort_field"] == "EditTime"
    assert captured["sort_order"] == "none"
    assert captured["sort_min"] == 1697408000
    assert captured["sort_max"] is None


def test_parser_accepts_official_quota_filter() -> None:
    args = cli._build_parser().parse_args(
        [
            "quota",
            "--api-id",
            "knowledge",
            "--api-id",
            "tools",
            "--format",
            "json",
        ]
    )
    assert args.command == "quota"
    assert args.api_ids == ["knowledge", "tools"]
    assert args.format == "json"


def test_install_skill_defaults_to_global_codex(capsys) -> None:
    with (
        patch.object(cli.shutil, "which", return_value="npx.cmd"),
        patch.object(
            cli.subprocess,
            "run",
            return_value=CompletedProcess([], 0),
        ) as run,
    ):
        exit_code = cli.main(["install-skill"])

    assert exit_code == 0
    run.assert_called_once_with(
        [
            "npx.cmd",
            "--yes",
            "skills",
            "add",
            "klarkxy/zhihu-search",
            "--skill",
            "zhihu-search",
            "--global",
            "--agent",
            "codex",
            "--yes",
        ],
        check=False,
    )
    assert "Skill 已安装" in capsys.readouterr().out


def test_install_skill_supports_project_multiple_agents_and_copy() -> None:
    with (
        patch.object(cli.shutil, "which", return_value="/usr/bin/npx"),
        patch.object(
            cli.subprocess,
            "run",
            return_value=CompletedProcess([], 0),
        ) as run,
    ):
        exit_code = cli.main(
            [
                "install-skill",
                "--project",
                "--agent",
                "codex",
                "--agent",
                "claude-code",
                "--copy",
            ]
        )

    assert exit_code == 0
    command = run.call_args.args[0]
    assert "--global" not in command
    assert command[-6:] == [
        "--agent",
        "codex",
        "--agent",
        "claude-code",
        "--copy",
        "--yes",
    ]


def test_install_skill_reports_missing_npx(capsys) -> None:
    with patch.object(cli.shutil, "which", return_value=None):
        exit_code = cli.main(["install-skill"])

    assert exit_code == 1
    assert "找不到 npx" in capsys.readouterr().err


def test_install_skill_normalizes_npx_failure_code(capsys) -> None:
    with (
        patch.object(cli.shutil, "which", return_value="npx"),
        patch.object(
            cli.subprocess,
            "run",
            return_value=CompletedProcess([], 7),
        ),
    ):
        exit_code = cli.main(["install-skill"])

    assert exit_code == 2
    assert "退出码 7" in capsys.readouterr().err


def test_serve_passes_tool_selection_to_server() -> None:
    with patch("zhihu_search.server.main") as server_main:
        exit_code = cli.main(["serve", "--tools", "full"])

    assert exit_code == 0
    server_main.assert_called_once_with(tool_selection="full")


def test_serve_reports_invalid_tool_selection(capsys) -> None:
    with patch(
        "zhihu_search.server.main",
        side_effect=ValueError("未知 MCP 工具：missing"),
    ):
        exit_code = cli.main(["serve", "--tools", "missing"])

    assert exit_code == 2
    assert "MCP 工具配置错误" in capsys.readouterr().err


def test_check_token_never_prints_secret_or_credentials_path(
    tmp_path: Path, capsys
) -> None:
    secret = "zh-super-secret-value"
    credentials_path = tmp_path / "credentials.json"
    creds = Credentials(
        access_secret=secret,
        source="file",
        path=credentials_path,
    )

    with patch.object(cli.credentials, "load", return_value=creds):
        exit_code = cli.main(["--check-token"])

    output = capsys.readouterr().out
    assert exit_code == 0
    assert output == "OK  Access Secret 已配置（来源：file）\n"
    assert secret not in output
    assert secret[:4] not in output
    assert secret[-2:] not in output
    assert str(credentials_path) not in output


def test_parser_accepts_knowledge_search_contract() -> None:
    args = cli._build_parser().parse_args(
        [
            "knowledge-search",
            "退款规则",
            "--knowledge-base-id",
            "7526",
            "--recall-scope",
            "personal",
            "--limit",
            "8",
            "--format",
            "json",
        ]
    )
    assert args.command == "knowledge-search"
    assert args.knowledge_base_ids == ["7526"]
    assert args.recall_scopes == ["personal"]
    assert args.limit == 8


def test_parser_accepts_question_and_creator_commands() -> None:
    parser = cli._build_parser()
    recommendations = parser.parse_args(
        ["question-recommendations", "--query", "AI Agent", "--count", "8"]
    )
    assert recommendations.query == "AI Agent"
    assert recommendations.count == 8

    profile = parser.parse_args(["question-recommendations"])
    assert profile.query == ""

    comments = parser.parse_args(
        [
            "user-content-comments",
            "https://www.zhihu.com/pin/9",
            "--order",
            "ascending",
            "--offset",
            "20",
        ]
    )
    assert comments.order == "ascending"
    assert comments.offset == "20"

    stats = parser.parse_args(
        [
            "creator-account-stats",
            "--content-type",
            "pin",
            "--start-date",
            "2026-09-01",
            "--end-date",
            "2026-09-08",
            "--format",
            "json",
        ]
    )
    assert stats.content_type == "pin"
    assert stats.start_date == "2026-09-01"


def test_question_recommendations_json_dispatch(capsys) -> None:
    run_question_recommendations = AsyncMock(
        return_value=CommandResult(success=True, data={"Items": []})
    )
    with patch.object(
        cli.commands,
        "run_question_recommendations",
        new=run_question_recommendations,
    ):
        exit_code = cli.main(
            ["question-recommendations", "--format", "json"]
        )

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["kind"] == "question_recommendations"
    assert run_question_recommendations.await_args.kwargs["query"] is None


def test_parser_requires_one_favlist_identifier() -> None:
    parser = cli._build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["favlist-contents"])
    with pytest.raises(SystemExit):
        parser.parse_args(
            ["favlist-contents", "--url-token", "1", "--id", "2"]
        )


def test_user_contents_json_dispatch(capsys) -> None:
    run_user_contents = AsyncMock(
        return_value=CommandResult(
            success=True,
            data={"Items": [], "Paging": {"IsEnd": True, "Totals": 0}},
        )
    )
    with patch.object(cli.commands, "run_user_contents", new=run_user_contents):
        exit_code = cli.main(
            [
                "user-contents",
                "--content-type",
                "answer",
                "--offset",
                "20",
                "--oauth-token",
                "oauth-x",
                "--format",
                "json",
            ]
        )

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["kind"] == "user_contents"
    kwargs = run_user_contents.await_args.kwargs
    assert kwargs["content_type"] == "answer"
    assert kwargs["offset"] == "20"
    assert kwargs["oauth_token"] == "oauth-x"


def test_quota_json_dispatch_uses_official_endpoint(capsys) -> None:
    run_quota = AsyncMock(
        return_value=CommandResult(
            success=True,
            data=[
                {
                    "APIID": "knowledge",
                    "APIName": "知识库",
                    "TotalQuota": 500,
                    "TotalUsed": 12,
                    "RemainingQuota": 488,
                }
            ],
        )
    )
    with patch.object(cli.commands, "run_quota", new=run_quota):
        exit_code = cli.main(
            ["quota", "--api-id", "knowledge", "--format", "json"]
        )

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["kind"] == "quota"
    assert payload["data"][0]["RemainingQuota"] == 488
    assert "quota" not in payload
    run_quota.assert_awaited_once_with(api_ids=["knowledge"])


def test_legacy_quota_flag_now_queries_official_quota(capsys) -> None:
    run_quota = AsyncMock(
        return_value=CommandResult(success=True, data=[])
    )
    with patch.object(cli.commands, "run_quota", new=run_quota):
        exit_code = cli.main(["--quota"])

    assert exit_code == 0
    assert "官方额度列表为空" in capsys.readouterr().out
    run_quota.assert_awaited_once_with()


def test_knowledge_upload_dispatches_local_path(capsys) -> None:
    run_knowledge_upload = AsyncMock(
        return_value=CommandResult(
            success=True,
            data={"RecallContentID": "recall-1"},
        )
    )
    with patch.object(
        cli.commands, "run_knowledge_upload", new=run_knowledge_upload
    ):
        exit_code = cli.main(
            [
                "knowledge-upload",
                "notes.md",
                "--knowledge-base-id",
                "7526",
                "--format",
                "json",
            ]
        )

    assert exit_code == 0
    assert json.loads(capsys.readouterr().out)["kind"] == "knowledge_upload"
    kwargs = run_knowledge_upload.await_args.kwargs
    assert kwargs["file_path"] == "notes.md"
    assert kwargs["knowledge_base_id"] == "7526"


def test_pdf_upload_dispatches_local_path(capsys) -> None:
    run_pdf_upload = AsyncMock(
        return_value=CommandResult(
            success=True,
            data={"file_id": "file_123"},
        )
    )
    with patch.object(cli.commands, "run_pdf_upload", new=run_pdf_upload):
        exit_code = cli.main(["pdf-upload", "example.pdf", "--format", "json"])

    assert exit_code == 0
    assert json.loads(capsys.readouterr().out)["data"]["file_id"] == "file_123"
    assert run_pdf_upload.await_args.kwargs["file_path"] == "example.pdf"


def test_oauth_url_uses_documented_parameter_names(capsys) -> None:
    exit_code = cli.main(
        [
            "oauth-url",
            "app 1",
            "https://example.com/callback?a=1",
        ]
    )
    output = capsys.readouterr().out.strip()
    assert exit_code == 0
    assert output.startswith("https://openapi.zhihu.com/authorize?")
    assert "app_id=app+1" in output
    assert "redirect_uri=https%3A%2F%2Fexample.com%2Fcallback%3Fa%3D1" in output
    assert "response_type=code" in output
    assert "state=" not in output
    assert "scope=" not in output


def test_oauth_token_prefers_environment_app_key(monkeypatch, capsys) -> None:
    monkeypatch.setenv("ZHIHU_OAUTH_APP_KEY", "secret-from-env")
    exchange = AsyncMock(
        return_value={
            "access_token": "oauth-token",
            "token_type": "Bearer",
            "expires_in": 3600,
        }
    )
    with patch("zhihu_search.oauth.exchange_access_token", new=exchange):
        exit_code = cli.main(
            [
                "oauth-token",
                "app-id",
                "https://example.com/callback",
                "authorization-code",
            ]
        )

    assert exit_code == 0
    assert json.loads(capsys.readouterr().out)["access_token"] == "oauth-token"
    assert exchange.await_args.kwargs["app_key"] == "secret-from-env"


def test_oauth_token_fails_cleanly_without_app_key(monkeypatch, capsys) -> None:
    monkeypatch.delenv("ZHIHU_OAUTH_APP_KEY", raising=False)
    exit_code = cli.main(
        [
            "oauth-token",
            "app-id",
            "https://example.com/callback",
            "authorization-code",
        ]
    )
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "ZHIHU_OAUTH_APP_KEY" in captured.err
