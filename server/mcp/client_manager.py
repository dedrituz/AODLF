"""Extensible Model Context Protocol (MCP) stdio client manager for AODLF."""

import asyncio
from dataclasses import dataclass
import json
import os
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from server.config.settings import DEFAULT_APP_DIR


def _format_exception(exc: BaseException) -> str:
    """Recursively unwraps ExceptionGroup/BaseExceptionGroup into readable messages."""
    sub_excs = getattr(exc, "exceptions", None)
    if sub_excs:
        parts = [_format_exception(sub) for sub in sub_excs]
        unique = [p for i, p in enumerate(parts) if p and p not in parts[:i]]
        return " | ".join(unique) if unique else str(exc)
    msg = str(exc).strip()
    return f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__


@dataclass
class MCPServerConfig:
    """Configuration for a registered stdio MCP server."""

    server_id: str
    name: str
    description: str
    command: str
    args: List[str]
    cwd: Optional[str] = None
    env: Optional[Dict[str, str]] = None
    allowed_modes: Tuple[str, ...] = ("research", "exploration", "classroom")
    enabled: bool = True


class _StdioMCPWorker:
    """Manages a persistent stdio MCP ClientSession within a single dedicated asyncio Task."""

    def __init__(self, config: MCPServerConfig):
        self.config = config
        self._lock = asyncio.Lock()
        self._queue: Optional[asyncio.Queue] = None
        self._task: Optional[asyncio.Task] = None
        self._ready_fut: Optional[asyncio.Future] = None
        self.status: str = "idle"
        self.last_error: Optional[str] = None
        self.tools: List[Dict[str, Any]] = []

    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def ensure_started(self, timeout: float = 15.0) -> None:
        async with self._lock:
            if self.is_running() and self.status == "connected":
                return
            if self._task is not None:
                await self._stop_unlocked()

            loop = asyncio.get_running_loop()
            self._queue = asyncio.Queue()
            self._ready_fut = loop.create_future()
            self._task = asyncio.create_task(self._run_loop())
            await asyncio.wait_for(asyncio.shield(self._ready_fut), timeout=timeout)

    async def _run_loop(self) -> None:
        merged_env = os.environ.copy()
        app_root = str(DEFAULT_APP_DIR)
        existing_pp = merged_env.get("PYTHONPATH", "")
        if app_root not in existing_pp.split(os.pathsep):
            merged_env["PYTHONPATH"] = f"{app_root}{os.pathsep}{existing_pp}".rstrip(os.pathsep)
        merged_env.setdefault("PYTHONUNBUFFERED", "1")
        merged_env.setdefault("PYTHONIOENCODING", "utf-8")
        if self.config.env:
            merged_env.update(self.config.env)

        params = StdioServerParameters(
            command=self.config.command,
            args=list(self.config.args),
            cwd=self.config.cwd or app_root,
            env=merged_env,
        )
        errlog_file = tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")
        try:
            async with stdio_client(params, errlog=errlog_file) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    listed = await session.list_tools()
                    self.tools = self._serialize_tools(getattr(listed, "tools", []) or [])
                    self.status = "connected"
                    self.last_error = None
                    if self._ready_fut and not self._ready_fut.done():
                        self._ready_fut.set_result(True)

                    while True:
                        op, payload, fut = await self._queue.get()
                        if op == "stop":
                            if fut and not fut.done():
                                fut.set_result(True)
                            break
                        try:
                            if op == "list_tools":
                                listed_now = await session.list_tools()
                                self.tools = self._serialize_tools(getattr(listed_now, "tools", []) or [])
                                result = list(self.tools)
                            elif op == "call_tool":
                                tool_name, arguments = payload
                                raw_res = await session.call_tool(tool_name, arguments=arguments or {})
                                result = self._format_call_result(tool_name, raw_res)
                            else:
                                raise ValueError(f"Unsupported worker operation: {op}")
                            if fut and not fut.done():
                                fut.set_result(result)
                        except BaseException as op_exc:
                            formatted = _format_exception(op_exc)
                            wrapped = RuntimeError(formatted)
                            if fut and not fut.done():
                                fut.set_exception(wrapped)
        except asyncio.CancelledError:
            raise
        except BaseException as exc:
            err_tail = ""
            try:
                errlog_file.seek(0)
                err_tail = errlog_file.read().strip()[-400:]
            except Exception:
                pass
            formatted = _format_exception(exc)
            if err_tail:
                formatted = f"{formatted} [stderr: {err_tail}]"
            self.status = "error"
            self.last_error = formatted
            err_obj = RuntimeError(formatted)
            if self._ready_fut and not self._ready_fut.done():
                self._ready_fut.set_exception(err_obj)
            # Fail any queued pending callers cleanly
            if self._queue is not None:
                while not self._queue.empty():
                    _, _, pending_fut = self._queue.get_nowait()
                    if pending_fut and not pending_fut.done():
                        pending_fut.set_exception(err_obj)
        finally:
            try:
                errlog_file.close()
            except Exception:
                pass
            if self.status == "connected":
                self.status = "idle"

    @staticmethod
    def _serialize_tools(tools: List[Any]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for t in tools:
            schema = getattr(t, "input_schema", None)
            if schema is None:
                schema = getattr(t, "inputSchema", None)
            out.append(
                {
                    "name": getattr(t, "name", ""),
                    "description": getattr(t, "description", "") or "",
                    "input_schema": schema if isinstance(schema, dict) else {},
                }
            )
        return out

    def _format_call_result(self, tool_name: str, raw_res: Any) -> Dict[str, Any]:
        is_error = bool(getattr(raw_res, "is_error", getattr(raw_res, "isError", False)))
        parts: List[str] = []
        for item in getattr(raw_res, "content", []) or []:
            txt = getattr(item, "text", None)
            if txt is not None:
                parts.append(str(txt))
        raw_text = "\n".join(parts).strip()

        parsed_data: Optional[Any] = None
        if raw_text:
            try:
                parsed_data = json.loads(raw_text)
            except Exception:
                parsed_data = None

        tool_ok = not is_error
        if isinstance(parsed_data, dict) and parsed_data.get("ok") is False:
            tool_ok = False

        return {
            "ok": tool_ok,
            "server_id": self.config.server_id,
            "tool_name": tool_name,
            "text": raw_text,
            "data": parsed_data,
            "is_error": is_error,
        }

    async def list_tools(self, timeout: float = 15.0) -> List[Dict[str, Any]]:
        for attempt in range(2):
            try:
                await self.ensure_started(timeout=timeout)
                loop = asyncio.get_running_loop()
                fut = loop.create_future()
                await self._queue.put(("list_tools", None, fut))
                return await asyncio.wait_for(fut, timeout=timeout)
            except (anyio.ClosedResourceError, anyio.BrokenResourceError, ConnectionError, EOFError, BrokenPipeError, RuntimeError):
                await self.stop()
                if attempt == 1:
                    raise
        raise RuntimeError("Failed to list MCP tools.")

    async def call_tool(
        self,
        tool_name: str,
        arguments: Optional[Dict[str, Any]] = None,
        timeout: float = 25.0,
    ) -> Dict[str, Any]:
        for attempt in range(2):
            try:
                await self.ensure_started(timeout=min(timeout, 15.0))
                loop = asyncio.get_running_loop()
                fut = loop.create_future()
                await self._queue.put(("call_tool", (tool_name, arguments or {}), fut))
                return await asyncio.wait_for(fut, timeout=timeout)
            except (anyio.ClosedResourceError, anyio.BrokenResourceError, ConnectionError, EOFError, BrokenPipeError, RuntimeError):
                await self.stop()
                if attempt == 1:
                    raise
        raise RuntimeError(f"Failed to execute MCP tool '{tool_name}'.")

    async def _stop_unlocked(self, timeout: float = 5.0) -> None:
        task = self._task
        queue = self._queue
        self._task = None
        self._queue = None
        self._ready_fut = None
        if task is None:
            self.status = "idle"
            return
        if not task.done():
            if queue is not None:
                try:
                    await queue.put(("stop", None, None))
                except Exception:
                    pass
            try:
                await asyncio.wait_for(task, timeout=timeout)
            except Exception:
                task.cancel()
                try:
                    await task
                except BaseException:
                    pass
        self.status = "idle"

    async def stop(self, timeout: float = 5.0) -> None:
        async with self._lock:
            await self._stop_unlocked(timeout=timeout)


class MCPClientManager:
    """Registry, tool schema adapter, and lifecycle coordinator for MCP tool servers."""

    DEFAULT_SERVER_SETTINGS: Dict[str, Dict[str, Any]] = {
        "web_search": {
            "enabled": True,
            "allowed_modes": ["research", "exploration"],
            "max_tool_rounds": 4,
            "config": {"timeout_seconds": 25},
        }
    }

    DEFAULT_TOOL_SETTINGS: Dict[Tuple[str, str], Dict[str, Any]] = {
        ("web_search", "web_search"): {
            "enabled": True,
            "config": {
                "default_max_results": 5,
                "max_results_cap": 10,
                "default_region": "us-en",
                "default_timelimit": "",
                "default_backend": "cascade",
            },
        },
        ("web_search", "fetch_webpage"): {
            "enabled": True,
            "config": {
                "default_max_chars": 4000,
                "max_chars_cap": 12000,
            },
        },
    }

    STATIC_TOOL_CATALOG: Dict[str, List[Dict[str, Any]]] = {
        "web_search": [
            {
                "name": "web_search",
                "description": "Search the public web for up-to-date information using DuckDuckGo and return titles, URLs, and snippets.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Focused web search query drafted by the model."},
                        "max_results": {"type": "integer", "minimum": 1, "maximum": 10, "description": "Maximum number of search results."},
                        "region": {"type": "string", "description": "Region code such as us-en (default), uk-en, or in-en."},
                        "timelimit": {"type": "string", "description": "Optional time filter: d (day), w (week), m (month), y (year)."},
                        "backend": {"type": "string", "description": "Optional backend (cascade, yahoo, duckduckgo, bing, auto)."},
                    },
                    "required": ["query"],
                },
            },
            {
                "name": "fetch_webpage",
                "description": "Fetch a public HTTP/HTTPS webpage URL and extract clean readable text (private/local addresses blocked).",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "url": {"type": "string", "description": "Public http:// or https:// webpage URL."},
                        "max_chars": {"type": "integer", "minimum": 500, "maximum": 12000, "description": "Maximum extracted characters."},
                    },
                    "required": ["url"],
                },
            },
        ]
    }

    def __init__(self, register_defaults: bool = True):
        self._configs: Dict[str, MCPServerConfig] = {}
        self._workers: Dict[str, _StdioMCPWorker] = {}
        if register_defaults:
            self.register_server(
                MCPServerConfig(
                    server_id="web_search",
                    name="Web Search (DuckDuckGo)",
                    description="Live web search and safe public webpage reading via DuckDuckGo.",
                    command=sys.executable,
                    args=["-m", "server.mcp.servers.web_search_server"],
                    cwd=str(DEFAULT_APP_DIR),
                    allowed_modes=("research", "exploration"),
                    enabled=True,
                )
            )

    def register_server(self, config: MCPServerConfig) -> None:
        """Registers an MCP server configuration."""
        self._configs[config.server_id] = config
        if config.server_id not in self._workers:
            self._workers[config.server_id] = _StdioMCPWorker(config)

    def has_server(self, server_id: str) -> bool:
        return server_id in self._configs

    @staticmethod
    def _normalize_mode(mode: Optional[str]) -> str:
        clean = (mode or "research").strip().lower()
        return "research" if clean == "exploration" else clean

    def _get_tool_definitions(self, server_id: str) -> List[Dict[str, Any]]:
        worker = self._workers.get(server_id)
        if worker and worker.tools:
            return list(worker.tools)
        return [dict(t) for t in self.STATIC_TOOL_CATALOG.get(server_id, [])]

    def get_effective_server_config(self, server_id: str, db: Optional[Any] = None) -> Dict[str, Any]:
        """Merges built-in defaults, live worker state, and persisted SQLite Admin settings."""
        cfg = self._configs[server_id]
        worker = self._workers.get(server_id)
        default_srv = self.DEFAULT_SERVER_SETTINGS.get(server_id, {})
        stored_srv = db.get_mcp_server_setting(server_id) if db is not None else None
        stored_tools = db.list_mcp_tool_settings(server_id) if db is not None else {}

        enabled = stored_srv["enabled"] if stored_srv is not None else bool(default_srv.get("enabled", cfg.enabled))
        allowed_modes = (
            list(stored_srv["allowed_modes"])
            if stored_srv is not None
            else list(default_srv.get("allowed_modes", cfg.allowed_modes))
        )
        max_tool_rounds = (
            int(stored_srv["max_tool_rounds"])
            if stored_srv is not None
            else int(default_srv.get("max_tool_rounds", 4))
        )
        srv_config = {
            **dict(default_srv.get("config", {})),
            **(stored_srv.get("config", {}) if stored_srv else {}),
        }

        tools_out: List[Dict[str, Any]] = []
        raw_tools = self._get_tool_definitions(server_id)
        known_names = {t["name"] for t in raw_tools}
        # Include any persisted tool entries not yet discovered if unknown
        for (sid, tname) in stored_tools:
            if sid == server_id and tname not in known_names:
                raw_tools.append({"name": tname, "description": "", "input_schema": {}})

        for t in raw_tools:
            tname = t["name"]
            def_tool = self.DEFAULT_TOOL_SETTINGS.get((server_id, tname), {"enabled": True, "config": {}})
            st_tool = stored_tools.get((server_id, tname))
            t_enabled = st_tool["enabled"] if st_tool is not None else bool(def_tool.get("enabled", True))
            t_config = {
                **dict(def_tool.get("config", {})),
                **(st_tool.get("config", {}) if st_tool else {}),
            }
            tools_out.append(
                {
                    "name": tname,
                    "description": t.get("description", ""),
                    "input_schema": t.get("input_schema", {}),
                    "enabled": t_enabled,
                    "config": t_config,
                }
            )

        return {
            "server_id": server_id,
            "name": cfg.name,
            "description": cfg.description,
            "enabled": enabled,
            "allowed_modes": allowed_modes,
            "max_tool_rounds": max_tool_rounds,
            "config": srv_config,
            "status": worker.status if worker else "idle",
            "last_error": worker.last_error if worker else None,
            "tools": tools_out,
        }

    def list_admin_servers(self, db: Optional[Any] = None) -> List[Dict[str, Any]]:
        """Returns full server and per-tool settings for the Admin-only MCP menu."""
        return [self.get_effective_server_config(sid, db=db) for sid in self._configs]

    def list_servers(self) -> List[Dict[str, Any]]:
        """Returns configured MCP servers, their connection state, and cached tools."""
        out: List[Dict[str, Any]] = []
        for sid, cfg in self._configs.items():
            worker = self._workers.get(sid)
            out.append(
                {
                    "server_id": sid,
                    "name": cfg.name,
                    "description": cfg.description,
                    "enabled": cfg.enabled,
                    "allowed_modes": list(cfg.allowed_modes),
                    "status": worker.status if worker else "idle",
                    "last_error": worker.last_error if worker else None,
                    "tools": self._get_tool_definitions(sid),
                }
            )
        return out

    def is_server_available_for_mode(self, server_id: str, mode: str, db: Optional[Any] = None) -> bool:
        if server_id not in self._configs:
            return False
        eff = self.get_effective_server_config(server_id, db=db)
        if not eff["enabled"]:
            return False
        norm_mode = self._normalize_mode(mode)
        allowed = {self._normalize_mode(m) for m in (eff.get("allowed_modes") or [])}
        if norm_mode not in allowed:
            return False
        return any(bool(t.get("enabled", True)) for t in eff.get("tools", []))

    @staticmethod
    def apply_tool_constraints(
        server_id: str,
        tool_name: str,
        arguments: Optional[Dict[str, Any]],
        tool_config: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Enforces admin-configured caps and defaults on model-drafted tool arguments."""
        args = dict(arguments or {})
        cfg = dict(tool_config or {})

        if server_id == "web_search" and tool_name == "web_search":
            default_max = int(cfg.get("default_max_results", 5) or 5)
            cap = max(1, min(int(cfg.get("max_results_cap", 10) or 10), 10))
            requested = args.get("max_results")
            try:
                val = int(requested) if requested is not None else default_max
            except (TypeError, ValueError):
                val = default_max
            args["max_results"] = max(1, min(val, cap))

            req_region = str(args.get("region") or "").strip()
            if not req_region or req_region.lower() == "wt-wt":
                args["region"] = str(cfg.get("default_region") or "us-en")
            if args["region"].lower() == "wt-wt":
                args["region"] = "us-en"
            if not args.get("timelimit") and cfg.get("default_timelimit"):
                args["timelimit"] = str(cfg["default_timelimit"])
            if not args.get("backend") and cfg.get("default_backend"):
                args["backend"] = str(cfg["default_backend"])

        elif server_id == "web_search" and tool_name == "fetch_webpage":
            default_chars = int(cfg.get("default_max_chars", 4000) or 4000)
            cap_chars = max(500, min(int(cfg.get("max_chars_cap", 12000) or 12000), 12000))
            requested = args.get("max_chars")
            try:
                val = int(requested) if requested is not None else default_chars
            except (TypeError, ValueError):
                val = default_chars
            args["max_chars"] = max(500, min(val, cap_chars))

        return args

    async def get_openai_tools_for_turn(
        self,
        mode: str,
        db: Optional[Any] = None,
        allow_web_search: bool = True,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Tuple[str, str, Dict[str, Any]]], int]:
        """Builds OpenAI-format tool specs + routing map for enabled servers/tools matching chat mode."""
        openai_tools: List[Dict[str, Any]] = []
        routing_map: Dict[str, Tuple[str, str, Dict[str, Any]]] = {}
        max_rounds = 1

        norm_mode = self._normalize_mode(mode)
        for sid in self._configs:
            if sid == "web_search" and not allow_web_search:
                continue
            eff = self.get_effective_server_config(sid, db=db)
            if not eff["enabled"]:
                continue
            allowed = {self._normalize_mode(m) for m in (eff.get("allowed_modes") or [])}
            if norm_mode not in allowed:
                continue

            srv_rounds = max(1, min(int(eff.get("max_tool_rounds", 4) or 4), 8))
            max_rounds = max(max_rounds, srv_rounds)
            srv_timeout = int((eff.get("config") or {}).get("timeout_seconds", 25) or 25)

            for t in eff.get("tools", []):
                if not t.get("enabled", True):
                    continue
                tname = t["name"]
                schema = t.get("input_schema") or {"type": "object", "properties": {}}
                openai_tools.append(
                    {
                        "type": "function",
                        "function": {
                            "name": tname,
                            "description": t.get("description") or f"{tname} from {sid} MCP server",
                            "parameters": schema,
                        },
                    }
                )
                routing_map[tname] = (
                    sid,
                    tname,
                    {**(t.get("config") or {}), "_timeout_seconds": srv_timeout},
                )

        if not openai_tools:
            return [], {}, 0
        return openai_tools, routing_map, max_rounds

    async def list_tools(self, server_id: str, timeout: float = 15.0) -> List[Dict[str, Any]]:
        cfg = self._configs.get(server_id)
        if not cfg:
            raise KeyError(f"Unknown MCP server '{server_id}'.")
        if not cfg.enabled:
            raise RuntimeError(f"MCP server '{server_id}' is disabled.")
        return await self._workers[server_id].list_tools(timeout=timeout)

    async def call_tool(
        self,
        server_id: str,
        tool_name: str,
        arguments: Optional[Dict[str, Any]] = None,
        timeout: float = 25.0,
    ) -> Dict[str, Any]:
        cfg = self._configs.get(server_id)
        if not cfg:
            raise KeyError(f"Unknown MCP server '{server_id}'.")
        if not cfg.enabled:
            raise RuntimeError(f"MCP server '{server_id}' is disabled.")
        try:
            return await self._workers[server_id].call_tool(tool_name, arguments=arguments, timeout=timeout)
        except Exception as exc:
            return {
                "ok": False,
                "server_id": server_id,
                "tool_name": tool_name,
                "text": str(exc),
                "data": None,
                "is_error": True,
            }

    async def ping_server(self, server_id: str, timeout: float = 15.0) -> Dict[str, Any]:
        cfg = self._configs.get(server_id)
        if not cfg:
            raise KeyError(f"Unknown MCP server '{server_id}'.")
        start = time.perf_counter()
        try:
            tools = await self.list_tools(server_id, timeout=timeout)
            latency_ms = int((time.perf_counter() - start) * 1000)
            tool_names = [t["name"] for t in tools]
            return {
                "server_id": server_id,
                "ok": True,
                "latency_ms": latency_ms,
                "tools": tools,
                "message": f"Connected in {latency_ms} ms; tools: {', '.join(tool_names) or 'none'}",
            }
        except Exception as exc:
            latency_ms = int((time.perf_counter() - start) * 1000)
            return {
                "server_id": server_id,
                "ok": False,
                "latency_ms": latency_ms,
                "tools": [],
                "message": str(exc),
            }

    async def close_all(self) -> None:
        """Cleanly terminates all active stdio MCP workers."""
        for worker in self._workers.values():
            await worker.stop()
