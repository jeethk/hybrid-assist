import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from helpers import ROOT, TempWorkspace, isolated_env, output_json

isolated_env()

import hybrid_assist  # noqa: E402

from hybrid_assist.contracts import DelegateRequest  # noqa: E402
from hybrid_assist.core.orchestrator import Orchestrator  # noqa: E402
from hybrid_assist.providers.hosted import AnthropicCompatibleProvider, OpenAICompatibleProvider  # noqa: E402
from hybrid_assist.settings import HostedProviderConfig, Settings  # noqa: E402

SECRET = "ghp_" + "q" * 36


class FakeAPI(BaseHTTPRequestHandler):
    received = []
    reject_response_format = False

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeAPI.received.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
        if self.path.endswith("/chat/completions"):
            if FakeAPI.reject_response_format and "response_format" in body:
                return self._send(400, {"error": "response_format not supported"})
            if self.headers.get("Authorization") != "Bearer test-key":
                return self._send(401, {"error": "bad key"})
            return self._send(200, {"choices": [{"message": {"content": "```json\n" + output_json(summary="hosted ok") + "\n```"}}], "usage": {"prompt_tokens": 5}})
        if self.path.endswith("/v1/messages"):
            if self.headers.get("x-api-key") != "test-key":
                return self._send(401, {"error": "bad key"})
            return self._send(200, {"content": [{"type": "text", "text": output_json(summary="anthropic ok")}]})
        return self._send(404, {})

    models_listing = {"data": []}

    def do_GET(self):
        if self.path.endswith("/models"):
            ok = self.headers.get("Authorization") == "Bearer test-key" or self.headers.get("x-api-key") == "test-key"
            if not ok:
                return self._send(401, {"error": "Invalid API key"})
            return self._send(200, FakeAPI.models_listing)
        self._send(404, {})

    def _send(self, code, payload):
        data = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class HostedHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = HTTPServer(("127.0.0.1", 0), FakeAPI)
        cls.url = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        FakeAPI.received = []
        FakeAPI.reject_response_format = False

    def cfg(self, api_type="openai", key="test-key", base=None):
        return HostedProviderConfig(name="cloud", api_type=api_type, base_url=base or f"{self.url}/v1", model="m", api_key=key)

    def test_openai_shape_and_fenced_json(self):
        r = OpenAICompatibleProvider(self.cfg()).chat("m", "sys", "user", {"type": "object"}, 5)
        self.assertIn("hosted ok", r.text)
        body = FakeAPI.received[0]["body"]
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertIn("JSON schema", body["messages"][0]["content"])

    def test_openai_retries_without_response_format(self):
        FakeAPI.reject_response_format = True
        r = OpenAICompatibleProvider(self.cfg()).chat("m", "s", "u", {}, 5)
        self.assertIn("hosted ok", r.text)
        self.assertEqual(len(FakeAPI.received), 2)
        self.assertNotIn("response_format", FakeAPI.received[1]["body"])

    def test_bad_key_is_permanent_and_key_not_in_error(self):
        from hybrid_assist.providers.base import ProviderError
        with self.assertRaises(ProviderError) as ctx:
            OpenAICompatibleProvider(self.cfg(key="wrong-key-value")).chat("m", "s", "u", {}, 5)
        self.assertEqual(ctx.exception.kind, "permanent")
        self.assertNotIn("wrong-key-value", str(ctx.exception))

    def test_anthropic_shape(self):
        for base in (self.url, f"{self.url}/v1"):
            r = AnthropicCompatibleProvider(self.cfg("anthropic", base=base)).chat("m", "s", "u", {}, 5)
            self.assertIn("anthropic ok", r.text)
        self.assertTrue(all(x["path"] == "/v1/messages" for x in FakeAPI.received))
        self.assertEqual(FakeAPI.received[0]["headers"]["anthropic-version"], "2023-06-01")

    def test_discovery_lists_chat_models_and_skips_embeddings(self):
        FakeAPI.models_listing = {"data": [
            {"id": "llama-3.3-70b", "context_length": 131072, "owned_by": "groq"},
            {"id": "qwen-coder-32b"},
            {"id": "text-embedding-3-small"},
            {"id": "flux-img", "architecture": {"output_modalities": ["image"]}},
            {"id": "codestral", "available": False, "unavailable_reason": "no_key"},
        ]}
        cfg = HostedProviderConfig(name="free", api_type="openai", base_url=f"{self.url}/v1", model="", api_key="test-key")
        found = {m.model: m for m in OpenAICompatibleProvider(cfg).discover()}
        self.assertEqual(set(found), {"llama-3.3-70b", "qwen-coder-32b", "text-embedding-3-small", "flux-img", "codestral"})
        self.assertIn("no_key", found["codestral"].unavailable_reason)
        self.assertEqual(found["llama-3.3-70b"].unavailable_reason, "")
        self.assertEqual(found["llama-3.3-70b"].context_length, 131072)
        self.assertEqual(found["qwen-coder-32b"].context_length, 128000)  # config default when not listed
        self.assertEqual(found["text-embedding-3-small"].advertised, ["non-chat"])
        self.assertEqual(found["flux-img"].advertised, ["non-chat"])
        # Globs filter; exact ids are used as given even if not listed.
        globbed = OpenAICompatibleProvider(HostedProviderConfig(**{**vars(cfg), "model": "*llama*"})).discover()
        self.assertEqual([m.model for m in globbed], ["llama-3.3-70b"])
        pinned = OpenAICompatibleProvider(HostedProviderConfig(**{**vars(cfg), "model": "auto, llama-3.3-70b"})).discover()
        self.assertEqual([(m.model, m.context_length) for m in pinned], [("auto", 128000), ("llama-3.3-70b", 131072)])
        FakeAPI.models_listing = {"data": []}

    def test_discovery_bad_key_fails_unless_pinned(self):
        from hybrid_assist.providers.base import ProviderError
        cfg = HostedProviderConfig(name="free", api_type="openai", base_url=f"{self.url}/v1", model="", api_key="wrong")
        with self.assertRaises(ProviderError):
            OpenAICompatibleProvider(cfg).discover()
        pinned = HostedProviderConfig(**{**vars(cfg), "model": "m"})
        self.assertEqual([m.model for m in OpenAICompatibleProvider(pinned).discover()], ["m"])

    def test_anthropic_discovery_url(self):
        FakeAPI.models_listing = {"data": [{"id": "claude-x", "type": "model", "max_input_tokens": 200000}]}
        cfg = HostedProviderConfig(name="a", api_type="anthropic", base_url=self.url, model="", api_key="test-key")
        found = AnthropicCompatibleProvider(cfg).discover()
        self.assertEqual([(m.model, m.context_length) for m in found], [("claude-x", 200000)])
        FakeAPI.models_listing = {"data": []}

    def test_unreachable_is_transient(self):
        from hybrid_assist.providers.base import ProviderError
        with self.assertRaises(ProviderError) as ctx:
            OpenAICompatibleProvider(self.cfg(base="http://127.0.0.1:9/v1")).chat("m", "s", "u", {}, 2)
        self.assertEqual(ctx.exception.kind, "transient")

    def test_end_to_end_hosted_only_with_redaction(self):
        ws = TempWorkspace(policy='classification = "public"\n')
        tmp = tempfile.mkdtemp()
        env = {
            "HYBRID_ASSIST_OLLAMA_ENABLED": "false",
            "HYBRID_ASSIST_HOSTED_ENABLED": "true",
            "HYBRID_ASSIST_HOSTED_BASE_URL": f"{self.url}/v1",
            "HYBRID_ASSIST_HOSTED_MODEL": "m",
            "HYBRID_ASSIST_HOSTED_API_KEY": "test-key",
        }
        settings = Settings.load(env=env, config_file=Path(tmp) / "none.toml")
        settings.state_path = Path(tmp)
        orc = Orchestrator(settings, workspace_root=ws.root)
        resp = orc.delegate(DelegateRequest(task="summarise", context=f"token: {SECRET}", workspace=str(ws.root)))
        self.assertEqual(resp.status, "completed", resp.warnings)
        sent = json.dumps(FakeAPI.received[-1]["body"])
        self.assertNotIn(SECRET, sent)
        self.assertIn("REDACTED", sent)
        ws.cleanup()


