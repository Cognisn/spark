"""Action executor — runs a single autonomous action with LLM and tools."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from collections.abc import Set as AbstractSet
from typing import Any

from spark.db.bridge import SyncDatabase
from spark.safety.untrusted import (
    UNTRUSTED_CONTENT_INSTRUCTIONS,
    ResultPolicy,
    guard_tool_result,
    new_turn_id,
)
from spark.settings_values import setting_bool
from spark.tools.registry import PERMISSIONS_KEY, Permissions, tool_category
from spark.usage import budgets
from spark.usage.budgets import BudgetExceeded
from spark.usage.meter import meter

logger = logging.getLogger(__name__)


def _server() -> bool:
    """Whether this process serves many users (a process with no mode is personal)."""
    from spark import mode

    try:
        return mode.is_server()
    except RuntimeError:
        return False


class ActionExecutor:
    """Executes a single autonomous action."""

    def __init__(
        self,
        ctx: Any,
        daemon_id: str,
        db: SyncDatabase,
        *,
        permissions: Permissions = None,
        user_guid: str | None = None,
        roles: Iterable[str] | None = None,
    ) -> None:
        """``permissions`` are those of the user the action runs as, ``user_guid`` that
        user: the action's owner (the worker), or the signed-in user (run now).
        ``roles`` are that user's roles, which decide their monthly token budget.

        In server mode ``user_guid`` is required: an action runs only as its
        owner, never as the process. Its run needs ``spark.actions`` in
        ``permissions``, and its tools follow the same permissions; without
        permissions it is refused (fail closed). Personal mode ignores them and
        runs as the single local user when ``user_guid`` is omitted.
        """
        self._ctx = ctx
        self._permissions = permissions
        self._roles = frozenset(roles) if roles is not None else None
        self._daemon_id = daemon_id
        self._db = db
        self._mcp_manager: Any | None = None
        self._mcp_loop: Any | None = None
        self._mcp_thread: Any | None = None
        if user_guid:
            self._user_guid = user_guid
        elif _server():
            raise ValueError("on a server an action runs only as its owner; give its user_guid")
        else:
            from spark.core.user_guid import get_user_guid

            self._user_guid = get_user_guid(ctx)

    def _refusal(self) -> str | None:
        """Why this executor's user may not run actions now (server mode), or None (A5)."""
        if not _server():
            return None
        from spark.identity.permissions import ACTIONS

        permissions = self._permissions
        if not isinstance(permissions, AbstractSet) or ACTIONS not in permissions:
            return f"the action's owner does not hold {ACTIONS} (scheduled actions)"
        return None

    def refuse(self, action_id: int, reason: str) -> None:
        """Record a refused run of the action under its owner, without running anything."""
        from spark.database import autonomous_actions
        from spark.database.scope import NotOwned
        from spark.identity import audit

        logger.warning("Action %d refused: %s", action_id, reason)
        audit.submit(
            audit.ACTION_REFUSED,
            "failure",
            user_guid=self._user_guid,
            resource_type="action",
            resource_id=str(action_id),
            details={"reason": reason},
        )
        try:
            self._db.call(autonomous_actions.record_refused_run, action_id, self._user_guid, reason)
        except NotOwned:
            logger.error("Action %d not found for its owner; refusal not recorded", action_id)

    # -- MCP servers ------------------------------------------------------------------

    def _mcp_secret(self, name: str) -> str | None:
        """One MCP server credential from konfig's secrets store (server side only)."""
        store = getattr(self._ctx, "secrets", None)
        value = store.get(name) if store is not None else None
        return str(value) if value else None

    def _mcp_server_configs(self) -> list[Any]:
        """The MCP servers this process offers actions, read as the web application reads them.

        Server mode: ``mcp.servers`` from the instance settings, read now from the
        database, with credentials from the secrets store; ``config.yaml``'s ``mcp``
        section is never read. Personal mode: ``config.yaml``.
        """
        from spark.mcp_integration import servers as mcp_servers

        if _server():
            from spark.instance_settings import consumers
            from spark.instance_settings import repository as settings_repository

            stored = self._db.call(settings_repository.load_instance)
            return list(consumers.mcp_server_configs(stored, self._mcp_secret))

        import yaml

        from spark.core.application import _get_config_path

        config_path = _get_config_path()
        if not config_path.exists():
            return []
        raw = yaml.safe_load(config_path.read_text()) or {}
        listed = (raw.get("mcp") or {}).get("servers") if isinstance(raw, dict) else None
        return [mcp_servers.to_config(srv, None) for srv in (listed or [])]

    def _new_mcp_manager(self) -> Any:
        """An MCP manager made as the web application makes its own.

        SPARK's resolver over konfig's secrets store resolves credentials given as
        references, and the same store holds the OAuth tokens an administrator's
        sign-in left there (one token store per server, shared with every client
        of the server in this process).

        In server mode the manager reads each person's per-user tokens from the
        database, and lists a per-user server's tools only through the owner's own
        connection, never through anyone else's sign-in.
        """
        from spark.mcp_integration.manager import MCPManager

        store = getattr(self._ctx, "secrets", None)
        resolver = None
        if store is not None:
            from conduit.integrations.konfig import KonfigSecretResolver

            resolver = KonfigSecretResolver(store)
        manager = MCPManager(secrets=resolver, tokens=store, discover_with_others=False)
        database = getattr(self._db, "database", None)
        if database is not None:
            manager.attach_database(database)
        return manager

    def _init_mcp(self) -> None:
        """Connect this run's MCP servers on a loop of its own.

        A server that does not connect (an OAuth server not signed in, or whose
        refresh failed) is logged by name and failure class and left out; the
        action carries on with the others. No credential or token is logged.
        """
        import asyncio
        import threading

        try:
            configs = [c for c in self._mcp_server_configs() if c.enabled]
        except Exception as e:  # noqa: BLE001 - an action runs without MCP rather than not at all
            logger.error("Executor MCP: the MCP servers could not be read (%s)", type(e).__name__)
            return
        if not configs:
            logger.info("Executor MCP: no MCP servers configured")
            return

        try:
            manager = self._new_mcp_manager()
            for config in configs:
                manager.add_server(config)
            logger.info("Executor MCP: %d server(s) configured", len(manager.servers))
            self._mcp_manager = manager

            # Create a persistent event loop for MCP connections
            self._mcp_loop = asyncio.new_event_loop()

            def _run_loop() -> None:
                asyncio.set_event_loop(self._mcp_loop)
                self._mcp_loop.run_forever()

            self._mcp_thread = threading.Thread(target=_run_loop, daemon=True)
            self._mcp_thread.start()

            future = asyncio.run_coroutine_threadsafe(manager.connect_all(), self._mcp_loop)
            results = future.result(timeout=60)
            for name, success in results.items():
                if success:
                    logger.info("Executor MCP: %s connected", name)
                    continue
                failure = getattr(manager.servers.get(name), "last_failure", None)
                logger.warning(
                    "Executor MCP: %s not connected (%s); the action runs without it",
                    name,
                    failure or "unreachable",
                )
            for name in [n for n in manager.servers if manager.per_user(n)]:
                state = asyncio.run_coroutine_threadsafe(
                    manager.connect_user(name, self._user_guid), self._mcp_loop
                ).result(timeout=60)
                results[name] = state == "connected"
                if state == "connected":
                    logger.info("Executor MCP: %s connected as the action's owner", name)
                else:
                    logger.warning(
                        "Executor MCP: %s not connected for the action's owner (%s); the "
                        "action runs without it",
                        name,
                        state,
                    )
            connected = sum(1 for v in results.values() if v)
            logger.info(
                "Executor MCP: %d connected, %d failed", connected, len(results) - connected
            )
        except Exception as e:  # noqa: BLE001 - an action runs without MCP rather than not at all
            logger.error("Executor MCP init failed (%s)", type(e).__name__)
            self._cleanup_mcp()

    def _cleanup_mcp(self) -> None:
        """Disconnect MCP servers and stop the event loop."""
        if self._mcp_manager and self._mcp_loop:
            import asyncio

            logger.info("Executor MCP: disconnecting servers...")
            try:
                future = asyncio.run_coroutine_threadsafe(
                    self._mcp_manager.disconnect_all(), self._mcp_loop
                )
                future.result(timeout=10)
                logger.info("Executor MCP: all servers disconnected")
            except Exception as e:
                logger.warning("Executor MCP cleanup error: %s", e)

        if self._mcp_loop:
            self._mcp_loop.call_soon_threadsafe(self._mcp_loop.stop)
            if self._mcp_thread:
                self._mcp_thread.join(timeout=5)
            self._mcp_loop = None

        self._mcp_manager = None

    def execute(self, action_id: int) -> None:
        """Execute an action by ID, as this executor's user.

        On a server a user without ``spark.actions`` is refused before anything
        runs, and the refusal is recorded as a run. So is a run of a user who has
        used their monthly credits on the action's connection (server mode); a run
        already started always finishes. Every model call of the run is billed to
        its user.
        """
        from spark.database import autonomous_actions

        db = self._db
        refusal = self._refusal()
        if refusal is not None:
            self.refuse(action_id, refusal)
            return
        try:
            planned = db.call(autonomous_actions.get_action, action_id, self._user_guid)
            budgets.check(
                db,
                self._user_guid,
                self._roles,
                model=(planned or {}).get("model_id") or None,
            )
        except BudgetExceeded as exceeded:
            self.refuse(action_id, str(exceeded))
            return

        # Initialise MCP connections for this execution
        logger.info("Executor: initialising MCP connections for action %d", action_id)
        self._init_mcp()
        logger.info(
            "Executor: MCP init complete (manager=%s, loop=%s)",
            "ready" if self._mcp_manager else "none",
            "running" if self._mcp_loop and self._mcp_loop.is_running() else "none",
        )

        try:
            action = db.call(autonomous_actions.get_action, action_id, self._user_guid)
            if not action:
                logger.error("Action %d not found", action_id)
                return

            if not action.get("is_enabled"):
                logger.info("Action '%s' is disabled, skipping", action["name"])
                return

            # Try to acquire lock
            if not db.call(autonomous_actions.try_lock_action, action_id, self._daemon_id):
                logger.info("Action '%s' is locked by another process", action["name"])
                return

            logger.info(
                "Executing action: '%s' (model: %s)",
                action["name"],
                action.get("model_id"),
            )
            run_id = db.call(autonomous_actions.start_run, action_id, self._user_guid)

            try:
                result = self._run_action(db, action)

                db.call(
                    autonomous_actions.complete_run,
                    self._user_guid,
                    run_id,
                    status="completed",
                    result_text=result.get("content", ""),
                    input_tokens=result.get("input_tokens", 0),
                    output_tokens=result.get("output_tokens", 0),
                )
                logger.info(
                    "Action '%s' completed (%d in / %d out tokens)",
                    action["name"],
                    result.get("input_tokens", 0),
                    result.get("output_tokens", 0),
                )

                # Reset failure count on success
                db.call(
                    autonomous_actions.update_action, action_id, self._user_guid, failure_count=0
                )

            except Exception as e:
                logger.error("Action '%s' failed: %s", action["name"], e, exc_info=True)
                db.call(
                    autonomous_actions.complete_run,
                    self._user_guid,
                    run_id,
                    status="failed",
                    error_message=str(e),
                )

                # Increment failure count
                new_count = action.get("failure_count", 0) + 1
                max_failures = action.get("max_failures", 3)
                updates: dict[str, Any] = {"failure_count": new_count}
                if new_count >= max_failures:
                    updates["is_enabled"] = 0
                    logger.warning(
                        "Action '%s' disabled after %d consecutive failures",
                        action["name"],
                        new_count,
                    )
                db.call(autonomous_actions.update_action, action_id, self._user_guid, **updates)

            finally:
                db.call(autonomous_actions.unlock_action, action_id)

        finally:
            self._cleanup_mcp()

    def _build_action_system(
        self, db: Any, action: dict, tools: list[dict], max_tokens: int, context_mode: str
    ) -> str:
        """Assemble the autonomous action's system prompt."""
        from datetime import datetime

        import tzlocal

        local_tz = tzlocal.get_localzone()
        now_local = datetime.now(local_tz)
        now_str = now_local.strftime("%Y-%m-%d %H:%M:%S %Z")

        system = (
            f"You are Spark executing an autonomous action.\n"
            f"Action: {action['name']}\n"
            f"Description: {action.get('description', '')}\n"
            f"Current time: {now_str}\n\n"
            f"## CRITICAL: You Must Use Tools to Deliver Output\n\n"
            f"You are running autonomously with no user present. Your text responses "
            f"are only recorded in logs — the user will NOT see them. To deliver "
            f"results you MUST use output tools:\n"
            f"- Use `send_email` to email reports to the user\n"
            f"- Use `create_word`, `create_excel`, `create_powerpoint`, or `create_pdf` "
            f"to save documents to the filesystem\n"
            f"- Use `write_file` to save HTML or text reports\n\n"
            f"Do NOT write report content in your text response. "
            f"Always call the appropriate tool to create/send the output.\n"
            f"If your output is large (e.g. a detailed HTML report), you may need "
            f"to keep the content concise to fit within the output token limit "
            f"({max_tokens} tokens). Prioritise key findings over verbose formatting.\n\n"
        )

        # Build tool context for the system prompt
        system += self._build_tool_context(tools)

        # Advertise enabled skills (global state; failure must never break the run)
        try:
            from spark.database import skills as skills_db
            from spark.skills.manager import get_skills_manager
            from spark.skills.prompt import build_skills_block

            block = build_skills_block(
                db.call(skills_db.resolve_enabled, get_skills_manager(), self._user_guid)
            )
            if block:
                system += "\n\n" + block
        except Exception:  # noqa: BLE001
            logger.warning("Skills block unavailable", exc_info=True)

        # Build context from previous runs if cumulative mode
        if context_mode == "cumulative":
            previous_context = self._build_cumulative_context(db, action)
            if previous_context:
                system += f"\n\n## Previous Run Results\n\n{previous_context}"

        return system

    def _run_action(self, db: Any, action: dict) -> dict[str, Any]:
        """Run the action's prompt through the LLM with tools."""
        model_id = action["model_id"]
        prompt = action["action_prompt"]
        max_tokens = action.get("max_tokens", 8192)
        context_mode = action.get("context_mode", "fresh")

        # Initialise LLM
        llm = self._init_llm(model_id)
        if not llm:
            raise RuntimeError(
                f"Could not initialise LLM for model '{model_id}'. Check provider is enabled and API key is configured."
            )
        llm = meter(
            llm,
            db,
            user_guid=self._user_guid,
            source="action",
            model_id=model_id,
            action_id=action.get("id"),
        )

        # Get available tools
        tools = self._get_tools()

        system = self._build_action_system(db, action, tools, max_tokens, context_mode)
        # External tool results arrive as marked, untrusted data
        system += "\n\n" + UNTRUSTED_CONTENT_INSTRUCTIONS
        turn_id = new_turn_id()
        result_policy = ResultPolicy.from_config(
            {"embedded_tools": self._ctx.settings.get("embedded_tools") or {}}
        )

        messages: list[dict] = [{"role": "user", "content": prompt}]

        # Tool use loop — use the configured max_tool_iterations (default 25)
        max_iterations = action.get("max_tool_iterations", 25)
        total_input = 0
        total_output = 0
        activity_log: list[str] = []  # Full activity record for run history

        # Enable prompt caching if the global setting is on — caches the system
        # prompt and tool definitions across iterations, reducing input token costs.
        use_caching = setting_bool(self._ctx.settings, "conversation.prompt_caching", True)

        for iteration in range(max_iterations):
            response = llm.invoke_model(
                messages,
                max_tokens=max_tokens,
                temperature=0.7,
                tools=tools if tools else None,
                system=system,
                prompt_caching=use_caching,
            )

            usage = response.get("usage", {})
            total_input += usage.get("input_tokens", 0)
            total_output += usage.get("output_tokens", 0)

            stop_reason = response.get("stop_reason", "end_turn")

            # Record any text the LLM produced in this iteration
            iter_text = response.get("content", "").strip()
            if iter_text:
                activity_log.append(f"[Assistant] {iter_text[:500]}")

            # Detect truncated tool calls — the LLM tried to call a tool but
            # ran out of output tokens. Inject a continuation message so the
            # LLM retries with more concise output.
            if stop_reason == "max_tokens":
                logger.warning(
                    "Action '%s' iteration %d hit max_tokens (%d). "
                    "Prompting LLM to retry with concise output.",
                    action["name"],
                    iteration + 1,
                    max_tokens,
                )
                # Do NOT append the truncated assistant response — it may
                # contain incomplete tool_use blocks without matching
                # tool_result, which the API will reject.
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "[SYSTEM] Your previous response was truncated because it "
                            f"exceeded the output token limit ({max_tokens} tokens). "
                            "You MUST call the output tool (send_email, write_file, "
                            "create_word, etc.) with a MUCH shorter, more concise "
                            "version of the content. Use minimal HTML styling, short "
                            "tables, and focus only on the most critical findings. "
                            "Call the tool NOW in this response."
                        ),
                    },
                )
                activity_log.append(f"[System] Output truncated at {max_tokens} tokens — retrying")
                continue

            if stop_reason == "tool_use" and response.get("tool_use"):
                # Execute tools
                tool_results = []
                for tc in response["tool_use"]:
                    tool_name = tc.get("name", "")
                    tool_input = tc.get("input", {})
                    logger.info(
                        "Action tool call: %s (params=%s)",
                        tool_name,
                        json.dumps(tool_input)[:200],
                    )

                    result_text = self._execute_tool(tool_name, tool_input)
                    outcome = guard_tool_result(
                        result_text,
                        tool_name=tool_name,
                        mcp=tool_category(tool_name) is None,
                        turn_id=turn_id,
                        policy=result_policy,
                        db=db,
                        user_guid=self._user_guid,
                        conversation_id=None,
                    )
                    logger.info(
                        "Action tool %s result (%d chars): %s",
                        tool_name,
                        len(result_text),
                        result_text[:200],
                    )
                    tool_results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": tc.get("id", ""),
                            "content": outcome.text if outcome is not None else result_text,
                        }
                    )
                    activity_log.append(f"[Tool: {tool_name}] {result_text[:300]}")

                # Add to conversation
                messages.append(
                    {"role": "assistant", "content": response.get("content_blocks", [])}
                )
                messages.append({"role": "user", "content": tool_results})
                continue

            # Final response — include full activity log
            final_content = response.get("content", "")
            full_record = "\n\n".join(activity_log)
            if full_record:
                full_record += f"\n\n---\n\n[Final Response]\n{final_content}"
            else:
                full_record = final_content

            return {
                "content": full_record,
                "input_tokens": total_input,
                "output_tokens": total_output,
            }

        logger.warning(
            "Action '%s' hit max tool iterations (%d). "
            "The action may not have completed its full workflow.",
            action["name"],
            max_iterations,
        )
        full_record = "\n\n".join(activity_log)
        return {
            "content": f"{full_record}\n\n---\n\nMax tool iterations ({max_iterations}) reached.",
            "input_tokens": total_input,
            "output_tokens": total_output,
        }

    def _build_cumulative_context(self, db: Any, action: dict) -> str:
        """Build context from previous completed runs for cumulative mode.

        Returns a formatted string summarising recent run results,
        newest first, capped at 5 runs to avoid context overflow.
        """
        try:
            from spark.database import autonomous_actions

            runs = db.call(
                autonomous_actions.get_action_runs, self._user_guid, action["id"], limit=5
            )
            completed = [r for r in runs if r.get("status") == "completed" and r.get("result_text")]

            if not completed:
                return ""

            parts = []
            for i, run in enumerate(completed):
                ts = run.get("completed_at", run.get("started_at", "unknown"))
                result = run.get("result_text", "")
                # Truncate very long results to avoid blowing context
                if len(result) > 2000:
                    result = result[:2000] + "\n... (truncated)"
                parts.append(f"### Run {len(completed) - i} ({ts})\n\n{result}")

            # Reverse so oldest is first (chronological order)
            parts.reverse()
            return "\n\n---\n\n".join(parts)

        except Exception as e:
            logger.warning("Failed to load cumulative context: %s", e)
            return ""

    def _build_tool_context(self, tools: list[dict]) -> str:
        """Build system prompt context describing available tools and constraints."""
        settings = self._ctx.settings
        lines = ["## Available Tools\n"]
        lines.append(
            "You have access to the tools listed below. Use "
            "`get_tool_documentation(tool_name)` to retrieve detailed usage "
            "instructions, parameters, and examples for any tool before using it.\n"
        )

        tool_names = [t.get("name", "") for t in tools]

        # Group tools by category for clarity
        categories = {
            "Filesystem": [
                "read_file",
                "write_file",
                "list_directory",
                "search_files",
                "get_file_info",
                "find_in_file",
                "get_directory_tree",
            ],
            "Documents": [
                "read_word",
                "read_excel",
                "read_pdf",
                "read_powerpoint",
                "create_word",
                "create_excel",
                "create_powerpoint",
                "create_pdf",
            ],
            "Archives": ["list_archive", "extract_archive"],
            "Web": ["web_search", "web_fetch"],
            "Email": ["send_email", "draft_email"],
            "Memory": [
                "store_memory",
                "query_memory",
                "list_memories",
                "delete_memory",
            ],
            "Core": ["get_current_datetime", "get_tool_documentation"],
        }

        for cat_name, cat_tools in categories.items():
            active = [t for t in cat_tools if t in tool_names]
            if active:
                lines.append(f"**{cat_name}:** {', '.join(active)}")

        # Add MCP tools if any
        mcp_tools = [
            t.get("name", "")
            for t in tools
            if t.get("name", "") not in {n for cat in categories.values() for n in cat}
        ]
        if mcp_tools:
            lines.append(f"**MCP Server Tools:** {', '.join(mcp_tools)}")

        lines.append("")

        # Filesystem allowed paths
        fs_config = settings.get("embedded_tools.filesystem") or {}
        if isinstance(fs_config, str):
            fs_config = {}
        allowed_paths = settings.get("embedded_tools.filesystem.allowed_paths", [])
        if isinstance(allowed_paths, str):
            allowed_paths = [p.strip() for p in allowed_paths.split(",") if p.strip()]
        if allowed_paths:
            lines.append("## Filesystem Constraints\n")
            lines.append(
                "All file operations (read, write, search, document creation) are "
                "restricted to the following allowed paths. Do NOT use paths outside "
                "these directories — the tool will deny access.\n"
            )
            for p in allowed_paths:
                lines.append(f"- `{p}`")
            lines.append("")

        # Email configuration hint
        if "send_email" in tool_names:
            sender = settings.get("embedded_tools.email.sender", "")
            if sender:
                lines.append(f"## Email\n\nEmail is configured with sender address: {sender}\n")

        lines.append(
            "## Tool Documentation\n\n"
            "Before using a tool for the first time, call "
            "`get_tool_documentation(tool_name)` to understand its parameters, "
            "return format, and best practices. Call "
            "`get_tool_documentation('_index')` for the full tool index.\n"
        )

        return "\n".join(lines)

    def _get_tools(self) -> list[dict]:
        """Get available tools for the action (builtin + MCP)."""
        logger.info(
            "Executor _get_tools: mcp_manager=%s, mcp_loop=%s",
            "present" if self._mcp_manager else "none",
            "running" if self._mcp_loop and self._mcp_loop.is_running() else "none",
        )
        try:
            from spark.tools.registry import get_builtin_tools

            config = {"embedded_tools": self._ctx.settings.get("embedded_tools") or {}}
            # Resolve secret:// URIs in embedded tools config
            self._resolve_embedded_secrets(config.get("embedded_tools", {}))
            config[PERMISSIONS_KEY] = self._permissions
            tools = get_builtin_tools(config)

            # Add MCP server tools if configured
            if self._mcp_manager:
                try:
                    import asyncio

                    # Only the servers the action's user may use (spark.mcp.<server>).
                    mcp_tools = asyncio.run_coroutine_threadsafe(
                        self._mcp_manager.list_all_tools(permissions=self._permissions),
                        self._mcp_loop,
                    ).result(timeout=10)
                    for t in mcp_tools:
                        tools.append(
                            {
                                "name": t.get("name", ""),
                                "description": t.get("description", ""),
                                "inputSchema": t.get("inputSchema", {}),
                            }
                        )
                    if mcp_tools:
                        logger.info("Daemon loaded %d MCP tools", len(mcp_tools))
                except Exception as e:
                    logger.warning("Failed to load MCP tools in daemon: %s", e)

            return tools
        except Exception as e:
            logger.warning("Failed to load tools: %s", e)
            return []

    def _execute_tool(self, tool_name: str, tool_input: dict) -> str:
        """Execute a tool and return the result text."""
        from spark.tools.registry import unavailable_reason

        refusal = unavailable_reason(
            tool_name, permissions=self._permissions, user_guid=self._user_guid
        )
        if refusal is not None:
            return refusal
        try:
            from spark.tools.registry import execute_builtin_tool

            config = {"embedded_tools": self._ctx.settings.get("embedded_tools") or {}}
            # Resolve secret:// URIs in embedded tools config
            self._resolve_embedded_secrets(config.get("embedded_tools", {}))
            # File tools work in this user's area (server mode)
            config["_user_guid"] = self._user_guid
            config["_files_db"] = self._db
            config[PERMISSIONS_KEY] = self._permissions

            # Inject memory index for memory tools
            try:
                from spark.index.memory_index import MemoryIndex

                config["_memory_index"] = MemoryIndex(self._db, self._user_guid)
            except Exception:
                pass

            # Try builtin tools first
            from spark.tools.registry import get_builtin_tools

            builtin_names = {t["name"] for t in get_builtin_tools(config)}
            if tool_name in builtin_names:
                result, is_error = execute_builtin_tool(tool_name, tool_input, config)
                if is_error:
                    logger.warning("Action tool %s error: %s", tool_name, result[:200])
                return result

            # Try MCP tools
            if self._mcp_manager:
                try:
                    import asyncio

                    # Refused unless the action's user may use the tool's server.
                    future = asyncio.run_coroutine_threadsafe(
                        self._mcp_manager.call_tool(
                            tool_name,
                            tool_input,
                            permissions=self._permissions,
                            user_guid=self._user_guid,
                        ),
                        self._mcp_loop,
                    )
                    mcp_result = future.result(timeout=60)
                    content = mcp_result.get("content", [])
                    text_parts = []
                    for item in content:
                        if isinstance(item, dict) and item.get("type") == "text":
                            text_parts.append(item.get("text", ""))
                        elif isinstance(item, str):
                            text_parts.append(item)
                    return "\n".join(text_parts) if text_parts else str(mcp_result)
                except Exception as e:
                    logger.warning("MCP tool %s failed in daemon: %s", tool_name, e)
                    return f"MCP tool error: {e}"

            return f"Tool '{tool_name}' is not available."
        except Exception as e:
            return f"Tool error: {e}"

    def _resolve_embedded_secrets(self, embedded: dict) -> None:
        """Resolve secret:// URIs in embedded tools config subtrees in-place."""
        for _category, cat_config in embedded.items():
            if isinstance(cat_config, dict):
                for key, val in cat_config.items():
                    if isinstance(val, str) and val.startswith("secret://"):
                        cat_config[key] = self._resolve_secret(val)

    def _resolve_secret(self, value: str | None) -> str:
        """Resolve a secret:// URI."""
        if not value:
            return ""
        if hasattr(self._ctx, "secrets") and self._ctx.secrets:
            resolved = self._ctx.secrets.resolve_uri(value)
            return str(resolved) if resolved else ""
        return str(value)

    def _init_llm(self, model_id: str) -> Any:
        """A service for the action's model on its connection (None when no connection
        this process runs offers it).

        The process's connection runtime is started on first use. On a server the
        action's owner must be assigned the model's connection (M9), checked at run
        time like the owner's permissions.
        """
        from spark.connections import startup
        from spark.connections.runtime import UserScope

        server = _server()
        config_path = None
        if not server:
            from spark.core.application import _get_config_path

            config_path = _get_config_path()
        runtime = startup.ensure(
            secrets=self._ctx.secrets, sync_db=self._db, server=server, config_path=config_path
        )
        ref = runtime.resolve(model_id)
        if ref is None:
            logger.error("No connection offers model '%s'", model_id)
            return None
        if server:
            from spark.identity.permissions import SETTINGS_INSTANCE

            permissions = self._permissions
            administrator = (
                isinstance(permissions, AbstractSet) and SETTINGS_INSTANCE in permissions
            )
            owner = UserScope(
                self._user_guid, self._roles or frozenset(), administrator=administrator
            )
            if not runtime.may_use(ref.connection_id, owner):
                raise PermissionError(
                    f"the connection '{runtime.connection_name(ref.connection_id)}' is not "
                    "assigned to the action's owner"
                )
        return runtime.service(ref)
