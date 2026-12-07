import json
import tempfile
import unittest
from pathlib import Path

from helpers import FakeProvider, local_models, isolated_env, make_settings, output_json

isolated_env()

from hybrid_assist.contracts import DelegateRequest, ContractError  # noqa: E402
from hybrid_assist.core.router import Router  # noqa: E402
from hybrid_assist.evaluation.comparison import compare  # noqa: E402
from hybrid_assist.evaluation.validators import check_diff, extract_json, parse_output, validate  # noqa: E402
from hybrid_assist.providers.base import DiscoveredModel  # noqa: E402
from hybrid_assist.providers.breaker import CircuitBreaker  # noqa: E402
from hybrid_assist.registry.registry import Registry  # noqa: E402
from hybrid_assist.security.policy import PolicyDecision  # noqa: E402

FILE = "def average(values):\n    total = 0\n    for i in range(1, len(values)):\n        total += values[i]\n    return total / len(values)\n"
GOOD_DIFF = "--- a/avg.py\n+++ b/avg.py\n@@ -2,3 +2,3 @@\n     total = 0\n-    for i in range(1, len(values)):\n+    for i in range(len(values)):\n         total += values[i]\n"
BAD_DIFF = "--- a/avg.py\n+++ b/avg.py\n@@ -1,4 +1,3 @@\n def average(values):\n-    total = 0\n-    for i in range(1, len(values)):\n+    total = sum(values)\n     return total / len(values)\n"


def reader(path):
    return FILE if path == "avg.py" else None


def gate(task_type="general", language="", **overrides):
    out, errs = parse_output(output_json(**overrides))
    return validate(out, errs, task_type, language, reader)


class ValidatorTests(unittest.TestCase):
    def test_extract_json_variants(self):
        self.assertEqual(extract_json('{"a": 1}'), {"a": 1})
        self.assertEqual(extract_json('Here:\n```json\n{"a": 2}\n```'), {"a": 2})
        self.assertEqual(extract_json('Sure! {"a": {"b": "}"}} done'), {"a": {"b": "}"}})
        self.assertIsNone(extract_json("no json here"))
        self.assertIsNone(extract_json("[1, 2]"))

    def test_non_json_fails_gate(self):
        out, errs = parse_output("I think the answer is 42.")
        self.assertFalse(validate(out, errs, "general").passed)

    def test_cannot_complete_fails_gate(self):
        r = gate(status="cannot_complete")
        self.assertFalse(r.passed)
        self.assertIn("model reported cannot_complete", r.errors)

    def test_python_must_compile(self):
        bad = gate("code_generation", "python", proposal={"kind": "code", "language": "python", "content": "def f(:\n  pass"})
        self.assertFalse(bad.passed)
        good = gate("code_generation", "python", proposal={"kind": "code", "language": "python", "content": "```python\ndef f():\n    return 1\n```"})
        self.assertTrue(good.passed, good.errors)
        self.assertIn("python compiles", good.checks)

    def test_diff_must_match_file(self):
        e, _, c = check_diff(GOOD_DIFF, reader)
        self.assertEqual(e, [])
        self.assertIn("diff matches files", c)
        e, _, _ = check_diff(BAD_DIFF, reader)
        self.assertTrue(e and "does not match" in e[0])
        e, _, _ = check_diff("just words", reader)
        self.assertTrue(e)
        e, w, _ = check_diff(GOOD_DIFF.replace("avg.py", "other.py"), reader)
        self.assertEqual(e, [])
        self.assertTrue(w)  # unknown file: warning only

    def test_mislabelled_diff_is_judged_as_code(self):
        r = gate("code_review", "python", proposal={"kind": "diff", "language": "python", "content": "def f(xs):\n    return sum(xs)\n"},
                 findings=[{"title": "bug", "detail": "x", "severity": "high"}])
        self.assertTrue(r.passed, r.errors)
        self.assertTrue(any("treated as code" in w for w in r.warnings))
        bad = gate("code_review", "python", proposal={"kind": "diff", "language": "python", "content": "def f(:\n"})
        self.assertFalse(bad.passed)

    def test_fenced_diff_in_python_fence(self):
        e, _, _ = check_diff("```python\n" + GOOD_DIFF + "```", reader)
        self.assertEqual(e, [])

    def test_json_and_tests_and_review(self):
        self.assertFalse(gate("extraction", proposal={"kind": "json", "language": "", "content": "{bad"}).passed)
        self.assertTrue(gate("extraction", proposal={"kind": "json", "language": "", "content": '{"a": 1}'}).passed)
        no_tests = gate("test_generation", "python", proposal={"kind": "code", "language": "python", "content": "x = 1"})
        self.assertFalse(no_tests.passed)
        review = gate("code_review", proposal={"kind": "text", "language": "", "content": ""},
                      findings=[{"title": "bug", "detail": "off by one", "severity": "high", "evidence": "range(1"}])
        self.assertTrue(review.passed)
        self.assertFalse(gate("code_review", proposal={"kind": "text", "language": "", "content": ""}).passed)

    def test_schema_errors_are_reported(self):
        out, errs = parse_output(json.dumps({"summary": 3, "proposal": "x"}))
        self.assertTrue(errs)
        self.assertFalse(validate(out, errs, "general").passed)

    def test_comparison(self):
        a, _ = parse_output(output_json(findings=[{"title": "Off-by-one in loop range", "detail": "range(1, n) skips first element", "severity": "high"}]))
        b, _ = parse_output(output_json(findings=[
            {"title": "Loop range skips first element", "detail": "range(1, len(values)) off-by-one", "severity": "high"},
            {"title": "Empty list division", "detail": "ZeroDivisionError on empty input", "severity": "medium"},
        ]))
        c = compare({"m1": a, "m2": b})
        self.assertEqual(len(c["agreed_findings"]), 1)
        self.assertEqual(c["single_model_findings"][0]["title"], "Empty list division")


