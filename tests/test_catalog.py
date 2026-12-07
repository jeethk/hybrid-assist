"""Model catalog: hosted discovery cache, tiers, compact view, benchmark selection."""

import json
import tempfile
import unittest
from pathlib import Path

from helpers import FakeProvider, TempWorkspace, isolated_env, local_models, make_settings, output_json

isolated_env()

from hybrid_assist.benchmark import run_benchmark, select_models  # noqa: E402
from hybrid_assist.contracts import DelegateRequest  # noqa: E402
from hybrid_assist.core.orchestrator import Orchestrator  # noqa: E402
from hybrid_assist.observability.trace import Tracer  # noqa: E402
from hybrid_assist.providers.base import DiscoveredModel, ProviderError  # noqa: E402
from hybrid_assist.registry.registry import Registry, catalog_file  # noqa: E402
from hybrid_assist.settings import Settings  # noqa: E402

GOOD = output_json(proposal={"kind": "code", "language": "python", "content": "def f():\n    return 1\n"}, summary="ok")
BAD = output_json(proposal={"kind": "code", "language": "python", "content": "def f(:\n"}, summary="broken")


class CountingHosted(FakeProvider):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.discover_calls = 0
        self.fail_discovery = False

    def discover(self):
        self.discover_calls += 1
        if self.fail_discovery:
            raise ProviderError("unreachable: refused")
        return super().discover()


