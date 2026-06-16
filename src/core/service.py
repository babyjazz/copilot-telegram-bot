"""CopilotService — main orchestrator for the Copilot SDK integration.

Event handling lives in events.py (EventHandlerMixin).
Session lifecycle lives in session.py (SessionMixin).
"""

import os
import shutil
import asyncio
import re
import uuid
import logging
from pathlib import Path
from typing import Optional, List, Callable, Any, Dict

from copilot import CopilotClient, SubprocessConfig

from src.config import (
    WORKSPACE_PATH,
    GITHUB_TOKEN,
    DEFAULT_MODEL,
    INTERACTION_TIMEOUT,
)
from src.core.context import ctx
from src.core.git import get_git_info as _get_git_info
from src.core.filesystem import get_directory_listing, get_project_structure, get_project_stats
from src.core.usage import SessionUsageTracker, SessionInfo
from src.core.events import EventHandlerMixin
from src.core.session import SessionMixin

logger = logging.getLogger(__name__)



class _RequestWrapper:
    """Adapts SDK ask_user dict to an object with message/options/allowFreeform."""

    def __init__(self, req_dict: dict):
        self.message: str = req_dict.get("question", "")
        self.options: list = req_dict.get("choices", [])
        self.allowFreeform: bool = req_dict.get("allowFreeform", True)


