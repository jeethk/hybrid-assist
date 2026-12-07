"""Opt-in write-to-new-file mode: Claude reviews a written draft instead of re-typing it."""

import os
import tempfile
import unittest
from pathlib import Path

from helpers import FakeProvider, TempWorkspace, isolated_env, local_models, make_settings, output_json

isolated_env()

from hybrid_assist.contracts import DelegateRequest  # noqa: E402
from hybrid_assist.core.orchestrator import Orchestrator  # noqa: E402
from hybrid_assist.core.writer import file_content, write_new_file  # noqa: E402
from hybrid_assist.observability.trace import Tracer  # noqa: E402
from hybrid_assist.render import render_response  # noqa: E402
from hybrid_assist.security.policy import load_policy  # noqa: E402
from hybrid_assist.settings import Settings  # noqa: E402

TESTS = "import pytest\n\n\ndef test_a():\n    assert 1 + 1 == 2\n"
GOOD = output_json(summary="Tests.", proposal={"kind": "code", "language": "python", "content": f"```python\n{TESTS}```"})
BROKEN = output_json(summary="Broken.", proposal={"kind": "code", "language": "python", "content": "def test_a(:\n"})


class WriterUnitTests(unittest.TestCase):
    def setUp(self):
        self.ws = TempWorkspace(policy='classification = "public"\n', files={"src/app.py": "x = 1\n", ".env": "K=1\n"})
        self.policy = load_policy(self.ws.root, "internal")

    def tearDown(self):
        self.ws.cleanup()

    def write(self, raw, body="hello\n"):
        return write_new_file(self.policy, self.ws.root, raw, body)

    def test_creates_new_file_and_parent_dirs(self):
        self.assertEqual(self.write("tests/unit/test_app.py", TESTS), ("tests/unit/test_app.py", ""))
        self.assertEqual((self.ws.root / "tests/unit/test_app.py").read_text(), TESTS)

    def test_refuses_existing_files_and_dirs(self):
        rel, err = self.write("src/app.py")
        self.assertEqual(rel, "")
        self.assertIn("already exists", err)
        self.assertEqual((self.ws.root / "src/app.py").read_text(), "x = 1\n")
        self.assertIn("already exists", self.write("src")[1])

    def test_refuses_outside_root_protected_and_secret_paths(self):
        self.assertIn("outside the workspace", self.write("../escape.py")[1])
        self.assertIn("outside the workspace", self.write("/tmp/escape.py")[1])
        self.assertIn("protected directory", self.write(".git/hooks/pre-commit")[1])
        self.assertIn("protected directory", self.write(".hybrid-assist/policy2.toml")[1])
        self.assertIn("deny list", self.write("config/.env.local")[1])
        self.assertIn("deny list", self.write("keys/id_rsa")[1])

    def test_refuses_symlinked_directory_leaving_the_root(self):
        outside = tempfile.mkdtemp()
        os.symlink(outside, self.ws.root / "link")
        self.assertIn("outside the workspace", self.write("link/x.py")[1])
        self.assertEqual(os.listdir(outside), [])

    def test_refuses_dangling_symlink_target(self):
        os.symlink("/tmp/does-not-exist-ha", self.ws.root / "dangling.py")
        self.assertIn("already exists", self.write("dangling.py")[1])

    def test_size_limit(self):
        self.assertIn("limit", self.write("big.txt", "x" * 300_000)[1])

    def test_file_content_unwraps_code_fences(self):
        self.assertEqual(file_content("code", f"```python\n{TESTS}```"), TESTS)
        self.assertEqual(file_content("text", "# Title"), "# Title\n")


class WriterOrchestratorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def run_delegate(self, script, policy='classification = "public"\n', enabled=True, **kw):
        ws = TempWorkspace(policy=policy, files={"src/app.py": "x = 1\n"})
        self.addCleanup(ws.cleanup)
        local = FakeProvider("ollama", "local", local_models("qwen3.5:9b"), {"qwen3.5:9b": script})
        orc = Orchestrator(make_settings(self.state, write_new_files=enabled), providers={"ollama": local},
                           tracer=Tracer(self.state), workspace_root=ws.root, sleep=lambda s: None)
        kw.setdefault("task_type", "test_generation")
        req = DelegateRequest(task="write tests", language="python", workspace=str(ws.root), write_to="tests/test_app.py", **kw)
        return orc.delegate(req), ws.root / "tests/test_app.py"

    def test_writes_validated_tests_and_tells_claude(self):
        resp, path = self.run_delegate([GOOD])
        self.assertEqual(resp.written, "tests/test_app.py")
        self.assertEqual(path.read_text(), TESTS)
        text = render_response(resp)
        self.assertIn("WROTE NEW FILE tests/test_app.py", text)
        self.assertIn("do not re-type it", text)

    def test_nothing_written_when_off_or_forbidden_or_invalid(self):
        for kwargs, expect in (
            ({"enabled": False}, "writing files is off"),
            ({"policy": 'classification = "public"\nallow_new_files = false\n'}, "allow_new_files = false"),
            ({"script": [BROKEN]}, "only results that passed every check"),
            ({"task_type": "code_review"}, "only code_generation"),
        ):
            script = kwargs.pop("script", [GOOD])
            resp, path = self.run_delegate(script, **kwargs)
            self.assertFalse(path.exists(), kwargs)
            self.assertEqual(resp.written, "")
            self.assertTrue(any(expect in w for w in resp.warnings), (kwargs, resp.warnings))

    def test_policy_can_enable_when_plugin_option_is_off(self):
        resp, path = self.run_delegate([GOOD], policy='classification = "public"\nallow_new_files = true\n', enabled=False)
        self.assertTrue(path.exists())

    def test_option_from_env(self):
        s = Settings.load(env={"HYBRID_ASSIST_WRITE_NEW_FILES": "true"}, config_file=self.state / "none.toml")
        self.assertTrue(s.write_new_files)
        self.assertFalse(Settings.load(env={}, config_file=self.state / "none.toml").write_new_files)


if __name__ == "__main__":
    unittest.main()
