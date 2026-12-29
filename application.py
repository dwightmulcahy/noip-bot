import calendar
import datetime
import logging
import os
from datetime import date, timedelta
from random import randrange, uniform
from typing import Any, Callable, Protocol
from zoneinfo import ZoneInfo

from dateutil.relativedelta import relativedelta

from app_config import AppConfig
from githubMarkdown import GithubMarkdown
from noip_renew import Robot
from notifications import send_notification
from run_lock import WholeRunLock
from scheduling import (
    RENEWAL_CHECK_MINUTE_CHOICES,
    cap_future_check,
    days_until_check,
    future_check,
    learned_check_delay,
    renewal_check_time,
    retry_delay_seconds,
    should_notify_failure,
)
from settings_store import SettingsStore
from state_store import StateStore
from status_server import StatusServer
from utils import getMyIpAddr
from version import get_version, versioned_subject


log = logging.getLogger(__name__)


NOTICE_POLL_HOURS = 3


class RenewalUpdateError(RuntimeError):
    """A renewal failure already handled by retry and notification logic."""


class RenewalRunLockedError(RenewalUpdateError):
    """Raised when another process already owns the renewal-run lock."""


class RenewalRobot(Protocol):
    updatedHosts: list[str]
    wouldUpdateHosts: list[str]
    host_expirations: dict[str, int]
    next_renewal: int
    dry_run: bool
    confirmable_days_observed: int | None

    def run(self) -> int: ...


class StatusService(Protocol):
    def set_page_message(self, message: str) -> None: ...

    def serve(self, bind: str, port: int, debug: bool = False) -> None: ...


