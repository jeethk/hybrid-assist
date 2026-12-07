"""Changes made after the 7 Dec 2026 token measurement: whole files to hosted tiers,
no delegation of short answers about small material, and cheap verification."""

import tempfile
import unittest
from pathlib import Path

from helpers import FakeProvider, TempWorkspace, isolated_env, local_models, make_settings, output_json

isolated_env()

from hybrid_assist.contracts import DelegateRequest, FileSpec, Finding  # noqa: E402
from hybrid_assist.core.orchestrator import Orchestrator  # noqa: E402
from hybrid_assist.evaluation.validators import check_evidence  # noqa: E402
from hybrid_assist.observability.trace import Tracer  # noqa: E402
from hybrid_assist.providers.base import DiscoveredModel  # noqa: E402
from hybrid_assist.render import render_response  # noqa: E402
from hybrid_assist.settings import Settings  # noqa: E402

LOG_LINE = "2026-12-01T10:00:{:02d}Z INFO orders-svc request ok id={}\n"
EVIDENCE_LINE = "2026-12-01T10:05:00Z ERROR pool exhausted: 20/20 connections in use"


def big_log(n: int) -> str:
    body = "".join(LOG_LINE.format(i % 60, i) for i in range(n))
    return body + EVIDENCE_LINE + "\n" + body


FINDINGS = output_json(
    summary="Pool exhaustion.",
    proposal={"kind": "text", "language": "", "content": ""},
    findings=[
        {"title": "Pool exhausted", "detail": "DB pool too small", "severity": "high", "evidence": EVIDENCE_LINE},
        {"title": "Invented", "detail": "made up", "severity": "low", "evidence": "FATAL kernel panic in module xyz"},
    ],
)


class SavingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.ws = TempWorkspace(
            policy='classification = "public"\n',
            files={"svc.log": big_log(2000), "small.diff": "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a = 1\n+a = 2\n"},
        )

    def tearDown(self):
        self.ws.cleanup()
        self.tmp.cleanup()

    def build(self, hosted=True, local_script=None, hosted_script=None, **kw):
        local = FakeProvider("ollama", "local", local_models("qwen3.5:9b"), local_script or {})
        providers = {"ollama": local}
        cloud = None
        if hosted:
            cloud = FakeProvider("cloud", "hosted", [DiscoveredModel(model="auto", context_length=104857)], hosted_script or {})
            providers["cloud"] = cloud
        kw.setdefault("condense_logs_over", 0)  # these tests are about whole files; condensing has its own tests
        settings = make_settings(self.state, hosted_enabled=hosted, **kw)
        orc = Orchestrator(settings, providers=providers, tracer=Tracer(self.state), workspace_root=self.ws.root, sleep=lambda s: None)
        return orc, local, cloud

    def req(self, **kw):
        kw.setdefault("task", "find the root cause")
        kw.setdefault("task_type", "log_analysis")
        kw["files"] = [FileSpec(path=f) for f in kw.get("files", [])]
        return DelegateRequest(workspace=str(self.ws.root), **kw)

    # ------------------------------------------------------------ whole files to hosted
    def test_large_material_goes_whole_to_hosted_and_skips_local(self):
        orc, local, cloud = self.build(hosted_script={"auto": [FINDINGS]})
        resp = orc.delegate(self.req(files=["svc.log"]))
        self.assertEqual(resp.status, "completed")
        self.assertEqual(local.calls, [])  # too big for the local context window
        self.assertTrue(EVIDENCE_LINE in cloud.calls[0]["user"])
        self.assertFalse("[context truncated]" in cloud.calls[0]["user"])
        self.assertTrue(resp.material_complete)
        self.assertGreater(resp.material_chars, 24_000)

    def test_without_hosted_material_is_cut_to_local_limit(self):
        orc, local, _ = self.build(hosted=False, local_script={"qwen3.5:9b": [FINDINGS]})
        resp = orc.delegate(self.req(files=["svc.log"]))
        self.assertEqual(len(local.calls), 1)
        self.assertTrue("[context truncated]" in local.calls[0]["user"])
        self.assertFalse(resp.material_complete)
        self.assertTrue(any("truncated to 24000" in w for w in resp.warnings))
        self.assertIn("CUT SHORT", render_response(resp))

    def test_local_only_strategy_keeps_local_limit(self):
        orc, local, cloud = self.build(local_script={"qwen3.5:9b": [FINDINGS]})
        orc.delegate(self.req(files=["svc.log"], strategy="local_only"))
        self.assertEqual(cloud.calls, [])
        self.assertTrue("[context truncated]" in local.calls[0]["user"])

    # ------------------------------------------------------------ too small to pay off
    def test_small_short_answer_task_is_declined_without_model_calls(self):
        orc, local, cloud = self.build()
        resp = orc.delegate(self.req(task="review", task_type="code_review", files=["small.diff"]))
        self.assertEqual(resp.status, "no_delegation")
        self.assertIn("min_delegate_chars", " ".join(resp.warnings))
        self.assertEqual(local.calls + cloud.calls, [])

    def test_small_material_still_delegated_for_long_output_or_explicit_requests(self):
        orc, local, _ = self.build(local_script={"qwen3.5:9b": [output_json(
            proposal={"kind": "code", "language": "python", "content": "def test_a():\n    assert True\n"})]})
        self.assertEqual(orc.delegate(self.req(task="tests", task_type="test_generation", language="python",
                                               files=["small.diff"])).status, "completed")
        orc, local, _ = self.build(local_script={"qwen3.5:9b": [FINDINGS]})
        resp = orc.delegate(self.req(task="review", task_type="code_review", files=["small.diff"], models=["ollama/qwen3.5:9b"]))
        self.assertNotEqual(resp.status, "no_delegation")

    def test_min_delegate_chars_zero_disables_the_rule(self):
        orc, local, _ = self.build(hosted=False, min_delegate_chars=0, local_script={"qwen3.5:9b": [FINDINGS]})
        resp = orc.delegate(self.req(task="review", task_type="code_review", files=["small.diff"]))
        self.assertNotEqual(resp.status, "no_delegation")

    # ------------------------------------------------------------ cheap verification
    def test_evidence_quotes_are_checked_against_the_material(self):
        orc, _, _ = self.build(hosted_script={"auto": [FINDINGS]})
        resp = orc.delegate(self.req(files=["svc.log"]))
        self.assertIn("evidence quotes found in the material: 1/2", resp.checks)
        self.assertTrue(any("evidence not found" in w and "Invented" in w for w in resp.warnings))
        text = render_response(resp)
        self.assertIn("Checked by Hybrid Assist: json schema, evidence quotes found in the material: 1/2", text)
        self.assertIn("the model saw all", text)
        self.assertIn("found at svc.log:2001", text)
        self.assertIn("NOT found in the files", text)
        self.assertIn("check only the findings marked NOT found", text)
        self.assertEqual((resp.evidence_located, resp.evidence_quoted), (1, 2))

    def test_all_evidence_located_tells_claude_not_to_search_again(self):
        good = output_json(summary="Pool exhaustion.", proposal={"kind": "text", "language": "", "content": ""},
                           findings=[{"title": "Pool exhausted", "detail": "d", "severity": "high", "evidence": EVIDENCE_LINE}])
        orc, _, _ = self.build(hosted_script={"auto": [good]})
        text = render_response(orc.delegate(self.req(files=["svc.log"])))
        self.assertIn("All 1 evidence quotes were found verbatim", text)
        self.assertIn("do not search for them again", text)

    def test_locate_evidence_gives_file_and_line(self):
        from hybrid_assist.evaluation.validators import locate_evidence
        fs = [Finding("a", "", evidence="  raise ValueError('negative amount')"), Finding("b", "", evidence="nothing like this here")]
        self.assertEqual(locate_evidence(fs, {"src/b.py": "def charge(a):\n    if a < 0:\n        raise ValueError('negative amount')\n"}), (1, 2))
        self.assertEqual((fs[0].verified_at, fs[1].verified_at), ("src/b.py:3", ""))

    def test_check_evidence_ignores_line_numbers_quotes_and_ellipses(self):
        src = "   41| def charge(amount):\n   42|     if amount < 0:\n   43|         raise ValueError('negative amount')\n"
        found, quoted, missing = check_evidence([
            Finding("a", "", evidence="line 43: raise ValueError('negative amount')"),
            Finding("b", "", evidence="`def charge(amount):` ... something not there at all"),
            Finding("c", "", evidence="see line 40"),
            Finding("d", "", evidence="raise KeyError('missing customer id')"),
        ], src)
        self.assertEqual((found, quoted), (2, 3))
        self.assertEqual(missing, ["d"])

    def test_settings_from_env(self):
        s = Settings.load(env={"HYBRID_ASSIST_HOSTED_MAX_CONTEXT_CHARS": "50000", "HYBRID_ASSIST_MIN_DELEGATE_CHARS": "0"},
                          config_file=self.state / "none.toml")
        self.assertEqual((s.hosted_max_context_chars, s.min_delegate_chars, s.max_context_chars), (50000, 0, 24000))
        self.assertEqual(s.max_file_bytes, 1_000_000)


