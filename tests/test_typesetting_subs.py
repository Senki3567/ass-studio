import http.client
import os
import sys
from pathlib import Path
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
from typesetting_subs import TypesettingSubsClient, DEFAULT_PASSWORD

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
    def test_client_init_and_default_password(self):
        client = TypesettingSubsClient(auto_login=False)
        self.assertEqual(client.base_url, "https://subs.typesetting.cc")
        self.assertEqual(client.password, DEFAULT_PASSWORD)
        self.assertIsNotNone(client.cj)

    def test_api_get_retries_transient_incomplete_read(self):
        client = TypesettingSubsClient(auto_login=False)
        calls = {"n": 0}

        def _flaky_open(req, timeout=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise http.client.IncompleteRead(b'{"partial":')
            return _FakeResp(b'{"anime":[{"aid":19701,"title":"Chou Kaguya-hime"}]}')

        with mock.patch.object(client.opener, "open", side_effect=_flaky_open), mock.patch("typesetting_subs.time.sleep"):
            results = client.search("Kaguya")

        self.assertEqual(calls["n"], 2)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["aid"], 19701)

    @unittest.skipUnless(LIVE_TESTS_ENABLED, "Live network test disabled by default; set ASS_STUDIO_LIVE_TESTS=1 to run")
    def test_live_search_and_auth(self):
        client = TypesettingSubsClient()
        results = client.search("Kaguya")
        self.assertIsInstance(results, list)
        self.assertGreater(len(results), 0)
        found_titles = [r.get("title") for r in results]
        self.assertTrue(any("Kaguya" in t for t in found_titles))

    @unittest.skipUnless(LIVE_TESTS_ENABLED, "Live network test disabled by default; set ASS_STUDIO_LIVE_TESTS=1 to run")
    def test_live_anime_and_episode_lookup(self):
        client = TypesettingSubsClient()
        # aid: 19701 is Chou Kaguya-hime
        data = client.get_anime_details(19701)
        self.assertEqual(data.get("aid"), 19701)
        eps = data.get("episodes", [])
        self.assertGreater(len(eps), 0)
        eid = eps[0]["eid"]
        
        # Test scripts listing
        scripts = client.get_episode_scripts(eid)
        self.assertIsInstance(scripts, list)
        self.assertGreater(len(scripts), 0)
        # Check script fields
        s0 = scripts[0]
        self.assertIn("fid", s0)
        self.assertIn("filename", s0)


if __name__ == '__main__':
    unittest.main()
