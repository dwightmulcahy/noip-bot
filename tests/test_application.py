import os
import tempfile
import unittest
from datetime import datetime
from unittest.mock import Mock, patch

from app_config import AppConfig
from application import NoIpApplication, RenewalRunLockedError
from run_lock import WholeRunLock
from state_store import StateStore


class FakeScheduler:
    def __init__(self):
        self.jobs = []

    def add_job(self, function, trigger, **kwargs):
        self.jobs.append((function, trigger, kwargs))

    def shutdown(self):
        return None


class ApplicationTests(unittest.TestCase):
    def test_startup_email_lists_schedule_and_hostnames(self):
        from datetime import timezone

        config = AppConfig(
            noip_id="user@example.com",
            noip_password="secret",
            bind_address="127.0.0.1",
            port=8080,
            timezone="UTC",
            max_check_interval_days=5,
            scheduler=FakeScheduler(),
        )
        application = NoIpApplication(config, settings=Mock(get=lambda k, d: d))
        state = {
            "confirm_window_days": 6,
            "last_success": "2026-12-25T07:31:00+00:00",
            "hosts": {
                "b.example.com": {"expires_in_days": 20, "data_update": "2026-12-10"},
                "a.example.com": {"expires_in_days": 3, "data_update": "2026-12-01"},
                "gone.example.com": {"active": False},
            },
        }
        body = application._startup_body(
            state, datetime(2026, 12, 29, 9, 30, tzinfo=timezone.utc)
        )
        self.assertIn("Dec 29, 2026 at 09:30 UTC", body)
        self.assertIn("6 days before expiry (learned)", body)
        self.assertIn("| a.example.com | 2026-12-01 | 3 |", body)
        self.assertNotIn("gone.example.com", body)
        self.assertLess(body.index("a.example.com"), body.index("b.example.com"))

    def _run_once(self, directory, robot):
        state_path = os.path.join(directory, "state.json")
        scheduler = FakeScheduler()
        config = AppConfig(
            noip_id="user@example.com",
            noip_password="secret",
            bind_address="127.0.0.1",
            port=8080,
            timezone="UTC",
            max_check_interval_days=5,
            scheduler=scheduler,
        )
        application = NoIpApplication(
            config,
            robot_factory=Mock(return_value=robot),
            status_server_factory=Mock(),
        )
        with (
            patch.dict(os.environ, {"STATE_FILE": state_path}),
            patch.object(application, "send_email", return_value=False),
        ):
            application.update_hosts()
        return StateStore(state_path).state, scheduler.jobs[-1][2]["run_date"]

    def test_learned_window_schedules_check_for_the_day_confirm_appears(self):
        from datetime import date, timedelta

        with tempfile.TemporaryDirectory() as directory:
            robot = Mock(
                updatedHosts=["a.example.com"],
                wouldUpdateHosts=[],
                host_expirations={"a.example.com": 30},
                next_renewal=30,
                dry_run=False,
                confirmable_days_observed=6,
            )
            state, run_date = self._run_once(directory, robot)
            self.assertEqual(state["confirm_window_days"], 6)
            self.assertEqual(run_date.date(), date.today() + timedelta(days=24))

    def test_inside_learned_window_without_confirm_retries_daily(self):
        from datetime import date, timedelta

        with tempfile.TemporaryDirectory() as directory:
            StateStore(os.path.join(directory, "state.json")).record_confirm_window(6)
            robot = Mock(
                updatedHosts=[],
                wouldUpdateHosts=[],
                host_expirations={"a.example.com": 6},
                next_renewal=6,
                dry_run=False,
                confirmable_days_observed=None,
            )
            state, run_date = self._run_once(directory, robot)
            self.assertEqual(state["confirm_window_days"], 6)
            self.assertEqual(run_date.date(), date.today() + timedelta(days=1))

    def test_settings_dry_run_resets_after_one_run(self):
        from settings_store import SettingsStore

        with tempfile.TemporaryDirectory() as directory:
            state_path = os.path.join(directory, "state.json")
            settings = SettingsStore(os.path.join(directory, "settings.json"))
            settings.update({"dry_run": True})
            robot = Mock(
                updatedHosts=[],
                wouldUpdateHosts=[],
                host_expirations={},
                next_renewal=20,
                dry_run=True,
            )
            robot_factory = Mock(return_value=robot)
            config = AppConfig(
                noip_id="user@example.com",
                noip_password="secret",
                bind_address="127.0.0.1",
                port=8080,
                timezone="UTC",
                max_check_interval_days=5,
                scheduler=FakeScheduler(),
            )
            application = NoIpApplication(
                config,
                robot_factory=robot_factory,
                status_server_factory=Mock(),
                settings=settings,
            )
            with (
                patch.dict(os.environ, {"STATE_FILE": state_path}),
                patch.object(application, "send_email", return_value=False),
            ):
                application.update_hosts()
                application.update_hosts()

            self.assertTrue(robot_factory.call_args_list[0].kwargs["dry_run"])
            self.assertFalse(robot_factory.call_args_list[1].kwargs["dry_run"])
            self.assertEqual(settings.overrides(), {})

    def test_operational_email_subject_includes_application_version(self):
        with tempfile.TemporaryDirectory() as directory:
            server = Mock()
            server.sendEmail.return_value = True
            config = AppConfig(
                noip_id="user@example.com",
                noip_password="secret",
                bind_address="127.0.0.1",
                port=8080,
                timezone="UTC",
                max_check_interval_days=5,
                scheduler=FakeScheduler(),
                gmail_server=server,
            )
            application = NoIpApplication(config, app_version="0.5.0")

            with patch.dict(
                os.environ,
                {"STATE_FILE": os.path.join(directory, "state.json")},
            ):
                self.assertTrue(
                    application.send_email(
                        "user@example.com", "NOIP-Bot started", "Started"
                    )
                )

            server.sendEmail.assert_called_once_with(
                "user@example.com", "NOIP-Bot started [v0.5.0]", "Started"
            )

    def test_skip_initial_run_starts_server_without_creating_robot(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = os.path.join(directory, "state.json")
            scheduler = FakeScheduler()
            config = AppConfig(
                noip_id="",
                noip_password="",
                bind_address="127.0.0.1",
                port=8080,
                timezone="UTC",
                max_check_interval_days=5,
                scheduler=scheduler,
                skip_initial_run=True,
            )
            robot_factory = Mock(side_effect=AssertionError("robot must not start"))
            status_server = Mock()
            application = NoIpApplication(
                config,
                robot_factory=robot_factory,
                status_server_factory=Mock(return_value=status_server),
            )

            with (
                patch.dict(os.environ, {"STATE_FILE": state_path}),
                patch.object(application, "send_email", return_value=False),
            ):
                application.run()

            robot_factory.assert_not_called()
            self.assertEqual(scheduler.jobs, [])
            status_server.serve.assert_called_once_with(bind="127.0.0.1", port=8080)

    def test_failure_schedules_escalating_retry_and_sends_first_alert(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = os.path.join(directory, "state.json")
            scheduler = FakeScheduler()
            config = AppConfig(
                noip_id="user@example.com",
                noip_password="secret",
                bind_address="127.0.0.1",
                port=8080,
                timezone="UTC",
                max_check_interval_days=5,
                scheduler=scheduler,
            )
            application = NoIpApplication(
                config,
                robot_factory=Mock(side_effect=RuntimeError("navigation failed")),
            )

            with (
                patch.dict(os.environ, {"STATE_FILE": state_path}),
                patch("application.uniform", return_value=0),
                patch.object(
                    application, "send_email", return_value=True
                ) as send_email,
            ):
                before = datetime.now().astimezone()
                with self.assertRaisesRegex(RuntimeError, "navigation failed"):
                    application.update_hosts()
                after = datetime.now().astimezone()

            self.assertEqual(len(scheduler.jobs), 1)
            retry_at = scheduler.jobs[0][2]["run_date"]
            self.assertGreaterEqual((retry_at - before).total_seconds(), 899)
            self.assertLessEqual((retry_at - after).total_seconds(), 901)
            state = StateStore(state_path).state
            self.assertEqual(state["retry"]["consecutive_failures"], 1)
            self.assertEqual(state["retry"]["next_retry"], retry_at.isoformat())
            send_email.assert_called_once()
            self.assertEqual(send_email.call_args.args[1], "NOIP-Bot renewal failure")

    def test_locked_run_does_not_start_robot_or_increment_failures(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = os.path.join(directory, "state.json")
            lock_path = os.path.join(directory, "renewal.run.lock")
            scheduler = FakeScheduler()
            config = AppConfig(
                noip_id="user@example.com",
                noip_password="secret",
                bind_address="127.0.0.1",
                port=8080,
                timezone="UTC",
                max_check_interval_days=5,
                scheduler=scheduler,
            )
            robot_factory = Mock(side_effect=AssertionError("robot must not start"))
            application = NoIpApplication(config, robot_factory=robot_factory)

            owner = WholeRunLock(lock_path)
            self.assertTrue(owner.acquire())
            try:
                with (
                    patch.dict(
                        os.environ,
                        {"STATE_FILE": state_path, "RUN_LOCK_FILE": lock_path},
                    ),
                    self.assertLogs("application", level="WARNING") as captured,
                ):
                    with self.assertRaises(RenewalRunLockedError):
                        application.update_hosts()
            finally:
                owner.release()

            robot_factory.assert_not_called()
            self.assertEqual(scheduler.jobs, [])
            self.assertEqual(
                StateStore(state_path).state["retry"]["consecutive_failures"], 0
            )
            self.assertIn("another process owns the lock", "\n".join(captured.output))


if __name__ == "__main__":
    unittest.main()