class CondenseTests(unittest.TestCase):
    setUp, tearDown, build, req = SavingsTests.setUp, SavingsTests.tearDown, SavingsTests.build, SavingsTests.req

    def test_large_log_is_condensed_and_fits_a_local_model(self):
        orc, local, cloud = self.build(condense_logs_over=20_000, local_script={"qwen3.5:9b": [FINDINGS]})
        resp = orc.delegate(self.req(files=["svc.log"]))
        self.assertEqual(len(local.calls), 1)  # small enough for local now
        self.assertEqual(cloud.calls, [])
        sent = local.calls[0]["user"]
        self.assertLess(len(sent), 5_000)
        self.assertTrue(EVIDENCE_LINE in sent)  # the rare line survives
        self.assertTrue("occurs 4000 times" in sent)
        self.assertEqual(resp.condensed, ["svc.log: kept 4 of 4001 lines"])
        text = render_response(resp)
        self.assertIn("the model saw a condensed log (svc.log: kept 4 of 4001 lines", text)
        self.assertIn("found at svc.log:2001", text)  # located in the real file

    def test_condensed_log_is_not_declined_as_too_small(self):
        orc, local, _ = self.build(condense_logs_over=20_000, local_script={"qwen3.5:9b": [FINDINGS]})
        self.assertNotEqual(orc.delegate(self.req(files=["svc.log"])).status, "no_delegation")

    def test_not_condensed_for_other_tasks_or_non_logs(self):
        from hybrid_assist.core.condense import condense, looks_like_log
        self.assertFalse(looks_like_log("def f():\n    return 1\n" * 50))
        self.assertTrue(looks_like_log(big_log(30)))
        orc, _, cloud = self.build(condense_logs_over=20_000, hosted_script={"auto": [FINDINGS]})
        resp = orc.delegate(self.req(task="summarise", task_type="summarization", files=["svc.log"]))
        self.assertEqual(resp.condensed, [])
        text, kept, total = condense(big_log(30) + "x\n")
        self.assertIn("     1| 2026-12-01T10:00:00Z", text)


if __name__ == "__main__":
    unittest.main()


class ChunkedSummaryTests(unittest.TestCase):
    setUp, tearDown, build, req = SavingsTests.setUp, SavingsTests.tearDown, SavingsTests.build, SavingsTests.req

    def _doc(self):
        lines = [f"Paragraph {i}: background text about the platform and its history, nothing decided here." for i in range(2000)]
        lines[1500] = "Decision: event retention is 30 days."
        (self.ws.root / "doc.md").write_text("\n".join(lines) + "\n")

    def part_output(self):
        return output_json(summary="Part summary.", proposal={"kind": "text", "language": "", "content": "notes"},
                           findings=[{"title": "Retention", "detail": "30 days", "severity": "info",
                                      "evidence": "Decision: event retention is 30 days."}])

    def test_local_only_summary_is_done_in_parts_and_combined(self):
        self._doc()
        orc, local, _ = self.build(hosted=False, local_script={"qwen3.5:9b": [self.part_output()]})
        resp = orc.delegate(self.req(task="summarise", task_type="summarization", files=["doc.md"]))
        self.assertEqual(resp.status, "completed")
        self.assertGreater(resp.parts, 1)
        self.assertEqual(len(local.calls), resp.parts + 1)  # each part, then the combine call
        self.assertTrue(resp.material_complete)
        self.assertTrue(any("Decision: event retention is 30 days." in c["user"] for c in local.calls[:-1]))
        self.assertIn("Part 1 of", local.calls[-1]["user"])
        text = render_response(resp)
        self.assertIn(f"summarised in {resp.parts} parts and then combined", text)
        self.assertIn("found at doc.md:1501", text)

    def test_max_chunks_limits_parts_and_says_so(self):
        self._doc()
        orc, local, _ = self.build(hosted=False, max_chunks=2, local_script={"qwen3.5:9b": [self.part_output()]})
        resp = orc.delegate(self.req(task="summarise", task_type="summarization", files=["doc.md"]))
        self.assertEqual(resp.parts, 2)
        self.assertFalse(resp.material_complete)
        self.assertTrue(any("only the first 2 were read" in w for w in resp.warnings))

    def test_hosted_allowed_sends_whole_document_instead(self):
        self._doc()
        orc, local, cloud = self.build(hosted_script={"auto": [self.part_output()]})
        resp = orc.delegate(self.req(task="summarise", task_type="summarization", files=["doc.md"]))
        self.assertEqual(resp.parts, 0)
        self.assertEqual(len(cloud.calls), 1)
        self.assertEqual(local.calls, [])


class ChunkMergeTests(unittest.TestCase):
    setUp, tearDown, build, req = SavingsTests.setUp, SavingsTests.tearDown, SavingsTests.build, SavingsTests.req
    _doc, part_output = ChunkedSummaryTests._doc, ChunkedSummaryTests.part_output

    def test_duplicate_part_findings_are_merged_and_checked_against_the_document(self):
        self._doc()
        orc, local, _ = self.build(hosted=False, local_script={"qwen3.5:9b": [self.part_output()]})
        resp = orc.delegate(self.req(task="summarise", task_type="summarization", files=["doc.md"]))
        self.assertGreater(resp.parts, 2)
        self.assertEqual(len(resp.result.findings), 1)  # every part and the combine quoted the same line
        self.assertIn("evidence quotes found in the material: 1/1", resp.checks)
