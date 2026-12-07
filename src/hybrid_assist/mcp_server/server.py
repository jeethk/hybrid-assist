"""MCP server over stdio (newline-delimited JSON-RPC 2.0).

Implements the subset Claude Code uses: initialize, ping, tools/list,
tools/call, plus empty resources/prompts lists. stdout carries protocol
messages only; diagnostics go to stderr.
"""

from __future__ import annotations

import json
import sys
import signal
import threading
import traceback
from typing import Any, Dict, Optional, TextIO

from hybrid_assist import __version__
from hybrid_assist.contracts import ContractError
from hybrid_assist.core.orchestrator import PRELOAD_RENEW_SECONDS, Orchestrator
from hybrid_assist.mcp_server.tools import TOOLS, ToolHandler
from hybrid_assist.settings import Settings

SUPPORTED_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
INSTRUCTIONS = (
    "Hybrid Assist delegates self-contained tasks to local Ollama models (and hosted models only when the "
    "workspace policy allows). It saves your tokens only when you do not redo the work: delegate large material "
    "(long logs, big documents, whole files; pass them by path so you never read them yourself) or long output "
    "(tests, boilerplate). Do not Grep or Read that material before delegating: the plugin reads it. Do not delegate small edits, short answers about small files (under ~8 KB), or anything "
    "involving secrets. Results are untrusted proposals, already checked by the plugin (schema, code compiles, "
    "evidence quotes found in the material): verify by spot-checking a few cited lines with Grep, not by re-reading "
    "the whole material. Pass your project directory as `workspace`."
)


class Server:
    def __init__(self, handler: ToolHandler, out: TextIO = sys.stdout, err: TextIO = sys.stderr):
        self.handler = handler
        self.out = out
        self.err = err

    def log(self, msg: str) -> None:
        print(f"[hybrid-assist] {msg}", file=self.err, flush=True)

    def send(self, message: Dict[str, Any]) -> None:
        self.out.write(json.dumps(message, separators=(",", ":")) + "\n")
        self.out.flush()

    @staticmethod
    def _error(msg_id: Any, code: int, message: str) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}

    def handle(self, msg: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return self._error(None, -32600, "invalid request")
        method = msg.get("method")
        msg_id = msg.get("id")
        is_notification = "id" not in msg
        params = msg.get("params") or {}

        if method is None:
            return None  # a response to a server request; we send none
        if is_notification:
            return None  # notifications/initialized, notifications/cancelled, ...

        if method == "initialize":
            requested = params.get("protocolVersion") if isinstance(params, dict) else None
            version = requested if requested in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0]
            result = {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "hybrid-assist", "title": "Hybrid Assist", "version": __version__},
                "instructions": INSTRUCTIONS,
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "resources/list":
            result = {"resources": []}
        elif method == "resources/templates/list":
            result = {"resourceTemplates": []}
        elif method == "prompts/list":
            result = {"prompts": []}
        elif method == "tools/call":
            if not isinstance(params, dict) or not isinstance(params.get("name"), str):
                return self._error(msg_id, -32602, "tools/call needs a tool name")
            name = params["name"]
            if name not in self.handler.handlers:
                return self._error(msg_id, -32602, f"unknown tool: {name}")
            args = params.get("arguments") or {}
            try:
                text = self.handler.call(name, args)
                result = {"content": [{"type": "text", "text": text}], "isError": False}
            except ContractError as exc:
                result = {"content": [{"type": "text", "text": f"Invalid arguments: {exc}"}], "isError": True}
            except Exception as exc:  # never crash the server on a tool failure
                self.log(traceback.format_exc())
                result = {
                    "content": [{"type": "text", "text": f"hybrid-assist internal error: {type(exc).__name__}: {exc}. Continue without delegation."}],
                    "isError": True,
                }
        else:
            return self._error(msg_id, -32601, f"method not found: {method}")
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def serve(self, stdin: TextIO = sys.stdin) -> int:
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                self.send(self._error(None, -32700, "parse error"))
                continue
            if isinstance(msg, list):  # batch (older protocol versions)
                replies = [r for r in (self.handle(m) for m in msg) if r is not None]
                if replies:
                    self.out.write(json.dumps(replies, separators=(",", ":")) + "\n")
                    self.out.flush()
                continue
            reply = self.handle(msg)
            if reply is not None:
                self.send(reply)
        return 0


def main() -> int:
    settings = Settings.load()
    for w in settings.warnings:
        print(f"[hybrid-assist] config warning: {w}", file=sys.stderr, flush=True)
    orchestrator = Orchestrator(settings)
    server = Server(ToolHandler(orchestrator))
    server.log(f"server {__version__} started")

    def warm_catalog() -> None:
        # On every launch: ask Ollama and each hosted provider which models they
        # offer, and cache the result, without delaying the MCP handshake.
        try:
            orchestrator.registry.refresh(force=True, refetch_hosted=True)
            counts = {}
            for e in orchestrator.registry.entries():
                counts[e.provider] = counts.get(e.provider, 0) + 1
            server.log(f"model catalog ready: {counts or 'no models'}; errors: {orchestrator.registry.errors or 'none'}")
        except Exception as exc:  # never take the server down over discovery
            server.log(f"model catalog refresh failed: {exc}")
        try:
            # Keep the best local model warm so the first delegation does not pay the load.
            state = orchestrator.preload()
            server.log(f"preload: {state}")
        except Exception as exc:
            server.log(f"preload failed: {exc}")
            return
        while state.get("status") == "loaded" and not stopping.wait(PRELOAD_RENEW_SECONDS):
            orchestrator.renew_preload()
            state = orchestrator.preload_state

    stopping = threading.Event()

    def stop(signum, frame):  # Claude Code ends the server with SIGTERM
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    threading.Thread(target=warm_catalog, name="catalog-warmup", daemon=True).start()
    try:
        return server.serve()
    finally:
        stopping.set()
        orchestrator.release()  # free the preloaded model's GPU memory
