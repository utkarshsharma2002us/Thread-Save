"""Automated daily Claude.ai data export and email downloader."""

import argparse
import email
import imaplib
import logging
import os
import re
import shutil
import smtplib
import sys
import time
import json
import zipfile
from datetime import datetime, timedelta, timezone
from email.header import decode_header
from email.message import EmailMessage
from pathlib import Path

import requests
from dotenv import load_dotenv
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

BASE_DIR = Path(__file__).parent
PROFILE_DIR = BASE_DIR / "browser_profile"
LOG_FILE = BASE_DIR / "export.log"
SESSION_STATE_FILE = BASE_DIR / "session_state.json"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)


def load_config() -> dict:
    load_dotenv(BASE_DIR / ".env")
    required = ["IMAP_SERVER", "EMAIL_ADDRESS", "EMAIL_APP_PASSWORD"]
    missing = [k for k in required if not os.getenv(k)]
    if missing:
        raise RuntimeError(
            f"Missing required .env variables: {', '.join(missing)}. "
            "Copy .env.example to .env and fill in your credentials."
        )
    return {
        "imap_server": os.environ["IMAP_SERVER"],
        "imap_port": int(os.getenv("IMAP_PORT", "993")),
        "email_address": os.environ["EMAIL_ADDRESS"],
        "email_password": os.environ["EMAIL_APP_PASSWORD"],
        "timeout_minutes": int(os.getenv("EMAIL_TIMEOUT_MINUTES", "60")),
        "poll_interval": int(os.getenv("EMAIL_POLL_INTERVAL_SECONDS", "30")),
        "export_dir": Path(os.getenv("EXPORT_DIR", str(BASE_DIR / "exports"))),
        "google_drive_folder_id": os.getenv("GOOGLE_DRIVE_FOLDER_ID", "").strip(),
        "service_account_file": os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "").strip(),
        "smtp_server": os.getenv("SMTP_SERVER", "smtp.gmail.com").strip(),
        "smtp_port": int(os.getenv("SMTP_PORT", "465")),
        "notify_from_email": os.getenv("NOTIFY_FROM_EMAIL", "").strip() or os.environ["EMAIL_ADDRESS"],
        "notify_to_email": os.getenv("NOTIFY_TO_EMAIL", "utkarsh@askcruz.com").strip(),
    }


