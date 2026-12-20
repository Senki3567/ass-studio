import http.client
import json
import os
import sys
import tempfile
from pathlib import Path
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from typesetting_subs import TypesettingSubsClient

LIVE_TESTS_ENABLED = os.environ.get("ASS_STUDIO_LIVE_TESTS") == "1"


class _FakeResp:
    def __init__(self, payload: bytes, headers: dict | None = None):
        self._payload = payload
        self.headers = headers or {}

    def read(self) -> bytes:
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestTypesettingSubs(unittest.TestCase):
    def test_client_reads_password_from_env_and_has_no_hardcoded_secret(self):
        with mock.patch.dict(os.environ, {"ASS_STUDIO_SUBS_PASSWORD": "env-test-secret"}, clear=False):
            client = TypesettingSubsClient(auto_login=False)
            self.assertEqual(client.base_url, "https://subs.typesetting.cc")
            self.assertEqual(client.password, "env-test-secret")
            self.assertIsNotNone(client.cj)

    def test_client_login_fails_cleanly_without_password(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "subs_config.json"
            with mock.patch("typesetting_subs.CONFIG_FILE", cfg_path), \
                 mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("ASS_STUDIO_SUBS_PASSWORD", None)
                client = TypesettingSubsClient(password="", auto_login=False)
                ok, msg = client.login()
                self.assertFalse(ok)
                self.assertIn("ASS_STUDIO_SUBS_PASSWORD", msg)

    def test_save_and_load_config_enforces_0600_permissions(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "nested" / "subs_config.json"
            with mock.patch("typesetting_subs.CONFIG_FILE", cfg_path):
                client = TypesettingSubsClient(password="local-config-secret", auto_login=False)
                client.save_config(password="local-config-secret")
                loaded = client._load_saved_config()
                self.assertEqual(loaded.get("password"), "local-config-secret")
                mode = cfg_path.stat().st_mode & 0o777
                self.assertEqual(mode, 0o600)

    def test_api_get_retries_transient_incomplete_read(self):
        client = TypesettingSubsClient(password="test-pw", auto_login=False)
        calls = {"n": 0}

        def _flaky_open(req, timeout=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise http.client.IncompleteRead(b'{"partial":')
            return _FakeResp(b'{"anime":[{"aid":12345,"title":"Sample Anime"}]}')

        with mock.patch.object(client.opener, "open", side_effect=_flaky_open), mock.patch("typesetting_subs.time.sleep"):
            results = client.search("Sample")

        self.assertEqual(calls["n"], 2)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["aid"], 12345)

    @unittest.skipUnless(LIVE_TESTS_ENABLED, "Live network test disabled by default; set ASS_STUDIO_LIVE_TESTS=1 to run")
    def test_live_search_and_auth(self):
        client = TypesettingSubsClient()
        query = os.environ.get("ASS_STUDIO_SUBS_LIVE_QUERY", "Frieren")
        results = client.search(query)
        self.assertIsInstance(results, list)
        self.assertGreater(len(results), 0)

    @unittest.skipUnless(LIVE_TESTS_ENABLED, "Live network test disabled by default; set ASS_STUDIO_LIVE_TESTS=1 to run")
    def test_live_anime_and_episode_lookup(self):
        client = TypesettingSubsClient()
        results = client.search(os.environ.get("ASS_STUDIO_SUBS_LIVE_QUERY", "Frieren"))
        self.assertGreater(len(results), 0)
        aid = results[0]["aid"]
        data = client.get_anime_details(aid)
        self.assertEqual(data.get("aid"), aid)
        eps = data.get("episodes", [])
        self.assertGreater(len(eps), 0)
        eid = eps[0]["eid"]

        scripts = client.get_episode_scripts(eid)
        self.assertIsInstance(scripts, list)
        self.assertGreater(len(scripts), 0)
        s0 = scripts[0]
        self.assertIn("fid", s0)
        self.assertIn("filename", s0)


if __name__ == "__main__":
    unittest.main()
