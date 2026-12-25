import io
import json
import shutil
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import agency  # noqa: E402

REPO = Path(__file__).resolve().parent.parent


def make_root(tmp):
    root = Path(tmp)
    shutil.copy(REPO / "config.json", root / "config.json")
    shutil.copytree(REPO / "packs", root / "packs")
    shutil.copytree(REPO / "templates", root / "templates")
    return root


class FakeResponse:
    def __init__(self, text):
        self._body = json.dumps(
            {"choices": [{"message": {"content": text}}]}).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def http_error(code):
    return urllib.error.HTTPError(
        url="https://example.invalid", code=code, msg="err",
        hdrs=None, fp=io.BytesIO(b"rate limit exceeded"))


class PackTests(unittest.TestCase):
    def test_enable_disable_pack(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            self.assertEqual(agency.load_config(root)["enabled_packs"], [])
            current = agency.set_pack_enabled("job-search", True, root)
            self.assertEqual(current, ["job-search"])
            self.assertEqual(
                agency.load_config(root)["enabled_packs"], ["job-search"])
            current = agency.set_pack_enabled("job-search", False, root)
            self.assertEqual(current, [])
            with self.assertRaises(ValueError):
                agency.set_pack_enabled("nope", True, root)

    def test_disabled_pack_run_errors_with_enable_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            err = io.StringIO()
            with mock.patch("sys.stderr", err):
                code = agency.main(
                    ["run", "--pack", "job-search", "--task", "x"], root=root)
            self.assertEqual(code, 1)
            self.assertIn("setup enable job-search", err.getvalue())


class ProviderSwitchTests(unittest.TestCase):
    def test_switch_on_429_to_next_provider(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            config = agency.load_config(root)
            config["provider_order"] = ["groq", "openrouter"]
            env = {"GROQ_API_KEY": "test-key-1", "OPENROUTER_API_KEY": "test-key-2"}
            calls = []

            def opener(request, timeout=None):
                calls.append(request.full_url)
                if "groq" in request.full_url:
                    raise http_error(429)
                return FakeResponse("hello from fallback")

            name, model, text = agency.run_with_switch(
                "prompt", config, env, root=root, opener=opener, now=1000.0)
            self.assertEqual(name, "openrouter")
            self.assertEqual(text, "hello from fallback")
            self.assertEqual(len(calls), 2)
            state = agency.load_state(root)
            self.assertGreater(state["cooldown_until"]["groq"], 1000.0)

    def test_skip_provider_without_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            config = agency.load_config(root)
            config["provider_order"] = ["groq", "gemini"]
            env = {"GEMINI_API_KEY": "test-key"}  # no Groq key
            calls = []

            def opener(request, timeout=None):
                calls.append(request.full_url)
                return FakeResponse("gemini answer")

            name, model, text = agency.run_with_switch(
                "prompt", config, env, root=root, opener=opener, now=1000.0)
            self.assertEqual(name, "gemini")
            self.assertEqual(len(calls), 1)
            self.assertIn("generativelanguage", calls[0])

    def test_all_fail_lists_failure_types_without_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            config = agency.load_config(root)
            config["provider_order"] = ["groq", "openai"]
            env = {"GROQ_API_KEY": "secret-value-xyz"}
            with self.assertRaises(RuntimeError) as ctx:
                agency.run_with_switch(
                    "prompt", config, env, root=root,
                    opener=lambda req, timeout=None: (_ for _ in ()).throw(http_error(429)),
                    now=1000.0)
            message = str(ctx.exception)
            self.assertIn("groq: rate-limit/quota", message)
            self.assertIn("openai: no API key set", message)
            self.assertNotIn("secret-value-xyz", message)


class DryRunTests(unittest.TestCase):
    def test_dry_run_makes_no_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            out = io.StringIO()
            with mock.patch("urllib.request.urlopen",
                            side_effect=AssertionError("network called")), \
                    mock.patch("sys.stdout", out):
                code = agency.main(
                    ["run", "--agent", "R2", "--input", "role: support",
                     "--dry-run"], root=root)
            self.assertEqual(code, 0)
            text = out.getvalue()
            self.assertIn("DRY RUN", text)
            self.assertIn("Job listing research", text)
            self.assertIn("INJECTION_ATTEMPTS", text)
            self.assertIn("groq", text)

    def test_agent_contract_extraction(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            contract = agency.extract_agent_contract("X1", root)
            self.assertIn("Secrets and dependency audit", contract)
            self.assertNotIn("Injection test", contract)
            agents = agency.load_agents(root)
            self.assertEqual(len(agents), 20)


if __name__ == "__main__":
    unittest.main()
