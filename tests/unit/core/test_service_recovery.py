"""Unit tests for broken-pipe recovery + retry logic in CopilotService.chat()."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.core.service import CopilotService


@pytest.fixture
def svc():
    """Minimal CopilotService wired for chat() recovery tests."""
    with patch.object(CopilotService, "__init__", lambda self: None):
        s = CopilotService()
    s._chat_lock = asyncio.Lock()
    s._cancelled = False
    s._is_running = True
    s.session = MagicMock()
    s.session.session_id = "sdk-abc"
    s.session.send_and_wait = AsyncMock()
    s.client = MagicMock()
    s.current_callback = None
    s.interaction_callback = None
    s.completion_callback = None
    s.start = AsyncMock()
    s._recover_connection = AsyncMock()
    return s


# ── _is_dead_connection_error ────────────────────────────────────────


class TestIsDeadConnectionError:
    def test_broken_pipe_error(self):
        assert CopilotService._is_dead_connection_error(BrokenPipeError(32, "Broken pipe"))

    def test_oserror_epipe(self):
        assert CopilotService._is_dead_connection_error(OSError(32, "Broken pipe"))

    def test_connection_reset(self):
        assert CopilotService._is_dead_connection_error(ConnectionResetError())

    def test_message_match(self):
        assert CopilotService._is_dead_connection_error(RuntimeError("write failed: Broken pipe"))

    def test_nested_in_exception_group(self):
        eg = ExceptionGroup("boom", [ValueError("x"), BrokenPipeError(32, "Broken pipe")])
        assert CopilotService._is_dead_connection_error(eg)

    def test_nested_in_cause(self):
        err = RuntimeError("send failed")
        err.__cause__ = BrokenPipeError(32, "Broken pipe")
        assert CopilotService._is_dead_connection_error(err)

    def test_unrelated_error_false(self):
        assert not CopilotService._is_dead_connection_error(ValueError("nope"))

    def test_unrelated_oserror_false(self):
        assert not CopilotService._is_dead_connection_error(OSError(2, "No such file"))


# ── chat() recovery + retry ──────────────────────────────────────────


class TestChatRecovery:
    async def test_broken_pipe_triggers_recover_and_retry(self, svc):
        svc.session.send_and_wait = AsyncMock(
            side_effect=[BrokenPipeError(32, "Broken pipe"), None]
        )

        await svc.chat("hello")

        svc._recover_connection.assert_awaited_once()
        assert svc.session.send_and_wait.await_count == 2

    async def test_retry_uses_session_after_recovery(self, svc):
        """After recovery the message is re-sent on the (possibly new) session."""
        new_session = MagicMock()
        new_session.send_and_wait = AsyncMock()

        async def _swap_session():
            svc.session = new_session

        svc._recover_connection = AsyncMock(side_effect=_swap_session)
        svc.session.send_and_wait = AsyncMock(side_effect=BrokenPipeError(32, "Broken pipe"))

        await svc.chat("hi", attachments=[{"a": 1}])

        svc._recover_connection.assert_awaited_once()
        new_session.send_and_wait.assert_awaited_once()
        assert new_session.send_and_wait.await_args.kwargs["attachments"] == [{"a": 1}]

    async def test_non_connection_error_does_not_recover(self, svc):
        svc.session.send_and_wait = AsyncMock(side_effect=ValueError("bad input"))

        with pytest.raises(ValueError):
            await svc.chat("hello")

        svc._recover_connection.assert_not_awaited()

    async def test_cancelled_broken_pipe_not_recovered(self, svc):
        """A broken pipe during a user cancel should not trigger recovery."""
        def _fail(*a, **k):
            svc._cancelled = True
            raise BrokenPipeError(32, "Broken pipe")

        svc.session.send_and_wait = AsyncMock(side_effect=_fail)

        with pytest.raises(BrokenPipeError):
            await svc.chat("hello")

        svc._recover_connection.assert_not_awaited()

    async def test_success_first_try_no_recovery(self, svc):
        await svc.chat("hello")

        svc._recover_connection.assert_not_awaited()
        svc.session.send_and_wait.assert_awaited_once()

    async def test_retry_failure_propagates(self, svc):
        """If the retry after recovery also fails, the error propagates."""
        svc.session.send_and_wait = AsyncMock(
            side_effect=[BrokenPipeError(32, "Broken pipe"), RuntimeError("still dead")]
        )

        with pytest.raises(RuntimeError, match="still dead"):
            await svc.chat("hello")

        svc._recover_connection.assert_awaited_once()


# ── _recover_connection ──────────────────────────────────────────────


class TestRecoverConnection:
    @pytest.fixture
    def rsvc(self):
        with patch.object(CopilotService, "__init__", lambda self: None):
            s = CopilotService()
        s.session = MagicMock()
        s.session.session_id = "sdk-xyz"
        s._is_running = True
        s.client = MagicMock()
        s.client.force_stop = AsyncMock()
        s._build_client = MagicMock(return_value=MagicMock())
        s._ensure_client_running = AsyncMock()
        s._attach_session_unlocked = AsyncMock()
        s._create_session = AsyncMock()
        return s

    async def test_resumes_existing_session(self, rsvc):
        old_client = rsvc.client
        await rsvc._recover_connection()

        old_client.force_stop.assert_awaited_once()
        rsvc._build_client.assert_called_once()
        rsvc._ensure_client_running.assert_awaited_once()
        rsvc._attach_session_unlocked.assert_awaited_once_with("sdk-xyz")
        rsvc._create_session.assert_not_awaited()
        assert rsvc._is_running is False  # reset before restart

    async def test_falls_back_to_fresh_session_on_resume_failure(self, rsvc):
        rsvc._attach_session_unlocked = AsyncMock(side_effect=RuntimeError("cannot resume"))

        await rsvc._recover_connection()

        rsvc._attach_session_unlocked.assert_awaited_once()
        rsvc._create_session.assert_awaited_once()

    async def test_no_prior_session_creates_fresh(self, rsvc):
        rsvc.session = None

        await rsvc._recover_connection()

        rsvc._attach_session_unlocked.assert_not_awaited()
        rsvc._create_session.assert_awaited_once()

    async def test_force_stop_failure_is_tolerated(self, rsvc):
        rsvc.client.force_stop = AsyncMock(side_effect=RuntimeError("already dead"))

        await rsvc._recover_connection()

        rsvc._ensure_client_running.assert_awaited_once()
        rsvc._attach_session_unlocked.assert_awaited_once()
