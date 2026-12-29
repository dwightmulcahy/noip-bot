import email
import imaplib
import logging
import re
import time
from datetime import datetime
from email.utils import parsedate_to_datetime
from email.header import decode_header


class VerificationCodeReader:
    """
    Polls a Gmail inbox over IMAP for a verification/2FA code email and
    extracts the code. Reuses the same GMAIL_ID / GMAIL_TOKEN (Gmail app
    password) credentials already used for outbound mail — app passwords
    work for both SMTP and IMAP.
    """

    def __init__(
        self, gmail_id: str, gmail_app_password: str, imap_host: str = "imap.gmail.com"
    ):
        self.gmail_id = gmail_id
        self.gmail_app_password = gmail_app_password
        self.imap_host = imap_host

    def _connect(self) -> imaplib.IMAP4_SSL:
        conn = imaplib.IMAP4_SSL(self.imap_host)
        conn.login(self.gmail_id, self.gmail_app_password)
        return conn

    def wait_for_code(
        self,
        sender: str = "noip.com",
        subject_contains: str = None,
        code_pattern: str = r"\b(\d{4,8})\b",
        timeout: int = 120,
        poll_interval: int = 5,
        mark_seen: bool = True,
    ) -> str:
        """Poll until a matching code email arrives, or `timeout` seconds elapse."""
        deadline = time.time() + timeout
        while True:
            code = self._search_latest(
                sender, subject_contains, code_pattern, mark_seen
            )
            if code:
                logging.info("Verification code found in email.")
                return code
            if time.time() >= deadline:
                logging.error("Timed out waiting for verification code email.")
                return None
            time.sleep(poll_interval)

    def _search_latest(self, sender, subject_contains, code_pattern, mark_seen) -> str:
        conn = self._connect()
        try:
            conn.select("INBOX")
            criteria = ["UNSEEN"]
            if sender:
                criteria += ["FROM", sender]
            status, data = conn.search(None, *criteria)
            if status != "OK" or not data or not data[0]:
                return None

            for msg_id in reversed(data[0].split()):  # newest first
                status, msg_data = conn.fetch(msg_id, "(RFC822)")
                if status != "OK" or not msg_data or not msg_data[0]:
                    continue
                msg = email.message_from_bytes(msg_data[0][1])

                subject = self._decode_header(msg.get("Subject", ""))
                if subject_contains and subject_contains.lower() not in subject.lower():
                    continue

                match = re.search(code_pattern, self._get_body(msg))
                if match:
                    if mark_seen:
                        conn.store(msg_id, "+FLAGS", "\\Seen")
                    return match.group(1)
            return None
        finally:
            conn.logout()

    @staticmethod
    def _decode_header(value: str) -> str:
        parts = decode_header(value)
        return "".join(
            part.decode(enc or "utf-8", errors="ignore")
            if isinstance(part, bytes)
            else part
            for part, enc in parts
        )

    @staticmethod
    def _get_body(msg) -> str:
        if msg.is_multipart():
            for part in msg.walk():
                if part.get_content_type() in ("text/plain", "text/html"):
                    payload = part.get_payload(decode=True)
                    if payload:
                        return payload.decode(
                            part.get_content_charset() or "utf-8", errors="ignore"
                        )
            return ""
        payload = msg.get_payload(decode=True)
        return (
            payload.decode(msg.get_content_charset() or "utf-8", errors="ignore")
            if payload
            else ""
        )


NOTICE_SUBJECT = re.compile(
    r"Confirm\s+(?P<host>[\w.-]+)\s+by\s+(?P<deadline>[A-Z][a-z]+ \d{1,2}, \d{4})"
    r"\s+to keep it working",
    re.IGNORECASE,
)
TRASH_FOLDER = '"[Gmail]/Trash"'


def parse_notice(subject: str, date_header: str, uid: str = ""):
    """Return the notice fields for a No-IP 'Confirm <host> by <date>' email."""
    match = NOTICE_SUBJECT.search(subject or "")
    if not match:
        return None
    try:
        deadline = datetime.strptime(match.group("deadline"), "%B %d, %Y").date()
        received = parsedate_to_datetime(date_header)
    except (TypeError, ValueError):
        return None
    return {
        "uid": uid,
        "hostname": match.group("host").lower(),
        "deadline": deadline,
        "received": received,
        "lead_days": (deadline - received.date()).days,
    }


class NoticeMailbox(VerificationCodeReader):
    """Reads and (optionally) trashes No-IP 'Confirm <host>' notice emails."""

    def fetch_notices(self) -> list[dict]:
        conn = self._connect()
        notices = []
        try:
            conn.select("INBOX", readonly=True)
            status, data = conn.uid(
                "SEARCH", None, '(FROM "noip.com" SUBJECT "to keep it working")'
            )
            if status != "OK" or not data or not data[0]:
                return []
            for uid in data[0].split():
                status, msg_data = conn.uid(
                    "FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (SUBJECT DATE)])"
                )
                if status != "OK" or not msg_data or not msg_data[0]:
                    continue
                msg = email.message_from_bytes(msg_data[0][1])
                notice = parse_notice(
                    self._decode_header(msg.get("Subject", "")).replace("\r\n", " "),
                    msg.get("Date", ""),
                    uid.decode(),
                )
                if notice:
                    notices.append(notice)
        finally:
            conn.logout()
        return notices

    def trash_notices(self, uids: list[str]) -> int:
        """Move the given notices to Gmail's Trash (recoverable for 30 days)."""
        if not uids:
            return 0
        conn = self._connect()
        moved = 0
        try:
            conn.select("INBOX")
            for uid in uids:
                status, _ = conn.uid("COPY", uid, TRASH_FOLDER)
                if status != "OK":
                    continue
                conn.uid("STORE", uid, "+FLAGS", "\\Deleted")
                moved += 1
            conn.expunge()
        finally:
            conn.logout()
        return moved
