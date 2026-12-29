import os
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import Mock, patch

from app_config import AppConfig
from application import NoIpApplication
from emailServer.verificationCodeReader import parse_notice
from state_store import StateStore


class FakeScheduler:
    def __init__(self):
        self.jobs = []

    def add_job(self, function, trigger, **kwargs):
        self.jobs.append((function, trigger, kwargs))

    def shutdown(self):
        return None


SUBJECT = "Confirm dwight.servebeer.com by January 4, 2027 to keep it working"
DATE = "Tue, 29 Dec 2026 07:05:11 -0600"


class ParseNoticeTests(unittest.TestCase):
    def test_extracts_host_deadline_and_lead_time(self):
        notice = parse_notice(SUBJECT, DATE, "7")
        self.assertEqual(notice["hostname"], "dwight.servebeer.com")
        self.assertEqual(notice["deadline"], date(2027, 1, 4))
        self.assertEqual(notice["lead_days"], 6)
        self.assertEqual(notice["uid"], "7")

    def test_ignores_other_subjects_and_bad_dates(self):
        self.assertIsNone(parse_notice("Your invoice", DATE))
        self.assertIsNone(parse_notice(SUBJECT, "not a date"))


class NoticeWatchTests(unittest.TestCase):
    def build(self, directory, reader, **overrides):
        scheduler = FakeScheduler()
        config = AppConfig(
            noip_id="user@example.com",
            noip_password="secret",
            bind_address="127.0.0.1",
            port=8080,
            timezone="UTC",
            max_check_interval_days=5,
            scheduler=scheduler,
            code_reader=reader,
            **overrides,
        )
        return NoIpApplication(config, status_server_factory=Mock()), scheduler

    def notice(self, received, uid="7"):
        return {
            "uid": uid,
            "hostname": "dwight.servebeer.com",
            "deadline": date(2027, 1, 4),
            "received": received,
            "lead_days": 6,
        }

    def test_new_notice_triggers_check_and_learns_window(self):
        with tempfile.TemporaryDirectory() as directory:
            reader = Mock(
                fetch_notices=Mock(
                    return_value=[self.notice(datetime.now(timezone.utc))]
                )
            )
            application, scheduler = self.build(directory, reader)
            with patch.dict(
                os.environ, {"STATE_FILE": os.path.join(directory, "state.json")}
            ):
                application.check_notices()
                state = StateStore(os.path.join(directory, "state.json")).state
            self.assertEqual(state["notice_lead_days"], 6)
            self.assertEqual(len(scheduler.jobs), 1)
            self.assertEqual(NoIpApplication._renewal_window(state), 7)

    def test_notice_older_than_last_run_does_not_retrigger(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "state.json")
            with patch.dict(os.environ, {"STATE_FILE": path}):
                StateStore(path).record_run_started()
                old = datetime.now(timezone.utc) - timedelta(days=1)
                reader = Mock(fetch_notices=Mock(return_value=[self.notice(old)]))
                application, scheduler = self.build(directory, reader)
                application.check_notices()
            self.assertEqual(scheduler.jobs, [])

    def test_trashes_only_notices_for_confirmed_hosts(self):
        with tempfile.TemporaryDirectory() as directory:
            other = {
                **self.notice(datetime.now(timezone.utc), "9"),
                "hostname": "x.com",
            }
            reader = Mock(
                fetch_notices=Mock(
                    return_value=[self.notice(datetime.now(timezone.utc)), other]
                ),
                trash_notices=Mock(return_value=1),
            )
            application, _ = self.build(directory, reader)
            application._trash_notices(["Dwight.servebeer.com"])
            reader.trash_notices.assert_called_once_with(["7"])

    def test_keep_notices_disables_deletion(self):
        with tempfile.TemporaryDirectory() as directory:
            reader = Mock()
            application, _ = self.build(directory, reader, delete_notices=False)
            application._trash_notices(["dwight.servebeer.com"])
            reader.trash_notices.assert_not_called()


if __name__ == "__main__":
    unittest.main()
