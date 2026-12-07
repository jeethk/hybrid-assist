import tempfile
import unittest
from pathlib import Path

from helpers import TempWorkspace, isolated_env

isolated_env()

from hybrid_assist.security.policy import decide, load_policy  # noqa: E402
from hybrid_assist.settings import Settings  # noqa: E402


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Path(self.tmp.name) / "config.toml"

    def tearDown(self):
        self.tmp.cleanup()

    def test_precedence_plugin_env_file_default(self):
        self.cfg.write_text('[general]\nollama_base_url = "http://file:1"\nmax_attempts = 3\n')
        env = {"HYBRID_ASSIST_OLLAMA_BASE_URL": "http://env:1", "CLAUDE_PLUGIN_OPTION_OLLAMA_BASE_URL": "http://plugin:1"}
        s = Settings.load(env=env, config_file=self.cfg)
        self.assertEqual(s.ollama_base_url, "http://plugin:1")
        self.assertEqual(s.max_attempts, 3)  # from file
        s = Settings.load(env={"HYBRID_ASSIST_OLLAMA_BASE_URL": "http://env:1"}, config_file=self.cfg)
        self.assertEqual(s.ollama_base_url, "http://env:1")
        s = Settings.load(env={}, config_file=Path(self.tmp.name) / "missing.toml")
        self.assertEqual(s.ollama_base_url, "http://127.0.0.1:11434")

    def test_unexpanded_placeholder_is_empty(self):
        s = Settings.load(env={"HYBRID_ASSIST_HOSTED_API_KEY": "${user_config.hosted_api_key}", "HYBRID_ASSIST_HOSTED_BASE_URL": "${user_config.x}"}, config_file=self.cfg)
        self.assertEqual(s.hosted, [])

    def test_api_key_in_config_file_is_ignored(self):
        self.cfg.write_text('[general]\nhosted_api_key = "sk-should-not-be-used-123"\nhosted_base_url = "http://h/v1"\n')
        s = Settings.load(env={}, config_file=self.cfg)
        self.assertTrue(any("API key" in w for w in s.warnings))
        self.assertTrue(all(not h.api_key for h in s.hosted))

    def test_hosted_table_reads_key_from_named_env(self):
        self.cfg.write_text(
            '[[hosted]]\nname = "kilo"\napi_type = "openai"\nbase_url = "https://gw/v1"\nmodel = "m"\napi_key_env = "KILO_KEY"\n'
            '[[hosted]]\nname = "bad"\nbase_url = "https://x"\nmodel = "m"\napi_key = "inline"\n'
        )
        s = Settings.load(env={"KILO_KEY": "secret", "HYBRID_ASSIST_HOSTED_ENABLED": "true"}, config_file=self.cfg)
        kilo = next(h for h in s.hosted if h.name == "kilo")
        self.assertTrue(kilo.configured)
        bad = next(h for h in s.hosted if h.name == "bad")
        self.assertFalse(bad.configured)
        self.assertEqual([h.name for h in s.configured_hosted], ["kilo"])

    def test_hosted_disabled_means_none_configured(self):
        env = {"HYBRID_ASSIST_HOSTED_BASE_URL": "http://h/v1", "HYBRID_ASSIST_HOSTED_MODEL": "m", "HYBRID_ASSIST_HOSTED_API_KEY": "k"}
        self.assertEqual(Settings.load(env=env, config_file=self.cfg).configured_hosted, [])
        env["HYBRID_ASSIST_HOSTED_ENABLED"] = "true"
        self.assertEqual(len(Settings.load(env=env, config_file=self.cfg).configured_hosted), 1)

    def test_two_hosted_tiers_from_plugin_options(self):
        env = {
            "HYBRID_ASSIST_HOSTED_ENABLED": "true",
            "CLAUDE_PLUGIN_OPTION_HOSTED_NAME": "freellmapi", "CLAUDE_PLUGIN_OPTION_HOSTED_BASE_URL": "http://a/v1",
            "CLAUDE_PLUGIN_OPTION_HOSTED_MODEL": "m1", "CLAUDE_PLUGIN_OPTION_HOSTED_API_KEY": "k1",
            "CLAUDE_PLUGIN_OPTION_HOSTED2_NAME": "backup", "CLAUDE_PLUGIN_OPTION_HOSTED2_BASE_URL": "http://b/v1",
            "CLAUDE_PLUGIN_OPTION_HOSTED2_MODEL": "m2", "CLAUDE_PLUGIN_OPTION_HOSTED2_API_KEY": "k2",
            "HYBRID_ASSIST_HOSTED2_API_TYPE": "${user_config.hosted2_api_type}",  # unexpanded -> default
        }
        s = Settings.load(env=env, config_file=self.cfg)
        self.assertEqual([(h.name, h.tier, h.api_type) for h in s.configured_hosted],
                         [("freellmapi", 1, "openai"), ("backup", 2, "openai")])
        order = s.public_view()["escalation_order"]
        self.assertEqual(order[1:3], ["hosted tier 1: freellmapi (m1)", "hosted tier 2: backup (m2)"])
        self.assertTrue(order[-1].startswith("Claude"))

    def test_tier2_api_key_in_config_file_is_ignored(self):
        self.cfg.write_text('[general]\nhosted2_api_key = "sk-nope"\nhosted2_base_url = "http://b/v1"\nhosted2_model = "m"\n')
        s = Settings.load(env={}, config_file=self.cfg)
        self.assertEqual(s.hosted[0].api_key, "")
        self.assertTrue(any("API key" in w for w in s.warnings))

    def test_public_view_has_no_secret(self):
        env = {"HYBRID_ASSIST_HOSTED_BASE_URL": "http://h/v1", "HYBRID_ASSIST_HOSTED_MODEL": "m", "HYBRID_ASSIST_HOSTED_API_KEY": "super-secret-key"}
        view = Settings.load(env=env, config_file=self.cfg).public_view()
        self.assertNotIn("super-secret-key", str(view))
        self.assertEqual(view["hosted_providers"][0]["api_key"], "set")

    def test_bad_values_fall_back_with_warning(self):
        s = Settings.load(env={"HYBRID_ASSIST_MAX_ATTEMPTS": "lots", "HYBRID_ASSIST_DEFAULT_CLASSIFICATION": "open"}, config_file=self.cfg)
        self.assertEqual(s.max_attempts, 2)
        self.assertEqual(s.default_classification, "internal")
        self.assertEqual(len(s.warnings), 2)


