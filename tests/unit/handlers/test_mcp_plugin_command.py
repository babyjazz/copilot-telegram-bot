"""Unit tests for /mcp and /plugin list commands."""

from unittest.mock import AsyncMock, MagicMock, patch


def _patches(mock_service):
    return (
        patch("src.handlers.commands.service", mock_service),
        patch("src.handlers.utils.service", mock_service),
        patch("src.handlers.utils.ALLOWED_USER_ID", 12345),
    )


def _capture(mock_update):
    sent = MagicMock()
    sent.edit_text = AsyncMock()
    mock_update.message.reply_text = AsyncMock(return_value=sent)
    return sent


class TestMcp:
    async def test_lists_servers(self, mock_update, mock_context, mock_service):
        mock_service.project_selected = True
        mock_service.list_mcp_servers = AsyncMock(return_value=[
            {"name": "jira", "status": "connected", "error": None, "source": "user"},
            {"name": "broken", "status": "failed", "error": "boom", "source": "workspace"},
        ])
        sent = _capture(mock_update)
        with _patches(mock_service)[0], _patches(mock_service)[1], _patches(mock_service)[2]:
            from src.handlers.commands import mcp_command
            await mcp_command(mock_update, mock_context)
        out = sent.edit_text.call_args[0][0]
        assert "jira" in out and "broken" in out and "boom" in out
        assert "(2)" in out

    async def test_empty(self, mock_update, mock_context, mock_service):
        mock_service.project_selected = True
        mock_service.list_mcp_servers = AsyncMock(return_value=[])
        sent = _capture(mock_update)
        with _patches(mock_service)[0], _patches(mock_service)[1], _patches(mock_service)[2]:
            from src.handlers.commands import mcp_command
            await mcp_command(mock_update, mock_context)
        assert "No MCP servers" in sent.edit_text.call_args[0][0]


class TestPlugin:
    async def test_lists_plugins(self, mock_update, mock_context, mock_service):
        mock_service.project_selected = True
        mock_service.list_plugins = AsyncMock(return_value=[
            {"name": "ponytail", "enabled": True, "marketplace": "local", "version": "1.0"},
            {"name": "off", "enabled": False, "marketplace": "awesome", "version": None},
        ])
        sent = _capture(mock_update)
        with _patches(mock_service)[0], _patches(mock_service)[1], _patches(mock_service)[2]:
            from src.handlers.commands import plugin_command
            await plugin_command(mock_update, mock_context)
        out = sent.edit_text.call_args[0][0]
        assert "ponytail" in out and "v1.0" in out and "off" in out
        assert "✅" in out and "❌" in out
