"""Preloading the best local model when the plugin starts, and freeing it when it stops."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from helpers import ROOT, FakeProvider, isolated_env, local_models, make_settings

isolated_env()

from hybrid_assist.core.orchestrator import PRELOAD_LEASE, Orchestrator  # noqa: E402
from hybrid_assist.observability.trace import Tracer  # noqa: E402
from hybrid_assist.providers.base import ProviderError  # noqa: E402
from hybrid_assist.providers.ollama import OllamaProvider  # noqa: E402


class FakeOllama(BaseHTTPRequestHandler):
    generate = []  # payloads of /api/generate (load and unload)
    loaded = set()

    def log_message(self, *a):
        pass

    def _send(self, payload, code=200):
        data = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/api/tags":
            return self._send({"models": [{"name": "qwen3.5:9b", "size": 6_600_000_000}, {"name": "granite4.2:8b", "size": 5_000_000_000}]})
        if self.path == "/api/ps":
            return self._send({"models": [{"name": n} for n in sorted(FakeOllama.loaded)]})
        if self.path == "/api/version":
            return self._send({"version": "test"})
        self._send({}, 404)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/show":
            return self._send({"capabilities": ["completion"], "model_info": {"x.context_length": 32768}})
        if self.path == "/api/generate":
            FakeOllama.generate.append(body)
            if body.get("keep_alive") == 0:
                FakeOllama.loaded.discard(body["model"])
            else:
                FakeOllama.loaded.add(body["model"])
            return self._send({"done": True, "load_duration": 4_200_000_000})
        self._send({}, 404)


class PreloadUnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def orc(self, **kw):
        class Loadable(FakeProvider):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                self.pinned, self.loads, self.unloads, self.resident = {}, [], [], set()

            def load(self, model, num_ctx, timeout=240.0, keep_alive="15m"):
                self.loads.append((model, num_ctx, keep_alive))
                self.pinned[model] = keep_alive
                self.resident.add(model)
                return 4200

            def is_loaded(self, model):
                return model in self.resident

            def unload(self, model, timeout=10.0):
                self.unloads.append(model)
                self.pinned.pop(model, None)
                self.resident.discard(model)

        local = Loadable("ollama", "local", local_models("qwen3.5:9b", "mimo-v2.6:latest", "granite4.2:8b"))
        settings = make_settings(self.state, **kw)
        o = Orchestrator(settings, providers={"ollama": local}, tracer=Tracer(self.state), sleep=lambda s: None)
        o.registry.refresh(force=True)
        return o, local

    def test_auto_picks_best_benchmarked_local_model(self):
        o, local = self.orc()
        o.registry.get("ollama/granite4.2:8b").verified = {"coding": {"passed": 1, "total": 2}}
        o.registry.get("ollama/mimo-v2.6:latest").verified = {"coding": {"passed": 2, "total": 2}}
        state = o.preload()
        self.assertEqual(state["status"], "loaded")
        self.assertEqual(state["model"], "ollama/mimo-v2.6:latest")
        # Same context size as normal requests, so the first request does not reload it.
        self.assertEqual(local.loads, [("mimo-v2.6:latest", o.settings.ollama_num_ctx, PRELOAD_LEASE)])

    def test_named_model_and_off(self):
        o, local = self.orc(ollama_preload="granite4.2:8b")
        self.assertEqual(o.preload()["model"], "ollama/granite4.2:8b")
        o, local = self.orc(ollama_preload="off")
        self.assertEqual(o.preload()["status"], "off")
        self.assertEqual(local.loads, [])
        o, local = self.orc(ollama_preload="auto", ollama_enabled=False)
        self.assertEqual(o.preload()["status"], "off")

    def test_release_frees_memory_and_lease_renewal_never_forces_a_swap(self):
        o, local = self.orc()
        o.preload()
        model = o.preload_state["model"].split("/", 1)[1]
        o.renew_preload()
        self.assertEqual(len(local.loads), 2)  # renewed while resident
        local.resident.discard(model)  # another model took the GPU
        o.renew_preload()
        self.assertEqual(len(local.loads), 2)  # not reloaded
        self.assertEqual(o.preload_state["status"], "evicted")
        o2, local2 = self.orc()
        o2.preload()
        o2.release()
        self.assertEqual(local2.unloads, [o2.preload_state["model"].split("/", 1)[1]])
        self.assertEqual(o2.preload_state["status"], "released")

    def test_ollama_down_is_skipped_not_fatal(self):
        class Down(FakeProvider):
            def discover(self):
                raise ProviderError("unreachable: refused")
        o = Orchestrator(make_settings(self.state), providers={"ollama": Down("ollama", "local", [])}, tracer=Tracer(self.state))
        o.registry.refresh(force=True)
        self.assertEqual(o.preload()["status"], "skipped")


class PreloadServerProcessTests(unittest.TestCase):
    """The real MCP server: loads at startup, unloads when Claude Code stops it."""

    @classmethod
    def setUpClass(cls):
        cls.httpd = HTTPServer(("127.0.0.1", 0), FakeOllama)
        cls.url = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def test_server_preloads_on_start_and_frees_on_exit(self):
        FakeOllama.generate, FakeOllama.loaded = [], set()
        tmp = tempfile.mkdtemp()
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "HYBRID_ASSIST_OLLAMA_BASE_URL": self.url,
               "HYBRID_ASSIST_STATE_DIR": tmp, "HYBRID_ASSIST_CONFIG_DIR": tmp, "HYBRID_ASSIST_OLLAMA_PRELOAD": "qwen3.5:9b"}
        proc = subprocess.Popen([sys.executable, "-m", "hybrid_assist", "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=env, cwd=tmp)
        try:
            for _ in range(100):  # wait for the background preload
                if "qwen3.5:9b" in FakeOllama.loaded:
                    break
                threading.Event().wait(0.05)
            self.assertIn("qwen3.5:9b", FakeOllama.loaded)
            load = FakeOllama.generate[0]
            self.assertEqual((load["prompt"], load["keep_alive"], load["options"]["num_ctx"]), ("", PRELOAD_LEASE, 8192))
        finally:
            proc.stdin.close()  # Claude Code closing the session
            proc.wait(timeout=30)
            proc.stdout.close()
            proc.stderr.close()
        self.assertNotIn("qwen3.5:9b", FakeOllama.loaded)
        self.assertEqual(FakeOllama.generate[-1], {"model": "qwen3.5:9b", "keep_alive": 0})

    def test_sigterm_also_frees(self):
        FakeOllama.generate, FakeOllama.loaded = [], set()
        tmp = tempfile.mkdtemp()
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "HYBRID_ASSIST_OLLAMA_BASE_URL": self.url,
               "HYBRID_ASSIST_STATE_DIR": tmp, "HYBRID_ASSIST_CONFIG_DIR": tmp}
        proc = subprocess.Popen([sys.executable, "-m", "hybrid_assist", "mcp"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, text=True, env=env, cwd=tmp)
        try:
            for _ in range(100):
                if FakeOllama.loaded:
                    break
                threading.Event().wait(0.05)
            self.assertTrue(FakeOllama.loaded)  # default "auto" preloads something
            proc.terminate()  # how a client stops a server
            proc.wait(timeout=30)
        finally:
            proc.stdin.close()
        self.assertEqual(FakeOllama.loaded, set())


class ProviderPayloadTests(unittest.TestCase):
    def test_chat_uses_the_lease_for_the_preloaded_model(self):
        p = OllamaProvider("http://x")
        p.pinned["qwen3.5:9b"] = PRELOAD_LEASE
        self.assertEqual(p.pinned.get("qwen3.5:9b", p.keep_alive), "15m")
        self.assertEqual(p.pinned.get("granite4.2:8b", p.keep_alive), "10m")


if __name__ == "__main__":
    unittest.main()