class CopilotService(EventHandlerMixin, SessionMixin):
    """Singleton service wrapping the Copilot SDK client.

    Inherits:
      EventHandlerMixin  — SDK event routing (_handle_event, _on_* methods)
      SessionMixin       — lifecycle (start, stop, reset_session, change_model, etc.)
    """

    def __init__(self):
        # Initialize context root
        ctx.set_root(WORKSPACE_PATH)

        self.client = self._build_client(ctx.root_path)

        self.session = None  # type: ignore[assignment]
        self.session_id: str = str(uuid.uuid4())[:8]
        self._usage_unsubscribe: Optional[Callable] = None
        self.current_callback: Optional[Callable] = None
        self.interaction_callback: Optional[Callable] = None
        self.completion_callback: Optional[Callable] = None
        self.last_assistant_usage: Any = None
        self.last_session_usage: Any = None
        self.current_model: Optional[str] = DEFAULT_MODEL
        self.user_selected_model: Optional[str] = None
        self.current_reasoning_effort: Optional[str] = None
        self._models_cache: List[Dict[str, Any]] = []
        self._context_limits_cache: Dict[str, int] = {}
        self._is_running: bool = False
        self.project_selected: bool = False
        self.project_name: str = ""
        self._tool_call_names: Dict[str, str] = {}
        self.session_expired: bool = False
        self.session_end_callback: Optional[Callable[[str], Any]] = None
        self.current_mode: str = "interactive"  # "interactive", "plan", or "autopilot"
        self.current_agent: str | None = None  # name of the selected custom agent, or None

        # Session info from SDK events (single source of truth)
        self.session_info = SessionInfo()

        self._chat_lock = asyncio.Lock()
        self._cancelled = False  # Set by /cancel to signal abort to chat_handler
        self.allow_all_tools: bool = False  # /allowall toggle

        # Telegram bot reference — set by chat_handler so event handlers can send messages
        self.telegram_bot: Any = None
        self.telegram_chat_id: Optional[int] = None

        # Pending exit plan mode request data — set by EXIT_PLAN_MODE_REQUESTED event
        self._pending_exit_plan_mode: Optional[dict] = None

        # Usage tracking (accumulates from SDK events)
        self.usage_tracker = SessionUsageTracker()

    def _build_client(self, cwd: Path | str | None = None) -> CopilotClient:
        """Create a Copilot client managed by the bot subprocess."""
        return CopilotClient(SubprocessConfig(
            cwd=str(cwd or ctx.root_path),
            github_token=GITHUB_TOKEN or None,
        ))

    # ── Working directory ─────────────────────────────────────────────

    async def set_working_directory(self, path: str) -> str:
        """Switch the Copilot client to a new working directory.

        Restarts the client process so the SDK picks up the new CWD.
        """
        p = Path(path).expanduser()
        if not p.is_absolute():
            p = Path(ctx.root_path) / p
        p = p.resolve()
        if not p.exists():
            raise FileNotFoundError(f"Path does not exist: {path}")

        current_root = ctx.root_path
        logger.info(f"📂 Requested CWD change: {current_root} -> {p}")

        if str(p) != str(current_root) or self.session_expired or not self.session:
            # Full client restart: CWD changed, session died, or session missing
            if str(p) != str(current_root):
                reason = "CWD change"
            elif self.session_expired:
                reason = "session recovery"
            else:
                reason = "missing session"
            logger.info(f"🔄 Full client restart ({reason}): {current_root} -> {p}")

            # Wait for any active chat to finish
            async with self._chat_lock:
                pass

            if self._is_running:
                logger.info("Stopping old Copilot Client...")
                await self.stop()

            ctx.set_root(p)
            self.session_info = SessionInfo()

            self.client = self._build_client(p)
            logger.info(f"🔄 CopilotClient re-initialized with CWD: {p}")

            logger.info("Starting Copilot Client with new CWD...")
            await self.start()
            await asyncio.sleep(0.2)
            logger.info("✅ Copilot Client restarted.")

        self.project_selected = True
        self.project_name = p.name
        logger.info(f"Workspace change complete: {current_root} -> {ctx.root_path}")
        return str(ctx.root_path)

    def get_working_directory(self) -> str:
        return str(ctx.root_path)

    # ── Session info helpers ──────────────────────────────────────────

    def get_session_info(self) -> SessionInfo:
        """Return session context information from SDK events."""
        return self.session_info

    def get_temp_dir(self) -> Path:
        """Returns path to the session's temp dir, creating it if needed."""
        p = ctx.root_path / f".tmp-{self.session_id}"
        if not p.exists():
            p.mkdir(exist_ok=True)
        return p

    def cleanup_temp_dir(self):
        p = ctx.root_path / f".tmp-{self.session_id}"
        if p.exists():
            try:
                shutil.rmtree(p)
                logger.info(f"Cleaned up temp dir: {p}")
            except Exception as e:
                logger.warning(f"Failed to cleanup temp dir: {e}")

    # ── Usage / metadata ──────────────────────────────────────────────

    def get_usage_metadata(self) -> tuple[str, str, str]:
        """Returns (project, model, cost) tuple for footer construction."""
        try:
            if self.session_info.cwd:
                project = Path(self.session_info.cwd).name
            else:
                project = self.project_name or Path(ctx.root_path).name

            model = "Auto"
            cost = "0.0"

            if self.last_assistant_usage:
                if hasattr(self.last_assistant_usage, 'model') and self.last_assistant_usage.model:
                    model = self.last_assistant_usage.model
                elif self.current_model:
                    model = self.current_model
                if hasattr(self.last_assistant_usage, 'cost') and self.last_assistant_usage.cost is not None:
                    cost = f"{self.last_assistant_usage.cost:.2f}"
            elif self.current_model:
                model = self.current_model

            return project, model, cost
        except Exception as e:
            logger.error(f"get_usage_metadata failed: {e}")
            return "Unknown", "Auto", "0.0"

    async def get_usage_report(self) -> str:
        """Returns formatted usage stats from the accumulated SessionUsageTracker."""
        return await self.usage_tracker.get_usage_summary()

    # ── Session export ────────────────────────────────────────────────

    async def export_session_to_file(self) -> Optional[str]:
        """Exports the current session history to a markdown file using SDK get_messages()."""
        if not self.session:
            logger.warning("No active session to export")
            return None

        try:
            from src.ui.session_exporter import format_session_markdown

            logger.info("📥 Retrieving session history...")
            events = await self.session.get_messages()

            if not events:
                logger.warning("Session has no events to export")
                return None

            logger.info(f"📊 Retrieved {len(events)} events")

            metadata = {
                "session_id": self.session_id,
                "start_time": ctx.session_start_time,
                "project_name": self.project_name or ctx.root_path.name,
                "current_model": self.current_model,
            }

            logger.info("📝 Formatting session markdown...")
            markdown_content = format_session_markdown(events, metadata)

            filename = f"copilot-telegram-bot-{self.session_id}.md"
            filepath = ctx.root_path / filename

            filepath.write_text(markdown_content, encoding="utf-8")
            logger.info(f"✅ Session exported to: {filepath}")

            return str(filepath)

        except Exception as e:
            logger.error(f"❌ Session export failed: {e}", exc_info=True)
            return None

    # ── CLI / auth helpers ────────────────────────────────────────────

    async def get_cli_version(self) -> str:
        """Get Copilot CLI version from SDK status, with shell fallback."""
        try:
            status = await self.client.get_status()
            if hasattr(status, 'version') and status.version:
                return status.version
        except Exception as e:
            logger.debug(f"SDK get_status() failed: {e}")

        # Shell fallback
        try:
            proc = await asyncio.create_subprocess_shell(
                "copilot --version",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await proc.communicate()
            match = re.search(r"(\d+\.\d+\.\d+)", stdout.decode())
            if match:
                return match.group(1)
        except Exception:
            pass
        return "unknown"

    async def get_auth_status(self) -> str:
        if not self._is_running:
            await self.start()
        try:
            status = await self.client.get_auth_status()
            logger.debug(f"Auth Check: {status}")
            return status.login if hasattr(status, 'login') else "User"
        except Exception:
            return "User"

    async def get_git_info(self) -> str:
        """Get git info — delegates to core.git module."""
        return await _get_git_info(self.session_info.branch, self.session_info.cwd)

    # ── Skills ────────────────────────────────────────────────────────

    async def list_skills(self) -> List[Dict[str, Any]]:
        """Fetch available skills from the SDK session."""
        if not self.session:
            return []
        try:
            result = await self.session.rpc.skills.list()
            return [
                {
                    "name": s.name,
                    "description": s.description,
                    "enabled": s.enabled,
                    "source": s.source,
                    "path": s.path,
                }
                for s in result.skills
            ]
        except Exception as e:
            logger.error(f"Failed to list skills: {e}")
            return []

    async def list_mcp_servers(self) -> List[Dict[str, Any]]:
        """Fetch configured MCP servers from the SDK session."""
        if not self.session:
            return []
        try:
            result = await self.session.rpc.mcp.list()
            return [
                {
                    "name": s.name,
                    "status": getattr(s.status, "value", s.status),
                    "error": s.error,
                    "source": getattr(s.source, "value", s.source),
                }
                for s in result.servers
            ]
        except Exception as e:
            logger.error(f"Failed to list MCP servers: {e}")
            return []

    async def list_plugins(self) -> List[Dict[str, Any]]:
        """Fetch installed plugins from the SDK session."""
        if not self.session:
            return []
        try:
            result = await self.session.rpc.plugins.list()
            return [
                {
                    "name": p.name,
                    "enabled": p.enabled,
                    "marketplace": p.marketplace,
                    "version": p.version,
                }
                for p in result.plugins
            ]
        except Exception as e:
            logger.error(f"Failed to list plugins: {e}")
            return []

    async def reload_skills(self) -> bool:
        """Reload skills from disk. Returns True on success."""
        if not self.session:
            return False
        try:
            await self.session.rpc.skills.reload()
            return True
        except Exception as e:
            logger.error(f"Failed to reload skills: {e}")
            return False

    # ── Models ────────────────────────────────────────────────────────

    async def get_available_models(self) -> List[Dict[str, str]]:
        try:
            if not self._is_running:
                await self.start()
            raw_models = await self._fetch_raw_models()
            results = []
            for m in raw_models:
                mid = str(m.get("id", "")).strip()
                if not mid:
                    continue

                mult = "1x"
                billing = m.get("billing") or {}
                multiplier_val = billing.get("multiplier")
                if isinstance(multiplier_val, (int, float)):
                    if multiplier_val == int(multiplier_val):
                        mult = f"{int(multiplier_val)}x"
                    else:
                        mult = f"{multiplier_val}x"
                elif multiplier_val is not None:
                    mult = f"{multiplier_val}x"

                # Cache context window limit from capabilities
                limits = (m.get("capabilities") or {}).get("limits") or {}
                ctx_tokens = limits.get("max_context_window_tokens")
                if ctx_tokens:
                    self._context_limits_cache[mid] = int(ctx_tokens)

                supported_efforts = m.get("supportedReasoningEfforts") or []
                default_effort = m.get("defaultReasoningEffort")

                results.append({
                    "id": mid,
                    "multiplier": mult,
                    "supports_reasoning": bool(supported_efforts),
                    "supported_efforts": supported_efforts,
                    "default_effort": default_effort,
                })
            self._models_cache = results
            logger.info(f"📊 Cached context limits for {len(self._context_limits_cache)} models")
            return results
        except Exception as e:
            logger.error(f"Failed to fetch models: {e}")
            return []

    async def _fetch_raw_models(self) -> List[Dict[str, Any]]:
        """Fetch models as raw dicts.

        The pinned SDK's ``list_models()`` raises when a model's billing payload
        omits the ``multiplier`` field (newer Copilot APIs use ``token_prices``
        instead), which empties the entire list. Reading the raw RPC response
        keeps model selection working regardless of billing schema changes.
        """
        inner = getattr(self.client, "_client", None)
        if inner is not None and hasattr(inner, "request"):
            response = await inner.request("models.list", {})
            return list(response.get("models", []) or [])

        # Fallback to the SDK objects if the raw transport is unavailable.
        models = await self.client.list_models()
        raw: List[Dict[str, Any]] = []
        for m in models:
            raw.append({
                "id": getattr(m, "id", None),
                "billing": {"multiplier": getattr(getattr(m, "billing", None), "multiplier", None)},
                "capabilities": {
                    "limits": {
                        "max_context_window_tokens": getattr(
                            getattr(getattr(m, "capabilities", None), "limits", None),
                            "max_context_window_tokens",
                            None,
                        )
                    }
                },
                "supportedReasoningEfforts": getattr(m, "supported_reasoning_efforts", None),
                "defaultReasoningEffort": getattr(m, "default_reasoning_effort", None),
            })
        return raw

    def get_model_context_limit(self, model_name: str) -> int:
        """Return context window size for a model from cached SDK data."""
        DEFAULT_CONTEXT_LIMIT = 128_000
        if not model_name:
            return DEFAULT_CONTEXT_LIMIT
        # Exact match first
        if model_name in self._context_limits_cache:
            return self._context_limits_cache[model_name]
        # Substring match (e.g., "claude" matches "claude-sonnet-4")
        name_lower = model_name.lower()
        for key, limit in self._context_limits_cache.items():
            if name_lower in key.lower() or key.lower() in name_lower:
                return limit
        return DEFAULT_CONTEXT_LIMIT

    # ── Project info ──────────────────────────────────────────────────

    async def get_project_info_header(self) -> str:
        """Build rich project info header with model, mode, path, branch, and structure."""
        model = self.user_selected_model or self.current_model or "Auto"
        mode_labels = {"interactive": "Chat", "plan": "Plan", "autopilot": "Autopilot"}
        mode = mode_labels.get(self.current_mode, "Chat")
        agent_line = f"🤖 Agent: {self.current_agent}\n" if self.current_agent else ""
        display_cwd = self.session_info.cwd or str(ctx.root_path)
        path_str = display_cwd.replace(os.path.expanduser("~"), "~")
        git_info = await self.get_git_info()
        branch_line = f"🔀 Branch: {git_info[1:]}\n" if git_info else ""
        tree = self.get_project_structure()

        header = (
            f"🤖 Model: {model}\n"
            f"⚙️ Mode: {mode}\n"
            f"{agent_line}"
            f"📂 Path: {path_str}\n"
            f"{branch_line}"
            f"📂 Structure:\n{tree}"
        )
        return header

    async def get_cockpit_message(self) -> str:
        """Build the cockpit message shown after project selection."""
        from src.ui.menus import get_cockpit_content
        model = self.user_selected_model or self.current_model or "Auto"
        mode_labels = {"interactive": "Chat", "plan": "Plan", "autopilot": "Autopilot"}
        mode = mode_labels.get(self.current_mode, "Chat")
        display_cwd = self.session_info.cwd or str(ctx.root_path)
        path_str = display_cwd.replace(os.path.expanduser("~"), "~")
        git_info = await self.get_git_info()
        branch = git_info[1:] if git_info else ""
        file_count, folder_count = get_project_stats(display_cwd)
        return get_cockpit_content(
            project_name=self.project_name or Path(display_cwd).name,
            model=model,
            mode=mode,
            path=path_str,
            branch=branch,
            file_count=file_count,
            folder_count=folder_count,
            agent=self.current_agent,
        )

    def get_directory_listing(self) -> str:
        """Returns flat list of current directory content."""
        return get_directory_listing(self.session_info.cwd or str(ctx.root_path))

    def get_project_structure(self, max_depth: int = 2) -> str:
        """Returns nested project structure with file sizes."""
        return get_project_structure(self.session_info.cwd or str(ctx.root_path), max_depth)

    # ── Mode switching ──────────────────────────────────────────────

    async def set_mode(self, mode: str) -> bool:
        """Switch mode via native SDK Mode RPC.

        Valid modes: "interactive", "plan", "autopilot".
        Returns True on success (including if already in that mode), False otherwise.
        The session and conversation history are preserved across switches.
        """
        valid_modes = ("interactive", "plan", "autopilot")
        if mode not in valid_modes:
            logger.warning(f"Ignoring invalid mode {mode!r}; allowed: {valid_modes}")
            return False
        if mode == self.current_mode:
            return True
        if self._chat_lock.locked():
            logger.warning("Mode switch skipped — chat request in progress")
            return False
        if not self.session:
            self.current_mode = mode
            return True
        try:
            from copilot.generated.rpc import ModeSetRequest, SessionMode
            await self.session.rpc.mode.set(
                ModeSetRequest(mode=SessionMode(mode))
            )
            self.current_mode = mode
            return True
        except Exception as e:
            logger.warning(f"Mode switch failed (non-fatal): {e}")
            return False

    async def plan_read(self) -> tuple[bool, str | None, str | None]:
        """Read the current plan via SDK RPC.

        Returns (exists, content, path). Uses session.rpc.plan.read() — the SDK-native
        approach, preferred over reading workspace_path/plan.md directly.
        """
        if not self.session:
            return False, None, None
        try:
            result = await self.session.rpc.plan.read()
            return result.exists, result.content, result.path
        except Exception as e:
            logger.warning(f"plan_read() failed: {e}")
            return False, None, None

    # ── Agent management ─────────────────────────────────────────────

    async def list_agents(self) -> list:
        """List available custom agents via SDK agent RPC."""
        try:
            if not self.session:
                await self.start()
            if not self.session:
                return []
            result = await self.session.rpc.agent.list()
            return result.agents or []
        except Exception as e:
            logger.error(f"Failed to list agents: {e}")
            return []

    async def get_current_agent(self) -> str | None:
        """Get the currently selected custom agent name, or None for default."""
        if not self.session:
            return self.current_agent
        try:
            result = await self.session.rpc.agent.get_current()
            if result.agent:
                self.current_agent = result.agent.name
                return result.agent.name
            self.current_agent = None
            return None
        except Exception as e:
            logger.error(f"Failed to get current agent: {e}")
            return self.current_agent

    async def select_agent(self, name: str) -> bool:
        """Select a custom agent by name. Returns True on success."""
        if self._chat_lock.locked():
            logger.warning("Agent selection skipped — chat request in progress")
            return False
        if not self.session:
            self.current_agent = name
            return True
        try:
            from copilot.generated.rpc import AgentSelectRequest
            await self.session.rpc.agent.select(
                AgentSelectRequest(name=name)
            )
            self.current_agent = name
            return True
        except Exception as e:
            logger.warning(f"Agent selection failed: {e}")
            return False

    async def deselect_agent(self) -> bool:
        """Deselect any active custom agent (back to default). Returns True on success."""
        if self._chat_lock.locked():
            logger.warning("Agent deselection skipped — chat request in progress")
            return False
        if not self.session:
            self.current_agent = None
            return True
        try:
            await self.session.rpc.agent.deselect()
            self.current_agent = None
            return True
        except Exception as e:
            logger.warning(f"Agent deselection failed: {e}")
            return False

    async def reload_agents(self) -> list:
        """Reload custom agent definitions from disk. Returns updated agent list."""
        try:
            if not self.session:
                await self.start()
            if not self.session:
                return []
            result = await self.session.rpc.agent.reload()
            return result.agents or []
        except Exception as e:
            logger.error(f"Failed to reload agents: {e}")
            return []

    # ── Chat ──────────────────────────────────────────────────────────

    @staticmethod
    def _is_dead_connection_error(exc: BaseException) -> bool:
        """True if exc indicates the Copilot subprocess pipe/connection died."""
        stack = [exc]
        while stack:
            err = stack.pop()
            if isinstance(err, (BrokenPipeError, ConnectionResetError, ConnectionError)):
                return True
            if isinstance(err, OSError) and err.errno == 32:  # EPIPE
                return True
            if "broken pipe" in str(err).lower():
                return True
            nested = getattr(err, "exceptions", None)
            if nested:
                stack.extend(nested)
            if err.__cause__:
                stack.append(err.__cause__)
        return False

    async def _recover_connection(self):
        """Restart the dead Copilot subprocess and resume the active session.

        Runs while the caller holds _chat_lock. Falls back to a fresh session
        if the previous SDK session cannot be resumed.
        """
        sdk_session_id = getattr(self.session, "session_id", None)
        logger.warning(f"♻️ Recovering Copilot connection (session={sdk_session_id})...")

        try:
            await self.client.force_stop()
        except Exception as e:
            logger.warning(f"Force stop during recovery failed: {e}")
        self._is_running = False
        self.session = None

        self.client = self._build_client(ctx.root_path)
        await self._ensure_client_running()

        if sdk_session_id:
            try:
                await self._attach_session_unlocked(sdk_session_id)
                logger.info(f"✅ Resumed session {sdk_session_id} after recovery.")
                return
            except Exception as e:
                logger.warning(f"Could not resume session {sdk_session_id}: {e}")

        await self._create_session()
        logger.info("✅ Created fresh session after recovery.")

    async def chat(
        self,
        user_message: str,
        content_callback: Optional[Callable[[str], Any]] = None,
        status_callback: Optional[Callable[[str], Any]] = None,
        interaction_callback: Optional[Callable[[str, Any], Any]] = None,
        completion_callback: Optional[Callable[[], Any]] = None,
        attachments: Optional[list] = None,
    ):
        """Send a message to the Copilot session and wait for completion.

        Callbacks:
          content_callback(chunk) — accumulates response text chunks.
          status_callback(status) — tool events trigger permanent messages.
          interaction_callback(kind, payload) — for permission/input dialogs.
          completion_callback() — fires when the model finishes (SESSION_IDLE).

        Args:
          attachments — optional list of SDK attachment dicts.
        """
        async with self._chat_lock:
            self._cancelled = False
            if not self.session:
                await self.start()
            self.current_callback = content_callback
            ctx.status_callback = status_callback
            self.interaction_callback = interaction_callback
            self.completion_callback = completion_callback

            try:
                try:
                    await self.session.send_and_wait(
                        user_message,
                        attachments=attachments or None,
                        timeout=INTERACTION_TIMEOUT,
                    )
                except BaseException as e:
                    if self._cancelled or not self._is_dead_connection_error(e):
                        raise
                    logger.warning(f"🔌 Copilot connection lost ({e}); attempting recovery + retry...")
                    await self._recover_connection()
                    await self.session.send_and_wait(
                        user_message,
                        attachments=attachments or None,
                        timeout=INTERACTION_TIMEOUT,
                    )
                # abort() causes send_and_wait to return normally once session.idle fires
                if self._cancelled:
                    raise asyncio.CancelledError("Request cancelled by user")
            finally:
                self.current_callback = None
                ctx.status_callback = None
                self.interaction_callback = None
                self.completion_callback = None


# Global Singleton
service = CopilotService()