def gateway(name="free", tier=1, models=("llama-3.3-70b", "qwen-coder-32b", "text-embedding-3"), script=None):
    found = [DiscoveredModel(model=m, context_length=128000, advertised=["non-chat"] if "embed" in m else ["completion"]) for m in models]
    return CountingHosted(name, "hosted", found, script or {}, tier=tier)


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.settings = make_settings(self.state, hosted_enabled=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_hosted_list_is_cached_and_reused(self):
        gw = gateway()
        Registry(self.settings, {"free": gw}).refresh(force=True)
        self.assertEqual(gw.discover_calls, 1)
        self.assertTrue(catalog_file(self.settings).is_file())
        # A new process (new registry) reuses the cache instead of asking again.
        reg = Registry(self.settings, {"free": gw})
        reg.refresh(force=True)
        self.assertEqual(gw.discover_calls, 1)
        self.assertIsNotNone(reg.get("hosted:free/llama-3.3-70b"))
        reg.refresh(force=True, refetch_hosted=True)
        self.assertEqual(gw.discover_calls, 2)

    def test_stale_cache_used_when_provider_unreachable(self):
        gw = gateway()
        Registry(self.settings, {"free": gw}).refresh(force=True)
        gw.fail_discovery = True
        reg = Registry(self.settings, {"free": gw})
        reg.refresh(refetch_hosted=True)
        self.assertIsNotNone(reg.get("hosted:free/llama-3.3-70b"))
        self.assertIn("cached list", reg.notes["free"])
        self.assertEqual(reg.errors, {})

    def test_expired_cache_refetches(self):
        gw = gateway()
        self.settings.catalog_ttl_seconds = 0
        Registry(self.settings, {"free": gw}).refresh(force=True)
        Registry(self.settings, {"free": gw}).refresh(force=True)
        self.assertEqual(gw.discover_calls, 2)

    def test_cache_is_per_configuration_and_holds_no_key(self):
        gw = gateway()
        Registry(self.settings, {"free": gw}).refresh(force=True)
        self.assertNotIn('"k"', catalog_file(self.settings).read_text())
        gw.config = type(gw.config)(**{**vars(gw.config), "base_url": "http://other"})
        Registry(self.settings, {"free": gw}).refresh(force=True)
        self.assertEqual(gw.discover_calls, 2)  # new base URL: old list not reused

    def test_non_chat_models_disabled_and_coder_hypothesis(self):
        reg = Registry(self.settings, {"free": gateway()})
        reg.refresh(force=True)
        self.assertFalse(reg.get("hosted:free/text-embedding-3").enabled)
        self.assertEqual(reg.get("hosted:free/qwen-coder-32b").configured[0], "coding")
        self.assertIn("writing", reg.get("hosted:free/llama-3.3-70b").configured)

    def test_layered_view_groups_by_tier_and_filters(self):
        local = FakeProvider("ollama", "local", local_models("qwen3.5:9b", "granite4.2:8b"))
        reg = Registry(self.settings, {"ollama": local, "free": gateway(), "backup": gateway("backup", 2, ("gemma-27b",))})
        reg.refresh(force=True)
        layers = reg.layered_view()
        self.assertEqual([(l["layer"], l["provider"]) for l in layers],
                         [("local", "ollama"), ("hosted tier 1", "free"), ("hosted tier 2", "backup")])
        self.assertEqual(layers[1]["count"], 2)  # embedding model hidden
        self.assertTrue(any(line.endswith("not benchmarked") and " | all | " in line for line in layers[1]["models"]))
        short = reg.layered_view(limit=1)
        self.assertEqual((len(short[1]["models"]), short[1]["count"]), (1, 2))
        self.assertIn("+1 more", short[1]["more"])
        self.assertTrue(all(" | " in line for l in layers for line in l["models"]))
        logs = reg.layered_view("logs")
        self.assertEqual([m.split(" | ")[0] for m in logs[0]["models"]], ["ollama/granite4.2:8b"])


class TierEscalationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.ws = TempWorkspace(policy='classification = "public"\n')

    def tearDown(self):
        self.ws.cleanup()
        self.tmp.cleanup()

    def orc(self, providers, **kw):
        settings = make_settings(self.state, hosted_enabled=True, **kw)
        return Orchestrator(settings, providers=providers, tracer=Tracer(self.state), workspace_root=self.ws.root, sleep=lambda s: None)

    def req(self):
        return DelegateRequest(task="write f", task_type="code_generation", language="python", workspace=str(self.ws.root))

    def test_one_attempt_per_tier_even_with_many_models(self):
        local = FakeProvider("ollama", "local", local_models("qwen3.5:9b"), {"qwen3.5:9b": [BAD]})
        t1 = gateway("free", 1, ("a-70b", "b-70b", "c-70b"), {m: [BAD] for m in ("a-70b", "b-70b", "c-70b")})
        t2 = gateway("backup", 2, ("z-model",), {"z-model": [GOOD]})
        resp = self.orc({"ollama": local, "free": t1, "backup": t2}).delegate(self.req())
        tried = [a.model_id for a in resp.attempts if a.status != "skipped"]
        self.assertEqual(len(tried), 3)
        self.assertEqual(tried[0], "ollama/qwen3.5:9b")
        self.assertTrue(tried[1].startswith("hosted:free/"))
        self.assertEqual(tried[2], "hosted:backup/z-model")
        self.assertEqual(resp.status, "completed")

    def test_no_local_starts_at_tier1(self):
        t1 = gateway("free", 1, ("a-70b",), {"a-70b": [BAD]})
        t2 = gateway("backup", 2, ("z-model",), {"z-model": [GOOD]})
        resp = self.orc({"free": t1, "backup": t2}, ollama_enabled=False).delegate(self.req())
        tried = [a.model_id for a in resp.attempts if a.status != "skipped"]
        self.assertEqual(tried, ["hosted:free/a-70b", "hosted:backup/z-model"])
        self.assertEqual(resp.status, "completed")

    def test_ollama_down_routes_to_hosted(self):
        class Down(FakeProvider):
            def discover(self):
                raise ProviderError("unreachable: connection refused")
        down = Down("ollama", "local", [])
        t1 = gateway("free", 1, ("a-70b",), {"a-70b": [GOOD]})
        resp = self.orc({"ollama": down, "free": t1}).delegate(self.req())
        self.assertEqual(resp.result_model, "hosted:free/a-70b")

    def test_ollama_toggle_from_plugin_option(self):
        s = Settings.load(env={"CLAUDE_PLUGIN_OPTION_OLLAMA_ENABLED": "false"}, config_file=self.state / "none.toml")
        self.assertFalse(s.ollama_enabled)
        self.assertTrue(s.escalation_order()[0].startswith("local: off"))

    def test_hosted_ready_without_model(self):
        env = {"HYBRID_ASSIST_HOSTED_ENABLED": "true", "HYBRID_ASSIST_HOSTED_BASE_URL": "http://h/v1", "HYBRID_ASSIST_HOSTED_API_KEY": "k"}
        s = Settings.load(env=env, config_file=self.state / "none.toml")
        self.assertEqual(len(s.configured_hosted), 1)
        self.assertEqual(s.public_view()["hosted_providers"][0]["missing"], [])
        self.assertIn("all listed models", s.escalation_order()[1])


class BenchmarkSelectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.ws = TempWorkspace(policy='classification = "internal"\n')

    def tearDown(self):
        self.ws.cleanup()
        self.tmp.cleanup()

    def build(self, script=None):
        local = FakeProvider("ollama", "local", local_models("qwen3.5:9b"))
        gw = gateway("free", 1, ("a", "b", "c", "d", "emb-embed"), script or {})
        settings = make_settings(self.state, hosted_enabled=True)
        return Orchestrator(settings, providers={"ollama": local, "free": gw}, tracer=Tracer(self.state), workspace_root=self.ws.root, sleep=lambda s: None), gw

    def test_local_only_by_default_hosted_capped_per_provider(self):
        orc, _ = self.build()
        orc.registry.refresh(force=True)
        self.assertEqual([e.location for e in select_models(orc, None, False, 3)], ["local"])
        picked = select_models(orc, None, True, 1)  # candidates: up to 4x the wanted number
        self.assertEqual(sum(1 for e in picked if e.location == "hosted"), 4)
        self.assertEqual([e.id for e in select_models(orc, ["hosted:free/c"], False, 3)], ["hosted:free/c"])
        self.assertTrue(all(e.location == "hosted" for e in select_models(orc, None, True, 1, include_local=False)))

    def test_hosted_benchmark_is_paced_and_stops_on_repeated_failures(self):
        orc, gw = self.build({"a": [ProviderError("HTTP 429", "transient", 429)]})
        pauses = []
        result = run_benchmark(orc, ["hosted:free/a"], ["coding-slugify", "review-average", "logs-db"], pause=pauses.append)
        self.assertEqual(result["results"], [])  # infrastructure failures are not recorded as capability
        self.assertIn("hosted:free/a", result["skipped"])
        self.assertEqual(len(pauses), 2)
        self.assertNotIn("hosted:free/a", json.loads(Path(result["stored_in"]).read_text()))


    def test_one_model_per_family_and_dead_candidates_replaced(self):
        local = FakeProvider("ollama", "local", local_models("qwen3.5:9b"))
        no_key = ProviderError("HTTP 503: No candidate model has a configured, usable provider key", "unavailable", 503)
        gw = gateway("free", 1, ("codestral", "codestral-2508", "codestral-latest", "llama-70b", "gemma-27b"),
                     {"codestral": [no_key], "llama-70b": [GOOD], "gemma-27b": [GOOD]})
        settings = make_settings(self.state, hosted_enabled=True)
        orc = Orchestrator(settings, providers={"ollama": local, "free": gw}, tracer=Tracer(self.state), workspace_root=self.ws.root, sleep=lambda s: None)
        orc.registry.refresh(force=True)
        hosted = [e.model for e in select_models(orc, None, True, 3) if e.location == "hosted"]
        self.assertEqual(hosted.count("codestral") + hosted.count("codestral-2508") + hosted.count("codestral-latest"), 1)
        result = run_benchmark(orc, None, ["coding-slugify", "review-average"], include_hosted=True, max_hosted_per_provider=2, pause=lambda s: None)
        benchmarked = {r["model"] for r in result["results"] if r["model"].startswith("hosted:")}
        self.assertEqual(benchmarked, {"hosted:free/llama-70b", "hosted:free/gemma-27b"})
        self.assertIn("unavailable", result["skipped"]["hosted:free/codestral"])
        self.assertEqual(len(gw.calls) - 4, 1)  # codestral called once, not retried


class UnservableModelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.ws = TempWorkspace(policy='classification = "public"\n')

    def tearDown(self):
        self.ws.cleanup()
        self.tmp.cleanup()

    def test_unservable_model_is_set_aside_and_remembered(self):
        no_key = ProviderError("HTTP 503: 2 models skipped: no key configured for their platform", "unavailable", 503)
        gw = gateway("free", 1, ("codestral", "llama-70b"), {"codestral": [no_key], "llama-70b": [GOOD]})
        settings = make_settings(self.state, hosted_enabled=True, ollama_enabled=False)
        orc = Orchestrator(settings, providers={"free": gw}, tracer=Tracer(self.state), workspace_root=self.ws.root, sleep=lambda s: None)
        req = DelegateRequest(task="write f", task_type="code_generation", language="python",
                              workspace=str(self.ws.root), models=["hosted:free/codestral", "hosted:free/llama-70b"])
        resp = orc.delegate(req)
        self.assertEqual(resp.result_model, "hosted:free/llama-70b")
        self.assertEqual(sum(1 for c in gw.calls if c["model"] == "codestral"), 1)  # no retry
        # A new session reads the catalog and skips the model without calling it.
        reg = Registry(settings, {"free": gw})
        reg.refresh(force=True, refetch_hosted=True)
        self.assertFalse(reg.get("hosted:free/codestral").enabled)
        self.assertIn("no key configured", reg.get("hosted:free/codestral").unusable_reason)
        # An explicit refresh (e.g. after adding keys in the gateway) forgets it.
        reg.refresh(force=True, refetch_hosted=True, clear_unusable=True)
        self.assertTrue(reg.get("hosted:free/codestral").enabled)

    def test_unservable_tier_head_does_not_use_up_the_tier(self):
        no_key = ProviderError("HTTP 503: no key configured for their platform", "unavailable", 503)
        local = FakeProvider("ollama", "local", local_models("qwen3.5:9b"), {"qwen3.5:9b": [BAD]})
        gw = gateway("free", 1, ("qwen-coder-32b", "llama-70b"), {"qwen-coder-32b": [no_key], "llama-70b": [GOOD]})
        settings = make_settings(self.state, hosted_enabled=True, max_attempts=2)
        orc = Orchestrator(settings, providers={"ollama": local, "free": gw}, tracer=Tracer(self.state), workspace_root=self.ws.root, sleep=lambda s: None)
        resp = orc.delegate(DelegateRequest(task="write f", task_type="code_generation", language="python", workspace=str(self.ws.root)))
        self.assertEqual([a.model_id for a in resp.attempts if a.status != "skipped"],
                         ["ollama/qwen3.5:9b", "hosted:free/qwen-coder-32b", "hosted:free/llama-70b"])
        self.assertEqual(resp.status, "completed")

    def test_provider_flagged_unavailable_is_disabled_and_tiny_ranked_low(self):
        found = [DiscoveredModel(model="codestral", context_length=1, advertised=["completion"], unavailable_reason="provider lists it as unavailable (no_key)"),
                 DiscoveredModel(model="qwen3-0.6b", context_length=1, advertised=["completion"]),
                 DiscoveredModel(model="gemma-4-26b-a4b", context_length=1, advertised=["completion"])]
        reg = Registry(make_settings(self.state, hosted_enabled=True), {"free": CountingHosted("free", "hosted", found)})
        reg.refresh(force=True)
        self.assertFalse(reg.get("hosted:free/codestral").enabled)
        self.assertIn("no_key", reg.get("hosted:free/codestral").unusable_reason)
        self.assertLess(reg.get("hosted:free/qwen3-0.6b").priority, reg.get("hosted:free/gemma-4-26b-a4b").priority)
        from hybrid_assist.registry.capabilities import hosted_hypothesis_for
        self.assertLess(hosted_hypothesis_for("qwen2.5-coder-3b-instruct")[1], hosted_hypothesis_for("gemini-3.5-flash")[1])
        self.assertGreater(hosted_hypothesis_for("qwen2.5-coder-32b")[1], hosted_hypothesis_for("gemini-3.5-flash")[1])

    def test_gateway_error_classification(self):
        from hybrid_assist.providers.hosted import classify_unavailable
        no_key = ProviderError("HTTP 503: No candidate model has a configured, usable provider key", "transient", 503)
        self.assertEqual(classify_unavailable(no_key).kind, "unavailable")
        busy = ProviderError("HTTP 503: upstream overloaded, try later", "transient", 503)
        self.assertEqual(classify_unavailable(busy).kind, "transient")
        missing = ProviderError("HTTP 404: model not found", "permanent", 404)
        self.assertEqual(classify_unavailable(missing).kind, "unavailable")
        stale = ProviderError("HTTP 404: Every routed provider reports the model as not found or removed upstream. The catalog entry looks stale", "permanent", 404)
        self.assertEqual(classify_unavailable(stale).kind, "unavailable")


if __name__ == "__main__":
    unittest.main()