class NoIpApplication:
    def __init__(
        self,
        config: AppConfig,
        app_name: str = "noip_bot",
        app_version: str | None = None,
        robot_factory: Callable[..., RenewalRobot] = Robot,
        status_server_factory: Callable[..., StatusService] = StatusServer,
        settings: SettingsStore | None = None,
    ) -> None:
        self.config = config
        self.settings = settings or SettingsStore()
        self.app_name = app_name
        self.app_version = app_version or get_version()
        self.robot_factory = robot_factory
        self.status_server = status_server_factory(
            app_name,
            otp_sender=self._send_status_login_email,
            otp_recipient=(
                os.environ.get("STATUS_LOGIN_EMAIL", "").strip() or config.noip_id
            ),
            app_version=self.app_version,
            settings_store=self.settings,
            settings_defaults={
                "max_check_interval_days": config.max_check_interval_days,
                "notifications_enabled": True,
                "dry_run": config.dry_run,
            },
        )

    @property
    def max_check_interval_days(self) -> int:
        return self.settings.get(
            "max_check_interval_days", self.config.max_check_interval_days
        )

    @property
    def dry_run(self) -> bool:
        return self.config.test or self.settings.get("dry_run", self.config.dry_run)

    def _send_status_login_email(self, recipient: str, subject: str, body: str) -> bool:
        server = self.config.gmail_server
        if server is None:
            return False
        try:
            return bool(server.sendEmail(recipient, subject, body))
        except Exception:
            log.exception(
                "Status login email delivery failed",
                extra={"event": "status_login_delivery_failed"},
            )
            return False

    def send_email(self, send_to: str, subject: str, body: object) -> bool:
        if not self.settings.get("notifications_enabled", True):
            log.info(
                "Notification suppressed by settings",
                extra={"event": "notification_disabled", "subject": subject},
            )
            return False
        try:
            notification_state = StateStore()
        except Exception:
            notification_state = None
            log.exception(
                "Unable to load notification state; attempting delivery without persistence",
                extra={"event": "notification_state_unavailable"},
            )
        return send_notification(
            server=self.config.gmail_server,
            send_to=send_to,
            subject=versioned_subject(subject, self.app_version),
            body=body,
            state_store=notification_state,
            logger=log,
        )

    def update_hosts(self) -> None:
        state_store = StateStore()
        run_lock = WholeRunLock.for_state_file(state_store.path)
        if not run_lock.acquire():
            log.warning(
                "Renewal run skipped because another process owns the lock",
                extra={
                    "event": "run_skipped_locked",
                    "lock_file": run_lock.path,
                    "lock_owner": run_lock.owner,
                },
            )
            raise RenewalRunLockedError("another renewal run is already in progress")
        try:
            self._update_hosts_locked(state_store)
        finally:
            run_lock.release()

    def _update_hosts_locked(self, state_store: StateStore) -> None:
        log.info(
            "Updating Hosts.",
            extra={"event": "run_lock_acquired"},
        )
        previous_failures = int(
            state_store.state.get("retry", {}).get("consecutive_failures", 0)
        )
        try:
            noip = self.robot_factory(
                self.config.noip_id,
                self.config.noip_password,
                2 if self.config.debug else 0,
                code_reader=self.config.code_reader,
                state_store=state_store,
                dry_run=self.dry_run,
            )
            noip.run()
        except Exception as error:
            failure_count = state_store.record_retry_failure(error)
            retry_delay = retry_delay_seconds(failure_count, uniform(-0.1, 0.1))
            retry_date = datetime.datetime.now(
                ZoneInfo(self.config.timezone)
            ) + timedelta(seconds=retry_delay)
            self.config.scheduler.add_job(
                self.update_hosts,
                "date",
                run_date=retry_date,
                id="Update Hosts",
                replace_existing=True,
            )
            state_store.record_retry_scheduled(retry_date.isoformat())
            log.exception(
                "No-IP update failed; retry %s scheduled for %s",
                failure_count,
                retry_date.isoformat(),
                extra={
                    "event": "retry_scheduled",
                    "consecutive_failures": failure_count,
                    "retry_delay_seconds": retry_delay,
                    "next_retry": retry_date.isoformat(),
                },
            )
            if should_notify_failure(failure_count):
                self.send_email(
                    self.config.noip_id,
                    "NOIP-Bot renewal failure",
                    "\n".join(
                        [
                            f"Renewal check failed ({type(error).__name__}).",
                            f"Consecutive failures: {failure_count}.",
                            f"Next retry: {retry_date.isoformat()}.",
                            f"Error: {error}",
                        ]
                    ),
                )
            raise RenewalUpdateError(str(error)) from error

        if self.settings.overrides().get("dry_run"):
            self.settings.clear("dry_run")
            log.info(
                "One-time dry run completed; dry run setting reset",
                extra={"event": "dry_run_reset"},
            )

        if noip.updatedHosts and not noip.dry_run:
            self._trash_notices(list(noip.updatedHosts))

        for host_name in noip.updatedHosts:
            log.info('Updated host "%s" for 30 more days', host_name)

        observed = getattr(noip, "confirmable_days_observed", None)
        if isinstance(observed, int) and observed > 0:
            state_store.record_confirm_window(observed)
            log.info(
                "Learned renewal window: Confirm is available %s days before expiry",
                observed,
                extra={"event": "confirm_window_learned", "window_days": observed},
            )
        window = self._renewal_window(state_store.state)
        if window and noip.next_renewal:
            check_delay = learned_check_delay(noip.next_renewal, window)
        else:
            check_delay = days_until_check(
                noip.next_renewal,
                1 + randrange(5),
                self.max_check_interval_days,
            )
        next_check_date = date.today() + timedelta(days=check_delay)
        next_check_hour, next_check_minute = renewal_check_time(
            randrange(RENEWAL_CHECK_MINUTE_CHOICES)
        )
        log.info(
            "Next hosts update scheduled on %s %s at %02d:%02d.",
            calendar.month_abbr[next_check_date.month],
            next_check_date.day,
            next_check_hour,
            next_check_minute,
            extra={
                "event": "next_check_scheduled",
                "check_delay_days": check_delay,
                "confirm_window_days": window,
                "max_check_interval_days": self.max_check_interval_days,
            },
        )
        next_check = datetime.datetime(
            year=next_check_date.year,
            month=next_check_date.month,
            day=next_check_date.day,
            hour=next_check_hour,
            minute=next_check_minute,
            second=0,
            tzinfo=ZoneInfo(self.config.timezone),
        )
        self.config.scheduler.add_job(
            self.update_hosts,
            "date",
            run_date=next_check,
            id="Update Hosts",
            replace_existing=True,
        )
        state_store.record_next_check(next_check.isoformat())

        if previous_failures:
            self.send_email(
                self.config.noip_id,
                "NOIP-Bot renewal recovered",
                f"Renewal checks recovered after {previous_failures} consecutive failures.",
            )

        email_body = self._build_update_summary(
            noip, next_check_date, next_check_hour, next_check_minute
        )
        self.status_server.set_page_message(email_body)
        if noip.updatedHosts:
            self.send_email(
                self.config.noip_id,
                "NOIP-Bot updated domains",
                email_body,
            )

    @staticmethod
    def _build_update_summary(
        noip: RenewalRobot,
        next_check_date: date,
        next_check_hour: int,
        next_check_minute: int,
    ) -> str:
        markdown = GithubMarkdown()
        if noip.dry_run and noip.wouldUpdateHosts:
            update_summary = (
                "Dry run: the following hostnames would have been updated: "
                + ", ".join(noip.wouldUpdateHosts)
                + "."
            )
        elif noip.updatedHosts:
            update_summary = (
                "The following hostnames have been updated: "
                + ", ".join(noip.updatedHosts)
                + "."
            )
        else:
            update_summary = markdown.bolditalics(
                "No hostnames were updated during this update."
            )
        updated_hosts = markdown.linebreak(markdown.linebreak(update_summary))
        host_table = "".join(
            [
                "<style> table, th, td { border: 2px solid black; } </style>\n",
                f"| {markdown.bold('Host Name')} | {markdown.bold('Expires')} |\n",
                markdown.linebreak("|:-------|:-----:|"),
            ]
        )
        for host_name, expiration_day in noip.host_expirations.items():
            expiration_date = (
                date.today() + relativedelta(days=+expiration_day)
            ).strftime("%m-%d-%Y")
            host_table += markdown.linebreak(f"| {host_name} | {expiration_date} |")
        return "".join(
            [
                markdown.linebreak(f"{updated_hosts}{host_table}"),
                "Next update scheduled for "
                f"{markdown.bold(next_check_date.strftime('%m/%d/%Y'))} at ",
                markdown.bold(f"{next_check_hour:02d}:{next_check_minute:02d}."),
            ]
        )

    @staticmethod
    def _renewal_window(state: dict[str, Any]) -> int | None:
        # No-IP's notice goes out lead_days before the deadline, which is the
        # day before expiry, so the window opens lead_days + 1 days before expiry.
        lead = state.get("notice_lead_days")
        if isinstance(lead, int) and lead > 0:
            return lead + 1
        return state.get("confirm_window_days")

    def check_notices(self) -> None:
        """Poll the mailbox; run a check at once when a new Confirm notice arrived."""
        reader = self.config.code_reader
        if not hasattr(reader, "fetch_notices") or self.config.test:
            return
        try:
            notices = reader.fetch_notices()
        except Exception:
            log.warning("Could not read No-IP notices", exc_info=True)
            return
        if not notices:
            return
        state_store = StateStore()
        latest = max(notices, key=lambda notice: notice["received"])
        if state_store.state.get("notice_lead_days") != latest["lead_days"]:
            state_store.record_notice_lead(latest["lead_days"])
            log.info(
                "Learned No-IP notice lead time: %s days before the deadline",
                latest["lead_days"],
                extra={"event": "notice_lead_learned"},
            )
        last_run = state_store.state.get("last_run")
        last_run_at = datetime.datetime.fromisoformat(last_run) if last_run else None
        if last_run_at and latest["received"] <= last_run_at:
            return
        log.info(
            "New No-IP confirm notice for %s; checking now",
            latest["hostname"],
            extra={"event": "notice_triggered_check"},
        )
        self.config.scheduler.add_job(
            self.update_hosts,
            "date",
            run_date=datetime.datetime.now(ZoneInfo(self.config.timezone)),
            id="Update Hosts",
            replace_existing=True,
        )

    def _trash_notices(self, hostnames: list[str]) -> None:
        reader = self.config.code_reader
        if not self.config.delete_notices or not hostnames:
            return
        if not hasattr(reader, "trash_notices"):
            return
        try:
            wanted = {name.lower() for name in hostnames}
            uids = [
                notice["uid"]
                for notice in reader.fetch_notices()
                if notice["hostname"] in wanted
            ]
            moved = reader.trash_notices(uids)
            log.info(
                "Moved %s No-IP notice email(s) to Trash",
                moved,
                extra={"event": "notices_trashed", "count": moved},
            )
        except Exception:
            log.warning("Could not delete No-IP notices", exc_info=True)

    def _startup_body(
        self, state: dict[str, Any], restored_check: datetime.datetime | None
    ) -> str:
        markdown = GithubMarkdown()
        tz = ZoneInfo(self.config.timezone)
        if self.config.skip_initial_run:
            next_check = "Initial check skipped by configuration"
        elif restored_check and not self.dry_run:
            next_check = restored_check.astimezone(tz).strftime("%b %d, %Y at %H:%M %Z")
        else:
            next_check = "Running now"
        window = self._renewal_window(state)
        last_success = state.get("last_success")
        facts = [
            ("Next check", next_check),
            ("Last successful run", last_success or "Never"),
            ("Run mode", "Dry run" if self.dry_run else "Live renewal"),
            ("Max days between checks", str(self.max_check_interval_days)),
            (
                "Renewal window",
                f"{window} days before expiry (learned)"
                if window
                else "Not learned yet",
            ),
            (
                "Notifications",
                "On" if self.settings.get("notifications_enabled", True) else "Off",
            ),
        ]
        lines = [markdown.header("NOIP-Bot started", level=3), ""]
        lines += [f"- {markdown.bold(label)}: {value}" for label, value in facts]
        hosts = {
            name: host
            for name, host in state.get("hosts", {}).items()
            if host.get("active", True)
        }
        lines += ["", markdown.header("Hostnames", level=4), ""]
        if not hosts:
            lines.append("No hostnames recorded yet.")
        else:
            lines += [
                f"| {markdown.bold('Host Name')} | {markdown.bold('Last updated')}"
                f" | {markdown.bold('Days left')} |",
                "|:-------|:-----:|:-----:|",
            ]

            def days_left(host: dict[str, Any]) -> int:
                value = host.get("expires_in_days")
                if value is None:
                    value = host.get("estimated_days_until_expiry")
                return 10**6 if value is None else int(value)

            for name, host in sorted(hosts.items(), key=lambda i: days_left(i[1])):
                remaining = days_left(host)
                lines.append(
                    f"| {name} | {str(host.get('data_update') or 'Unknown')[:10]}"
                    f" | {'?' if remaining == 10**6 else remaining} |"
                )
        lines += ["", "Any updates and errors will be sent via email."]
        return "\n".join(lines)

    def run(self) -> None:
        state_store = StateStore()
        now = datetime.datetime.now(ZoneInfo(self.config.timezone))
        restored_check = future_check(state_store.state.get("next_check"), now)
        capped_check = cap_future_check(
            restored_check, now, self.max_check_interval_days
        )
        if capped_check and capped_check != restored_check:
            restored_check = capped_check
            state_store.record_next_check(restored_check.isoformat())
            log.warning(
                "Persisted schedule exceeded safety cap and was shortened",
                extra={
                    "event": "restored_schedule_capped",
                    "next_check": restored_check.isoformat(),
                    "max_check_interval_days": self.max_check_interval_days,
                },
            )
        self.send_email(
            self.config.noip_id,
            "NOIP-Bot started",
            self._startup_body(state_store.state, restored_check),
        )
        if self.config.skip_initial_run:
            log.info(
                "Initial renewal skipped by configuration",
                extra={"event": "initial_renewal_skipped"},
            )
        elif restored_check and not self.dry_run:
            self.config.scheduler.add_job(
                self.update_hosts,
                "date",
                run_date=restored_check,
                id="Update Hosts",
                replace_existing=True,
            )
            log.info(
                "Restored next hosts update from persistent state",
                extra={
                    "event": "schedule_restored",
                    "next_check": restored_check.isoformat(),
                },
            )
        else:
            if self.dry_run:
                log.info(
                    "Dry run bypassing restored schedule",
                    extra={"event": "dry_run_schedule_bypass", "dry_run": True},
                )
            self.update_hosts()

        if hasattr(self.config.code_reader, "fetch_notices"):
            self.config.scheduler.add_job(
                self.check_notices,
                "interval",
                hours=NOTICE_POLL_HOURS,
                id="Check Notices",
                replace_existing=True,
            )

        log.info(
            "Bind Address: %s acceptable %s:%s",
            self.config.bind_address,
            getMyIpAddr(),
            self.config.port,
        )
        self.status_server.serve(
            bind=self.config.bind_address,
            port=self.config.port,
        )
