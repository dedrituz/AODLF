"""Extensible Model Context Protocol (MCP) stdio client manager for AODLF."""

import asyncio
from dataclasses import dataclass
import json
import os
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from server.config.settings import DEFAULT_APP_DIR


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
        self._queue: Optional[asyncio.Queue] = None
        self._task: Optional[asyncio.Task] = None
        self._ready_fut: Optional[asyncio.Future] = None
        self.status: str = "idle"
        self.last_error: Optional[str] = None
        self.tools: List[Dict[str, Any]] = []

    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def ensure_started(self, timeout: float = 15.0) -> None:
        if self.is_running() and self.status == "connected":
            return
        if self._task is not None:
            await self.stop()

        loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue()
        self._ready_fut = loop.create_future()
        self._task = asyncio.create_task(self._run_loop())
        await asyncio.wait_for(asyncio.shield(self._ready_fut), timeout=timeout)

    async def _run_loop(self) -> None:
        merged_env = os.environ.copy()
        if self.config.env:
            merged_env.update(self.config.env)

        params = StdioServerParameters(
            command=self.config.command,
            args=list(self.config.args),
            cwd=self.config.cwd or str(DEFAULT_APP_DIR),
            env=merged_env,
        )
        try:
            async with stdio_client(params) as (read_stream, write_stream):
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
                        except Exception as op_exc:
                            if fut and not fut.done():
                                fut.set_exception(op_exc)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.status = "error"
            self.last_error = str(exc)
            if self._ready_fut and not self._ready_fut.done():
                self._ready_fut.set_exception(exc)
            # Fail any queued pending callers cleanly
            if self._queue is not None:
                while not self._queue.empty():
                    _, _, pending_fut = self._queue.get_nowait()
                    if pending_fut and not pending_fut.done():
                        pending_fut.set_exception(exc)
        finally:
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
        await self.ensure_started(timeout=timeout)
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        await self._queue.put(("list_tools", None, fut))
        return await asyncio.wait_for(fut, timeout=timeout)

    async def call_tool(
        self,
        tool_name: str,
        arguments: Optional[Dict[str, Any]] = None,
        timeout: float = 25.0,
    ) -> Dict[str, Any]:
        await self.ensure_started(timeout=min(timeout, 15.0))
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        await self._queue.put(("call_tool", (tool_name, arguments or {}), fut))
        return await asyncio.wait_for(fut, timeout=timeout)

    async def stop(self, timeout: float = 5.0) -> None:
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


class MCPClientManager:
    """Registry and lifecycle coordinator for external/local MCP tool servers."""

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
                    allowed_modes=("research", "exploration", "classroom"),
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
                    "tools": list(worker.tools) if worker else [],
                }
            )
        return out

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