def send_notification_email(cfg: dict, subject: str, body: str) -> None:
    """Send an email notification via SMTP."""
    to_email = cfg.get("notify_to_email")
    from_email = cfg.get("notify_from_email")
    if not to_email or not from_email:
        log.warning("Notification email skipped: NOTIFY_TO_EMAIL or NOTIFY_FROM_EMAIL not configured.")
        return

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = from_email
    msg["To"] = to_email
    msg.set_content(body)

    smtp_server = cfg["smtp_server"]
    smtp_port = cfg["smtp_port"]
    password = cfg["email_password"]

    try:
        if smtp_port == 465:
            with smtplib.SMTP_SSL(smtp_server, smtp_port, timeout=30) as server:
                server.login(from_email, password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(smtp_server, smtp_port, timeout=30) as server:
                server.starttls()
                server.login(from_email, password)
                server.send_message(msg)
        log.info(f"Notification email sent to {to_email}: {subject}")
    except Exception as exc:
        log.warning(f"Failed to send notification email '{subject}': {exc}")


def load_session_state() -> dict:
    if SESSION_STATE_FILE.exists():
        try:
            return json.loads(SESSION_STATE_FILE.read_text(encoding="utf-8"))
        except Exception as exc:
            log.warning(f"Could not read {SESSION_STATE_FILE.name}: {exc}")
    return {}


def save_session_state(state: dict) -> None:
    SESSION_STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def mark_session_logged_out() -> None:
    state = load_session_state()
    if state.get("logged_in", False):
        state["logged_in"] = False
        save_session_state(state)
        log.info("Marked Claude.ai session as logged out.")


def handle_session_notifications(cfg: dict) -> None:
    """Track login session age and send new-login or expiry reminder emails."""
    now = datetime.now(timezone.utc)
    state = load_session_state()

    if not state or not state.get("logged_in", False):
        state = {
            "logged_in": True,
            "session_started_at": now.isoformat(),
            "reminders_sent": [],
        }
        save_session_state(state)
        send_notification_email(
            cfg,
            subject="Claude Thread Saver: New Login Session Created",
            body="New login session is created for Thread saving automation",
        )
        return

    started_raw = state.get("session_started_at")
    if not started_raw:
        state["session_started_at"] = now.isoformat()
        state.setdefault("reminders_sent", [])
        save_session_state(state)
        return

    started_at = datetime.fromisoformat(started_raw)
    days_elapsed = (now - started_at).days
    reminders_sent = set(state.get("reminders_sent", []))

    reminders = [
        (25, "Claude Thread Saver: Session Expiring in 3 to 5 Days", "Session for claude thread saving automation will expire in 3 to 5 days"),
        (27, "Claude Thread Saver: Session Expiring Soon (Day 27)", "The session for Claude thread automation will expire soon"),
        (28, "Claude Thread Saver: Session Expiring Soon (Day 28)", "The session for Claude thread automation will expire soon"),
    ]

    for day_threshold, subject, body in reminders:
        if days_elapsed >= day_threshold and day_threshold not in reminders_sent:
            # Avoid sending an older milestone if we already jumped past it on a missed day
            if day_threshold == 25 and days_elapsed >= 27:
                reminders_sent.add(25)
                continue
            if day_threshold == 27 and days_elapsed >= 28:
                reminders_sent.add(27)
                continue
            send_notification_email(cfg, subject=subject, body=body)
            reminders_sent.add(day_threshold)

    state["reminders_sent"] = sorted(reminders_sent)
    save_session_state(state)


class NotLoggedInError(RuntimeError):
    """Raised when Claude.ai has no active login session in Chrome."""


class ChromeConnectionError(RuntimeError):
    """Raised when connecting to Chrome over CDP fails."""


def trigger_claude_export(
    cfg: dict,
    cdp_url: str = "http://127.0.0.1:9222",
    target_date: datetime | None = None,
) -> None:
    log.info(f"Connecting to your running Chrome at {cdp_url}...")
    with sync_playwright() as p:
        try:
            browser = p.chromium.connect_over_cdp(cdp_url)
        except Exception as exc:
            raise ChromeConnectionError(
                f"Could not connect to Chrome at {cdp_url}. "
                "Close all Chrome windows and run '.\\launch_chrome.ps1' first."
            ) from exc

        context = browser.contexts[0] if browser.contexts else browser.new_context()
        page = context.new_page()
        try:
            page.goto(
                "https://claude.ai/new#settings/data-privacy-controls/export-data",
                wait_until="domcontentloaded",
                timeout=60000,
            )
            page.wait_for_timeout(3000)

            if "login" in page.url.lower():
                mark_session_logged_out()
                raise NotLoggedInError(
                    "Please login to Claude.ai as no active session is available."
                )

            handle_session_notifications(cfg)

            # Wait for the Custom button on the export-data view; fall back to Export Data button if needed
            custom_btn = (
                page.get_by_role("button", name=re.compile(r"^custom$", re.I))
                .or_(page.get_by_role("radio", name=re.compile(r"^custom$", re.I)))
                .first
            )
            try:
                custom_btn.wait_for(state="visible", timeout=20000)
            except PlaywrightTimeoutError:
                export_btn = page.get_by_role("button", name=re.compile(r"export data", re.I))
                export_btn.wait_for(state="visible", timeout=15000)
                export_btn.click()
                log.info("Clicked 'Export Data' button.")
                custom_btn.wait_for(state="visible", timeout=15000)

            # In "Conversations from", select the Custom button
            custom_btn.click()
            log.info("Clicked 'Custom' button.")
            page.wait_for_timeout(1000)

            # Select date range: From -> target date (defaults to yesterday), To -> next day (today)
            from_day = target_date if target_date is not None else (datetime.now() - timedelta(days=1))
            to_day = from_day + timedelta(days=1)
            parts = [
                from_day.strftime("%d"),
                from_day.strftime("%m"),
                from_day.strftime("%Y"),
                to_day.strftime("%d"),
                to_day.strftime("%m"),
                to_day.strftime("%Y"),
            ]
            spinbuttons = page.locator("[role='spinbutton']:visible")
            if spinbuttons.count() == 6:
                for idx, val in enumerate(parts):
                    sb = spinbuttons.nth(idx)
                    sb.click()
                    page.keyboard.type(val)
                log.info(f"Selected date range (spinbuttons): {from_day.strftime('%Y-%m-%d')} to {to_day.strftime('%Y-%m-%d')}.")
            else:
                date_inputs = page.locator(
                    "input:not([type='search']):not([type='file']):not([type='hidden']):not([hidden])"
                    ":not([type='radio']):not([type='checkbox']):not([type='button']):not([type='submit']):not([type='reset'])"
                    ":not([aria-hidden='true']):not([placeholder*='Search' i]):visible"
                )
                date_inputs.first.wait_for(state="visible", timeout=10000)
                input_count = date_inputs.count()
                if input_count == 6:
                    for idx, val in enumerate(parts):
                        date_inputs.nth(idx).fill(val)
                    log.info(f"Selected date range: {from_day.strftime('%Y-%m-%d')} to {to_day.strftime('%Y-%m-%d')}.")
                elif input_count >= 2:
                    for idx, day in ((0, from_day), (1, to_day)):
                        inp = date_inputs.nth(idx)
                        inp_type = (inp.get_attribute("type") or "").lower()
                        val = (
                            day.strftime("%Y-%m-%d")
                            if inp_type == "date"
                            else day.strftime("%d/%m/%Y")
                        )
                        inp.fill(val)
                    log.info(f"Selected date range: {from_day.strftime('%Y-%m-%d')} to {to_day.strftime('%Y-%m-%d')}.")
                else:
                    raise RuntimeError(
                        f"Expected 2 or 6 date inputs (from, to), found {input_count}."
                    )

            # Click Export
            confirm_export_btn = page.get_by_role("button", name=re.compile(r"^export$", re.I)).last
            confirm_export_btn.wait_for(state="visible", timeout=10000)
            confirm_export_btn.click()
            log.info("Clicked 'Export' button.")
            page.wait_for_timeout(1500)

            # Click Send Code
            otp_since_utc = datetime.now(timezone.utc)
            send_code_btn = page.get_by_role("button", name=re.compile(r"send\s*code", re.I))
            send_code_btn.wait_for(state="visible", timeout=15000)
            send_code_btn.click()
            log.info("Clicked 'Send code' button.")

            # Automatically fetch OTP from email
            otp = poll_for_otp(cfg, since_utc=otp_since_utc)
            otp_input = page.locator("input[type='text'], input[inputmode='numeric'], input[name*='code' i], input[name*='otp' i]").first
            otp_input.wait_for(state="visible", timeout=10000)
            otp_input.fill(otp)
            log.info("Entered OTP code.")

            # Click Continue
            continue_btn = page.get_by_role("button", name=re.compile(r"continue", re.I))
            continue_btn.wait_for(state="visible", timeout=10000)
            continue_btn.click()
            log.info("Clicked 'Continue' button.")
            page.wait_for_timeout(2000)

            # Click Close
            close_btn = page.get_by_role("button", name=re.compile(r"close", re.I)).last
            close_btn.wait_for(state="visible", timeout=15000)
            close_btn.click()
            log.info("Clicked 'Close' button. Export process completed!")

            page.wait_for_timeout(2000)
        finally:
            page.close()


def _extract_body(msg: email.message.Message) -> str:
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            if ctype in ("text/plain", "text/html"):
                payload = part.get_payload(decode=True)
                if payload:
                    return payload.decode(errors="replace")
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            return payload.decode(errors="replace")
    return ""


def _decode_subject(raw_subject: str | None) -> str:
    if not raw_subject:
        return ""
    parts = decode_header(raw_subject)
    decoded = []
    for text, enc in parts:
        if isinstance(text, bytes):
            decoded.append(text.decode(enc or "utf-8", errors="replace"))
        else:
            decoded.append(text)
    return "".join(decoded)


def poll_for_otp(cfg: dict, since_utc: datetime) -> str:
    deadline = time.time() + 5 * 60  # 5 minute timeout for OTP
    log.info(f"Polling {cfg['email_address']} for Claude OTP email...")

    while time.time() < deadline:
        try:
            with imaplib.IMAP4_SSL(cfg["imap_server"], cfg["imap_port"]) as mail:
                mail.login(cfg["email_address"], cfg["email_password"])
                mail.select("INBOX")

                status, data = mail.search(None, '(OR FROM "anthropic" SUBJECT "Claude")')
                if status == "OK" and data[0]:
                    msg_ids = data[0].split()[-10:]
                    for msg_id in reversed(msg_ids):
                        _, msg_data = mail.fetch(msg_id, "(RFC822)")
                        raw = msg_data[0][1]
                        msg = email.message_from_bytes(raw)

                        date_tuple = email.utils.parsedate_tz(msg.get("Date"))
                        if date_tuple:
                            msg_ts = email.utils.mktime_tz(date_tuple)
                            msg_dt = datetime.fromtimestamp(msg_ts, tz=timezone.utc)
                            # Allow 2-minute buffer for clock skew or Date headers without seconds
                            if msg_dt < (since_utc - timedelta(minutes=2)):
                                continue

                        subject = _decode_subject(msg.get("Subject"))
                        body = _extract_body(msg)
                        # Strip HTML tags before searching for 6-8 digit OTP
                        clean_text = re.sub(r"<[^>]+>", " ", body)
                        match = re.search(r"\b(\d{6,8})\b", clean_text)
                        if match:
                            otp = match.group(1)
                            log.info(f"Extracted OTP from email (subject: {subject!r}).")
                            return otp
                        else:
                            log.info(f"Checked email {subject!r}, but no 6-8 digit OTP found.")
        except Exception as exc:
            log.warning(f"IMAP OTP check error (retrying): {exc}")

        time.sleep(10)

    raise TimeoutError("Timed out waiting for Claude OTP email.")


def poll_for_export_link(cfg: dict, since_utc: datetime) -> str:
    deadline = time.time() + cfg["timeout_minutes"] * 60
    log.info(
        f"Polling {cfg['email_address']} for Claude export email "
        f"(timeout: {cfg['timeout_minutes']}m)..."
    )

    while time.time() < deadline:
        try:
            with imaplib.IMAP4_SSL(cfg["imap_server"], cfg["imap_port"]) as mail:
                mail.login(cfg["email_address"], cfg["email_password"])
                mail.select("INBOX")

                status, data = mail.search(None, "ALL")
                if status == "OK" and data[0]:
                    msg_ids = data[0].split()[-20:]  # Check latest 20 emails
                    in_progress_dts: list[datetime] = []
                    ready_candidates: list[tuple[datetime, str, email.message.Message]] = []

                    for msg_id in msg_ids:
                        _, msg_data = mail.fetch(msg_id, "(RFC822)")
                        raw = msg_data[0][1]
                        msg = email.message_from_bytes(raw)

                        date_tuple = email.utils.parsedate_tz(msg.get("Date"))
                        if not date_tuple:
                            continue
                        msg_ts = email.utils.mktime_tz(date_tuple)
                        msg_dt = datetime.fromtimestamp(msg_ts, tz=timezone.utc)
                        if msg_dt < since_utc:
                            continue

                        subject = _decode_subject(msg.get("Subject"))
                        subj_lower = subject.lower()

                        if "your data export is in progress" in subj_lower:
                            in_progress_dts.append(msg_dt)
                        elif "your data is ready for download" in subj_lower:
                            ready_candidates.append((msg_dt, subject, msg))

                    if in_progress_dts and ready_candidates:
                        latest_in_progress_dt = max(in_progress_dts)
                        valid_ready = [
                            (dt, subj, m)
                            for dt, subj, m in ready_candidates
                            if dt >= latest_in_progress_dt
                        ]
                        # Check newest matching "ready for download" email first
                        valid_ready.sort(key=lambda item: item[0], reverse=True)

                        for _, subject, msg in valid_ready:
                            body = _extract_body(msg)
                            urls = re.findall(r"https://[^\s\"'<>]+", body)
                            static_exts = (".otf", ".woff", ".woff2", ".ttf", ".css", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico")
                            urls = [
                                u.rstrip(".,;)")
                                for u in urls
                                if not u.rstrip(".,;)").lower().split("?")[0].endswith(static_exts)
                            ]
                            if not urls:
                                continue
                            for url in urls:
                                if any(k in url.lower() for k in ("export", "download")):
                                    log.info(f"Found export email: '{subject}'")
                                    return url
                            for url in urls:
                                if any(k in url.lower() for k in ("claude.ai", "anthropic")):
                                    log.info(f"Found export email: '{subject}'")
                                    return url
                            log.info(f"Found export email: '{subject}' (using first link)")
                            return urls[0]
        except Exception as exc:
            log.warning(f"IMAP check error (retrying): {exc}")

        time.sleep(cfg["poll_interval"])

    raise TimeoutError("Timed out waiting for Claude export email.")


def _download_via_page(page, url: str, dest_path: Path) -> None:
    with page.expect_download(timeout=120000) as download_info:
        try:
            page.goto(url, wait_until="commit", timeout=60000)
        except Exception:
            pass  # Browser may abort navigation when download starts
    download = download_info.value
    download.save_as(str(dest_path))


def download_and_extract(
    url: str,
    export_dir: Path,
    cdp_url: str = "http://127.0.0.1:9222",
    date_str: str | None = None,
) -> Path:
    today_str = date_str or datetime.now().strftime("%Y-%m-%d")
    archives_dir = export_dir / "archives"
    extract_dir = export_dir / today_str
    archives_dir.mkdir(parents=True, exist_ok=True)
    extract_dir.mkdir(parents=True, exist_ok=True)

    zip_path = archives_dir / f"claude_export_{today_str}.zip"
    log.info(f"Downloading export via Chrome to {zip_path}...")

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(cdp_url)
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        page = context.new_page()
        try:
            _download_via_page(page, url, zip_path)

            if zipfile.is_zipfile(zip_path):
                log.info(f"Extracting archive to {extract_dir}...")
                with zipfile.ZipFile(zip_path, "r") as zf:
                    zf.extractall(extract_dir)
            else:
                try:
                    manifest = json.loads(zip_path.read_text(encoding="utf-8"))
                except Exception as exc:
                    raise zipfile.BadZipFile(
                        f"Downloaded file is neither a zip archive nor a JSON manifest: {exc}"
                    ) from exc

                data_files = manifest.get("data_files")
                if not isinstance(data_files, list) or not data_files:
                    raise ValueError("Export JSON manifest contains no 'data_files'.")

                manifest_path = archives_dir / f"claude_export_{today_str}_manifest.json"
                zip_path.replace(manifest_path)
                log.info(
                    f"Received export manifest ({len(data_files)} file(s)); downloading each..."
                )

                for entry in data_files:
                    file_url = entry["export_url"]
                    filename = entry.get("filename") or f"{entry.get('category', 'part')}.zip"
                    part_path = archives_dir / f"{today_str}_{filename}"
                    log.info(f"Downloading {filename} to {part_path}...")
                    _download_via_page(page, file_url, part_path)
                    log.info(f"Extracting {filename} to {extract_dir}...")
                    with zipfile.ZipFile(part_path, "r") as zf:
                        zf.extractall(extract_dir)
        finally:
            page.close()

    log.info("Export completed successfully!")
    return extract_dir


def _resolve_service_account_path(cfg: dict) -> Path | None:
    if cfg.get("service_account_file"):
        p = Path(cfg["service_account_file"])
        return p if p.is_absolute() else BASE_DIR / p
    for candidate in ("service_account.json", "service_account.json.json"):
        p = BASE_DIR / candidate
        if p.exists():
            return p
    return None


def _extract_drive_folder_id(folder_ref: str) -> str:
    match = re.search(r"/folders/([a-zA-Z0-9_-]+)", folder_ref)
    if match:
        return match.group(1)
    return folder_ref.strip()


def _get_or_create_drive_folder(service, name: str, parent_id: str) -> str:
    escaped_name = name.replace("'", "\\'")
    query = (
        f"name = '{escaped_name}' and '{parent_id}' in parents "
        "and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
    )
    resp = (
        service.files()
        .list(
            q=query,
            spaces="drive",
            fields="files(id, name)",
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
        )
        .execute()
    )
    files = resp.get("files", [])
    if files:
        return files[0]["id"]

    metadata = {
        "name": name,
        "mimeType": "application/vnd.google-apps.folder",
        "parents": [parent_id],
    }
    created = (
        service.files()
        .create(body=metadata, fields="id", supportsAllDrives=True)
        .execute()
    )
    return created["id"]


def _upload_or_update_drive_file(service, local_path: Path, parent_id: str) -> str:
    from googleapiclient.http import MediaFileUpload

    escaped_name = local_path.name.replace("'", "\\'")
    query = (
        f"name = '{escaped_name}' and '{parent_id}' in parents "
        "and mimeType != 'application/vnd.google-apps.folder' and trashed = false"
    )
    resp = (
        service.files()
        .list(
            q=query,
            spaces="drive",
            fields="files(id, name)",
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
        )
        .execute()
    )
    files = resp.get("files", [])
    media = MediaFileUpload(str(local_path), resumable=True)

    if files:
        file_id = files[0]["id"]
        service.files().update(
            fileId=file_id,
            media_body=media,
            supportsAllDrives=True,
        ).execute()
        return "updated"

    metadata = {"name": local_path.name, "parents": [parent_id]}
    service.files().create(
        body=metadata,
        media_body=media,
        fields="id",
        supportsAllDrives=True,
    ).execute()
    return "uploaded"


def _upload_directory_to_drive(service, local_dir: Path, parent_id: str) -> tuple[int, int]:
    uploaded = 0
    updated = 0
    for entry in sorted(local_dir.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
        if entry.is_dir():
            sub_id = _get_or_create_drive_folder(service, entry.name, parent_id)
            sub_up, sub_upd = _upload_directory_to_drive(service, entry, sub_id)
            uploaded += sub_up
            updated += sub_upd
        elif entry.is_file():
            action = _upload_or_update_drive_file(service, entry, parent_id)
            if action == "uploaded":
                uploaded += 1
            else:
                updated += 1
    return uploaded, updated


def _get_drive_credentials(cfg: dict):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials as UserCredentials
    from google.oauth2.service_account import Credentials as ServiceAccountCredentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    scopes = ["https://www.googleapis.com/auth/drive"]
    token_path = BASE_DIR / "token.json"

    if token_path.exists():
        creds = UserCredentials.from_authorized_user_file(str(token_path), scopes)
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            token_path.write_text(creds.to_json(), encoding="utf-8")
        if creds and creds.valid:
            return creds

    for candidate in ("credentials.json", "oauth_credentials.json"):
        client_secrets = BASE_DIR / candidate
        if client_secrets.exists():
            flow = InstalledAppFlow.from_client_secrets_file(str(client_secrets), scopes)
            creds = flow.run_local_server(port=0)
            token_path.write_text(creds.to_json(), encoding="utf-8")
            log.info(f"Saved Google Drive OAuth token to {token_path.name}.")
            return creds

    sa_path = _resolve_service_account_path(cfg)
    if sa_path and sa_path.exists():
        return ServiceAccountCredentials.from_service_account_file(str(sa_path), scopes=scopes)

    return None


def sync_to_google_drive(extract_dir: Path, cfg: dict) -> None:
    folder_ref = cfg.get("google_drive_folder_id")
    if not folder_ref:
        log.info("GOOGLE_DRIVE_FOLDER_ID not set; skipping Google Drive sync.")
        return

    if not extract_dir.exists():
        log.warning(f"Extract directory {extract_dir} does not exist; skipping Google Drive sync.")
        return

    creds = _get_drive_credentials(cfg)
    if creds is None:
        log.warning("No Google Drive credentials (credentials.json or service account) found; skipping Google Drive sync.")
        return

    from googleapiclient.discovery import build

    root_folder_id = _extract_drive_folder_id(folder_ref)
    service = build("drive", "v3", credentials=creds, cache_discovery=False)

    date_folder_id = _get_or_create_drive_folder(service, extract_dir.name, root_folder_id)
    uploaded, updated = _upload_directory_to_drive(service, extract_dir, date_folder_id)
    log.info(
        f"Synced '{extract_dir.name}' to Google Drive folder {root_folder_id} "
        f"({uploaded} uploaded, {updated} updated)."
    )
    cleanup_local_export(extract_dir, cfg["export_dir"])


def cleanup_local_export(extract_dir: Path, export_dir: Path) -> None:
    """Remove locally extracted files and archives for the uploaded export date."""
    if extract_dir.exists():
        shutil.rmtree(extract_dir)
        log.info(f"Deleted local extracted directory: {extract_dir}")

    archives_dir = export_dir / "archives"
    if archives_dir.exists():
        date_str = extract_dir.name
        removed = 0
        for pattern in (
            f"claude_export_{date_str}.zip",
            f"claude_export_{date_str}_manifest.json",
            f"{date_str}_*",
        ):
            for path in archives_dir.glob(pattern):
                if path.is_file():
                    path.unlink()
                    removed += 1
        if removed:
            log.info(f"Deleted {removed} local archive file(s) for {date_str}.")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Automated Claude.ai data export and email downloader."
    )
    parser.add_argument(
        "-d",
        "--date",
        help="Specific date to export in YYYY-MM-DD format (defaults to yesterday).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    target_date: datetime | None = None
    date_str: str | None = None
    if args.date:
        try:
            target_date = datetime.strptime(args.date, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError(
                f"Invalid --date '{args.date}'. Expected format: YYYY-MM-DD."
            ) from exc
        date_str = target_date.strftime("%Y-%m-%d")
        log.info(f"Running export for specified date: {date_str}")

    cfg = load_config()
    download_url: str | None = None

    try:
        for attempt in (1, 2):
            since_utc = datetime.now(timezone.utc) - timedelta(hours=1)
            try:
                trigger_claude_export(cfg, target_date=target_date)
            except (NotLoggedInError, ChromeConnectionError):
                raise
            except Exception as exc:
                log.warning(
                    f"Export trigger did not complete ({exc}). "
                    "Assuming export may already be in process; checking email for download link..."
                )

            try:
                download_url = poll_for_export_link(cfg, since_utc=since_utc)
                break
            except TimeoutError as exc:
                if attempt == 1:
                    log.warning(
                        f"Export email polling timed out ({exc}). Retrying export process once..."
                    )
                    continue
                raise

        assert download_url is not None
        extract_dir = download_and_extract(download_url, cfg["export_dir"], date_str=date_str)
        sync_to_google_drive(extract_dir, cfg)
        export_date_label = date_str or (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        completion_msg = f"Export of Claude Thread for {export_date_label} is completed."
        send_notification_email(
            cfg,
            subject=completion_msg,
            body=completion_msg,
        )
    except Exception as exc:
        send_notification_email(
            cfg,
            subject="Claude Thread Saver: Export Failed",
            body=f"Unable to complete the export process.\n\nError: {exc}",
        )
        raise


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log.error(f"Export failed: {e}")
        sys.exit(1)
