import os
import tempfile
import unittest

from settings_store import SettingsStore, validate
from status_server import StatusServer


class FakeState:
    state = {}


class SettingsStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SettingsStore(os.path.join(self.tmp.name, "settings.json"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_defaults_apply_until_overridden(self):
        self.assertEqual(self.store.get("max_check_interval_days", 5), 5)
        self.store.update({"max_check_interval_days": 3})
        self.assertEqual(self.store.get("max_check_interval_days", 5), 3)

    def test_update_merges_and_validates(self):
        self.store.update({"dry_run": True})
        self.store.update({"notifications_enabled": False})
        self.assertEqual(
            self.store.overrides(), {"dry_run": True, "notifications_enabled": False}
        )
        for bad in (
            {"max_check_interval_days": 0},
            {"max_check_interval_days": 31},
            {"max_check_interval_days": True},
            {"dry_run": "yes"},
        ):
            with self.assertRaises(ValueError):
                validate(bad)

    def test_clear_removes_only_that_key(self):
        self.store.update({"dry_run": True, "max_check_interval_days": 4})
        self.store.clear("dry_run")
        self.store.clear("dry_run")
        self.assertEqual(self.store.overrides(), {"max_check_interval_days": 4})

    def test_corrupt_file_falls_back_to_defaults(self):
        with open(self.store.path, "w") as handle:
            handle.write("{not json")
        self.assertEqual(self.store.overrides(), {})


class SettingsPageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SettingsStore(os.path.join(self.tmp.name, "settings.json"))
        server = StatusServer(
            "test-noip-bot",
            FakeState,
            app_version="0.5.1",
            settings_store=self.store,
            settings_defaults={
                "max_check_interval_days": 5,
                "notifications_enabled": True,
                "dry_run": False,
            },
        )
        self.client = server.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def login(self):
        with self.client.session_transaction() as session:
            session["status_authenticated"] = True
            session["csrf_token"] = "tok"

    def test_requires_sign_in(self):
        self.assertEqual(self.client.get("/settings").status_code, 302)
        self.assertEqual(self.client.post("/settings").status_code, 302)

    def test_save_persists_overrides(self):
        self.login()
        page = self.client.get("/settings")
        self.assertIn(b'value="5"', page.data)
        response = self.client.post(
            "/settings",
            data={"csrf_token": "tok", "max_check_interval_days": "3", "dry_run": "on"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            self.store.overrides(),
            {
                "max_check_interval_days": 3,
                "dry_run": True,
                "notifications_enabled": False,
            },
        )

    def test_rejects_bad_csrf_and_bad_values(self):
        self.login()
        self.assertEqual(
            self.client.post("/settings", data={"csrf_token": "x"}).status_code, 403
        )
        bad = self.client.post(
            "/settings", data={"csrf_token": "tok", "max_check_interval_days": "99"}
        )
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.store.overrides(), {})


if __name__ == "__main__":
    unittest.main()