class ContractTests(unittest.TestCase):
    def test_validation(self):
        with self.assertRaises(ContractError):
            DelegateRequest.from_args({"task": ""})
        with self.assertRaises(ContractError):
            DelegateRequest.from_args({"task": "x", "task_type": "nope"})
        with self.assertRaises(ContractError):
            DelegateRequest.from_args({"task": "x", "files": [{"path": "a", "start_line": 5, "end_line": 2}]})
        with self.assertRaises(ContractError):
            DelegateRequest.from_args({"task": "x", "classification": "secret"})
        r = DelegateRequest.from_args({"task": " x ", "strategy": "parallel", "files": ["a.py", {"path": "b.py", "start_line": 1}]})
        self.assertEqual(r.strategy, "independent")
        self.assertEqual(r.task, "x")
        self.assertEqual(len(r.files), 2)


def decision(hosted=False):
    return PolicyDecision(classification="public" if hosted else "internal", hosted_allowed=hosted, allowed_hosted_providers=["cloud"] if hosted else [])


class RouterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = make_settings(Path(self.tmp.name))
        self.local = FakeProvider("ollama", "local", local_models("qwen3.5:9b", "mimo-v2.6:latest", "granite4.2:8b", "nomic-embed-text"))
        self.local._models[3].advertised = ["embedding"]
        self.hosted = FakeProvider("cloud", "hosted", [DiscoveredModel(model="big-model", context_length=128000)])
        self.registry = Registry(self.settings, {"ollama": self.local, "cloud": self.hosted})
        self.registry.refresh()
        self.breaker = CircuitBreaker()
        self.router = Router(self.registry, self.breaker, 16384)

    def tearDown(self):
        self.tmp.cleanup()

    def plan(self, hosted=False, chars=1000, **kw):
        return self.router.plan(DelegateRequest(task="t", **kw), decision(hosted), chars)

    def test_capability_selection(self):
        self.assertEqual(self.plan(task_type="code_generation").primary.model, "qwen3.5:9b")
        self.assertEqual(self.plan(task_type="log_analysis").primary.model, "granite4.2:8b")
        self.assertEqual(self.plan(task_type="documentation").primary.model, "mimo-v2.6:latest")

    def test_embedding_model_never_chosen(self):
        p = self.plan(task_type="general", strategy="independent", max_models=4)
        self.assertNotIn("ollama/nomic-embed-text", [e.id for e in p.independent])

    def test_verified_evidence_beats_hypothesis(self):
        self.registry.get("ollama/qwen3.5:9b").verified = {"coding": {"passed": 0, "total": 5}}
        self.registry.get("ollama/mimo-v2.6:latest").verified = {"coding": {"passed": 5, "total": 5}}
        self.assertEqual(self.plan(task_type="code_generation").primary.model, "mimo-v2.6:latest")

    def test_hosted_only_when_allowed_and_used_as_escalation(self):
        p = self.plan(task_type="code_generation")
        self.assertTrue(all(e.location == "local" for e in [p.primary, *p.escalation]))
        p = self.plan(task_type="code_generation", hosted=True)
        self.assertEqual(p.primary.location, "local")
        self.assertEqual(p.escalation[0].id, "hosted:cloud/big-model")
        p = self.plan(task_type="code_generation", hosted=True, strategy="local_only")
        self.assertTrue(all(e.location == "local" for e in [p.primary, *p.escalation]))

    def test_hosted_tiers_escalate_in_tier_order(self):
        # Tier 2 is registered first and gets the better score; tier 1 must still come first.
        tier2 = FakeProvider("backup", "hosted", [DiscoveredModel(model="b", context_length=128000)], tier=2)
        tier1 = FakeProvider("cloud", "hosted", [DiscoveredModel(model="big-model", context_length=128000)], tier=1)
        registry = Registry(self.settings, {"ollama": self.local, "backup": tier2, "cloud": tier1})
        registry.refresh()
        registry.get("hosted:backup/b").priority = 99
        router = Router(registry, self.breaker, 16384)
        d = PolicyDecision(classification="public", hosted_allowed=True, allowed_hosted_providers=["cloud", "backup"])
        p = router.plan(DelegateRequest(task="t", task_type="code_generation"), d, 1000)
        self.assertEqual(p.primary.location, "local")
        self.assertEqual([e.id for e in p.escalation[:2]], ["hosted:cloud/big-model", "hosted:backup/b"])

    def test_context_too_large_for_local_goes_hosted_or_none(self):
        p = self.plan(hosted=True, chars=200_000)
        self.assertEqual(p.primary.location, "hosted")
        p = self.plan(hosted=False, chars=200_000)
        self.assertEqual(p.strategy, "none")

    def test_strategies(self):
        p = self.plan(task_type="code_review", strategy="independent", max_models=2)
        self.assertEqual(p.strategy, "independent")
        self.assertEqual(len(p.independent), 2)
        p = self.plan(task_type="code_generation", strategy="sequential", hosted=True)
        self.assertEqual(p.reviewer.location, "hosted")
        p = self.plan(task_type="code_generation", strategy="sequential")
        self.assertNotEqual(p.reviewer.model, p.primary.model)

    def test_open_breaker_excludes_model(self):
        for _ in range(3):
            self.breaker.record_failure("ollama/qwen3.5:9b")
        self.assertNotEqual(self.plan(task_type="code_generation").primary.model, "qwen3.5:9b")

    def test_explicit_models_keep_order(self):
        p = self.plan(models=["granite4.2:8b", "qwen3.5:9b", "nope"], task_type="code_generation")
        self.assertEqual(p.primary.model, "granite4.2:8b")
        self.assertTrue(any("nope" in r for r in p.reasons))

    def test_loaded_model_bonus(self):
        self.local._models[1].loaded = True  # mimo already in VRAM
        self.registry.refresh(force=True)
        self.assertEqual(self.plan(task_type="code_review").primary.model, "mimo-v2.6:latest")


if __name__ == "__main__":
    unittest.main()
