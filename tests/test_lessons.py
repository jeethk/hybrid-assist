"""Regression tests for problems found while setting up FreeLLMAPI (7 Dec 2026)."""

import io
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from helpers import ROOT, isolated_env, make_settings

isolated_env()

from hybrid_assist import cli  # noqa: E402
from hybrid_assist.core import orchestrator as orch_mod  # noqa: E402
from hybrid_assist.settings import HostedProviderConfig  # noqa: E402


class PolicyInitTests(unittest.TestCase):
    """`policy init` inside a project of a bigger git repo once wrote the policy at the
    repo root, where it silently covered every sibling project."""

    def run_cli(self, cwd, *args):
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "HYBRID_ASSIST_OLLAMA_BASE_URL": "http://127.0.0.1:9"}
        env.pop("CLAUDE_PROJECT_DIR", None)
        return subprocess.run([sys.executable, "-m", "hybrid_assist", "policy", *args], cwd=cwd, env=env,
                              capture_output=True, text=True, timeout=60)

    def test_init_below_git_root_requires_a_choice(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            (repo / ".git").mkdir()
            project = repo / "project"
            project.mkdir()
            r = self.run_cli(project, "init")
            self.assertEqual(r.returncode, 1)
            self.assertIn("--here", r.stdout)
            self.assertFalse((repo / ".hybrid-assist").exists())
            self.assertEqual(self.run_cli(project, "init", "--here").returncode, 0)
            self.assertTrue((project / ".hybrid-assist" / "policy.toml").is_file())
            other = repo / "other"
            other.mkdir()
            self.assertEqual(self.run_cli(other, "init", "--git-root").returncode, 0)
            self.assertTrue((repo / ".hybrid-assist" / "policy.toml").is_file())

    def test_init_at_git_root_needs_no_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            (repo / ".git").mkdir()
            self.assertEqual(self.run_cli(repo, "init").returncode, 0)


class StatusWarningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = make_settings(Path(self.tmp.name), hosted_enabled=True)
        self.settings.hosted = [HostedProviderConfig(name="FreeLLMAPI", api_type="openai", base_url="http://127.0.0.1:31415/v1", model="", api_key="k")]

    def tearDown(self):
        self.tmp.cleanup()

    def test_claude_routed_through_gateway_is_flagged(self):
        """FreeLLMAPI's "connect Claude Code" button set ANTHROPIC_BASE_URL, so Claude itself
        was answered by free models instead of the user's subscription."""
        w = orch_mod.claude_routing_warning(self.settings, {"ANTHROPIC_BASE_URL": "http://127.0.0.1:31415"})
        self.assertIn("FreeLLMAPI", w)
        self.assertIn("not your Claude subscription", w)
        self.assertEqual(orch_mod.claude_routing_warning(self.settings, {}), "")

    def test_stale_server_is_flagged(self):
        """/reload-plugins does not restart a running MCP server after a code change."""
        with mock.patch.object(orch_mod, "STARTED_AT", time.time() + 3600):
            self.assertFalse(orch_mod.server_info()["code_changed_since_start"])
        with mock.patch.object(orch_mod, "STARTED_AT", 0.0):
            info = orch_mod.server_info()
        self.assertTrue(info["code_changed_since_start"])
        self.assertIn("Reconnect", info["action"])


class CliHostedBenchmarkTests(unittest.TestCase):
    def test_hosted_only_without_provider_explains_where_the_key_is(self):
        """The plugin's API key reaches only the MCP server, not the terminal CLI."""
        out = io.StringIO()
        with redirect_stdout(out), mock.patch.dict(os.environ, {"HYBRID_ASSIST_OLLAMA_BASE_URL": "http://127.0.0.1:9"}):
            code = cli.main(["benchmark", "--hosted-only"])
        self.assertEqual(code, 1)
        self.assertIn("hybrid_benchmark", out.getvalue())


if __name__ == "__main__":
    unittest.main()


class AggregateGatewayErrorTests(unittest.TestCase):
    def test_mixed_rate_limit_and_not_found_is_temporary(self):
        from hybrid_assist.providers.base import ProviderError, TRANSIENT, UNAVAILABLE
        from hybrid_assist.providers.hosted import classify_unavailable
        msg = ('HTTP 502: All 6 routed attempt(s) failed with upstream provider errors '
               '(rate_limited x3, provider_bad_request x1, timeout x1, model_not_found x1)')
        self.assertEqual(classify_unavailable(ProviderError(msg, TRANSIENT, 502)).kind, TRANSIENT)
        plain = "HTTP 404: model_not_found: no such model 'foo'"
        self.assertEqual(classify_unavailable(ProviderError(plain, TRANSIENT, 404)).kind, UNAVAILABLE)


class ConfigTierNumberTests(unittest.TestCase):
    def test_config_file_provider_is_tier_1_when_no_plugin_tiers(self):
        import tempfile
        from pathlib import Path
        from hybrid_assist.settings import Settings
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "config.toml"
            cfg.write_text('hosted_enabled = true\n[[hosted]]\nname = "G"\nbase_url = "http://x/v1"\napi_key_env = "G_KEY"\n')
            s = Settings.load(env={"G_KEY": "k"}, config_file=cfg)
            self.assertEqual([(h.name, h.tier) for h in s.hosted], [("G", 1)])
            s = Settings.load(env={"G_KEY": "k", "HYBRID_ASSIST_HOSTED_BASE_URL": "http://y/v1"}, config_file=cfg)
            self.assertEqual([h.tier for h in s.hosted], [1, 2])