class MCPServerTests(unittest.TestCase):
    """Runs the real server process over stdio, as Claude Code does."""

    def run_session(self, messages, extra_env=None):
        tmp = tempfile.mkdtemp()
        env = {
            **os.environ,
            "PYTHONPATH": str(ROOT / "src"),
            "HYBRID_ASSIST_OLLAMA_BASE_URL": "http://127.0.0.1:9",  # nothing listens here
            "HYBRID_ASSIST_STATE_DIR": tmp,
            "HYBRID_ASSIST_CONFIG_DIR": tmp,
            **(extra_env or {}),
        }
        stdin = "\n".join(json.dumps(m) if not isinstance(m, str) else m for m in messages) + "\n"
        proc = subprocess.run([sys.executable, "-m", "hybrid_assist", "mcp"], input=stdin, capture_output=True, text=True, env=env, timeout=60, cwd=tmp)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()], proc.stderr

    def test_protocol_flow(self):
        replies, stderr = self.run_session([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "ping"},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "hybrid_delegate", "arguments": {"task": "say hi"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "hybrid_delegate", "arguments": {"task": "x", "task_type": "bogus"}}},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "nope", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 7, "method": "unknown/method"},
            "{not json",
            {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "hybrid_status", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "hybrid_route", "arguments": {"task": "x", "task_type": "debugging"}}},
        ])
        by_id = {r.get("id"): r for r in replies}
        self.assertEqual(by_id[1]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(by_id[1]["result"]["serverInfo"]["name"], "hybrid-assist")
        names = {t["name"] for t in by_id[2]["result"]["tools"]}
        self.assertTrue({"hybrid_delegate", "hybrid_review", "hybrid_route", "hybrid_compare", "hybrid_code_plan",
                         "hybrid_capabilities", "hybrid_status", "hybrid_benchmark", "hybrid_draft"} <= names)
        self.assertEqual(by_id[3]["result"], {})
        delegated = by_id[4]["result"]
        self.assertFalse(delegated["isError"])
        self.assertIn("status=no_delegation", delegated["content"][0]["text"])  # Ollama down: graceful
        self.assertTrue(by_id[5]["result"]["isError"])
        self.assertEqual(by_id[6]["error"]["code"], -32602)
        self.assertEqual(by_id[7]["error"]["code"], -32601)
        self.assertEqual(by_id[None]["error"]["code"], -32700)
        status = json.loads(by_id[8]["result"]["content"][0]["text"])
        self.assertFalse(status["providers"]["ollama"]["ok"])
        self.assertIn("plan", json.loads(by_id[9]["result"]["content"][0]["text"]))
        self.assertIn(f"server {hybrid_assist.__version__} started", stderr)

    def test_old_protocol_version_negotiation(self):
        replies, _ = self.run_session([{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}])
        self.assertEqual(replies[0]["result"]["protocolVersion"], "2024-11-05")
        replies, _ = self.run_session([{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}}])
        self.assertEqual(replies[0]["result"]["protocolVersion"], "2025-06-18")


if __name__ == "__main__":
    unittest.main()
