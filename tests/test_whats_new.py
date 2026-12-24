import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import whats_new
from status_server import StatusServer
from tests.test_status_server import STATUS_TOKEN, FakeStateStore

NOTES = {
    "current": "1.3.0",
    "releases": [
        {
            "version": "1.3.0",
            "date": "2026-11-24",
            "internal": 2,
            "sections": [
                {
                    "type": "breaking",
                    "title": "Breaking changes",
                    "items": [{"text": "STATUS_TOKEN is required"}],
                },
                {
                    "type": "feat",
                    "title": "Features",
                    "items": [{"text": "<b>renew</b> earlier"}],
                },
            ],
        },
        {"version": "1.2.1", "date": "2026-11-20", "internal": 1, "sections": []},
        {
            "version": "1.2.0",
            "date": "2026-11-01",
            "internal": 0,
            "sections": [
                {"type": "fix", "title": "Bug fixes", "items": [{"text": "old fix"}]}
            ],
        },
    ],
}
AUTH = {"Authorization": f"Bearer {STATUS_TOKEN}"}


class LoadTests(unittest.TestCase):
    def test_load_missing_or_bad_file_is_empty(self):
        with tempfile.TemporaryDirectory() as d:
            bad = Path(d) / "c.json"
            self.assertEqual(whats_new.load(bad), {"releases": []})
            bad.write_text("[1]")
            self.assertEqual(whats_new.load(bad), {"releases": []})
            bad.write_text("{nope")
            self.assertEqual(whats_new.load(bad), {"releases": []})


class DashboardDialogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        path = Path(self.tmp.name) / "changelog.json"
        path.write_text(json.dumps(NOTES))
        server = StatusServer(
            "test-noip-bot", FakeStateStore, app_version="1.3.0", changelog_path=path
        )
        self.client = server.app.test_client()
        patcher = patch.dict(os.environ, {"STATUS_TOKEN": STATUS_TOKEN})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_version_badge_opens_the_dialog(self):
        response = self.client.get("/", headers=AUTH)
        page = response.data.decode()
        self.assertIn(
            '<button type="button" class="version-badge" data-whats-new title="What\'s new">v1.3.0</button>',
            page,
        )
        self.assertIn('src="/static/whats-new.js" data-src="/changelog.json"', page)
        self.assertIn('data-css="/static/whats-new.css"', page)
        self.assertIn(
            '<noscript><meta http-equiv="refresh" content="60"></noscript>', page
        )
        self.assertNotIn("<script>", page)  # no inline scripts: CSP stays 'self'
        self.assertNotIn("noip_seen_version", response.headers.get("Set-Cookie", ""))
        csp = response.headers["Content-Security-Policy"]
        self.assertIn("script-src 'self';", csp)
        self.assertIn("connect-src 'self';", csp)
        self.assertNotIn("unsafe-inline", csp)

    def test_changelog_requires_auth_and_serves_notes(self):
        self.assertEqual(self.client.get("/changelog.json").status_code, 401)
        response = self.client.get("/changelog.json", headers=AUTH)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), NOTES)
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_build_without_notes_serves_an_empty_set(self):
        server = StatusServer(
            "x",
            FakeStateStore,
            app_version="1.3.0",
            changelog_path=Path(self.tmp.name) / "missing.json",
        )
        response = server.app.test_client().get("/changelog.json", headers=AUTH)
        self.assertEqual(response.get_json(), {"releases": []})

    def test_static_assets_are_shipped(self):
        for name in ("whats-new.js", "whats-new.css", "status.js", "logo.svg"):
            response = self.client.get(f"/static/{name}")
            self.assertEqual(response.status_code, 200, name)
            response.close()
        js = self.client.get("/static/whats-new.js")
        self.assertNotIn(b".style.", js.data)  # style-src 'self': no inline styles
        js.close()


if __name__ == "__main__":
    unittest.main()