def _decide(policy, requested=None, restricted=(), hosted_enabled=True, configured=("default",), allow=True):
    return decide(policy, hosted_enabled=hosted_enabled, configured_hosted=list(configured), requested_classification=requested, restricted_reasons=list(restricted), allow_hosted_request=allow)


class PolicyTests(unittest.TestCase):
    def test_no_policy_file_fails_closed(self):
        ws = TempWorkspace()
        d = _decide(load_policy(ws.root))
        self.assertEqual(d.classification, "internal")
        self.assertFalse(d.hosted_allowed)
        ws.cleanup()

    def test_public_allows_hosted(self):
        ws = TempWorkspace(policy='classification = "public"\n')
        d = _decide(load_policy(ws.root))
        self.assertTrue(d.hosted_allowed)
        self.assertEqual(d.allowed_hosted_providers, ["default"])
        ws.cleanup()

    def test_request_can_tighten_but_not_loosen(self):
        ws = TempWorkspace(policy='classification = "internal"\nallow_hosted_internal = true\n')
        policy = load_policy(ws.root)
        self.assertTrue(_decide(policy).hosted_allowed)
        loosen = _decide(policy, requested="public")
        self.assertEqual(loosen.classification, "internal")
        tighten = _decide(policy, requested="restricted")
        self.assertEqual(tighten.classification, "restricted")
        self.assertFalse(tighten.hosted_allowed)
        ws.cleanup()

    def test_internal_needs_opt_in(self):
        ws = TempWorkspace(policy='classification = "internal"\n')
        self.assertFalse(_decide(load_policy(ws.root)).hosted_allowed)
        ws.cleanup()

    def test_restricted_paths_and_reasons(self):
        ws = TempWorkspace(policy='classification = "public"\n')
        d = _decide(load_policy(ws.root), restricted=["'x' matches restricted_paths"])
        self.assertEqual(d.classification, "restricted")
        self.assertFalse(d.hosted_allowed)
        ws.cleanup()

    def test_broken_policy_is_restricted(self):
        ws = TempWorkspace(policy="classification = = broken")
        policy = load_policy(ws.root)
        self.assertEqual(policy.classification, "restricted")
        self.assertTrue(policy.errors)
        ws.cleanup()

    def test_unknown_classification_is_restricted(self):
        ws = TempWorkspace(policy='classification = "open"\n')
        self.assertEqual(load_policy(ws.root).classification, "restricted")
        ws.cleanup()

    def test_provider_allowlist(self):
        ws = TempWorkspace(policy='classification = "public"\nhosted_providers = ["kilo"]\n')
        d = _decide(load_policy(ws.root), configured=("default", "kilo"))
        self.assertEqual(d.allowed_hosted_providers, ["kilo"])
        d = _decide(load_policy(ws.root), configured=("default",))
        self.assertFalse(d.hosted_allowed)
        ws.cleanup()

    def test_opt_out_and_disabled(self):
        ws = TempWorkspace(policy='classification = "public"\n')
        p = load_policy(ws.root)
        self.assertFalse(_decide(p, allow=False).hosted_allowed)
        self.assertFalse(_decide(p, hosted_enabled=False).hosted_allowed)
        self.assertFalse(_decide(p, configured=()).hosted_allowed)
        ws.cleanup()

    def test_deny_path_matching(self):
        ws = TempWorkspace(policy='deny_paths = ["private/*"]\n')
        p = load_policy(ws.root)
        for path in (".env", "app/.env.local", "certs/server.pem", "home/.ssh/id_rsa", "id_ed25519.pub", "config/credentials.json",
                     "k8s/db-secret.yaml", ".git/config", "private/notes.md", "private/deep/x.txt", "infra/terraform.tfstate"):
            self.assertTrue(p.is_denied(path), path)
        for path in ("src/app.py", "README.md", "envoy.yaml", "src/environment.py"):
            self.assertFalse(p.is_denied(path), path)
        ws.cleanup()


if __name__ == "__main__":
    unittest.main()
