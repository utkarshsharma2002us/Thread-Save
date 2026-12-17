# Claude Daily Thread Saver

Automatically exports your **Claude.ai** chat history every day, downloads and extracts the export archive, and optionally syncs your conversations to a **Google Sheet**.

---

## How It Works

When you run `daily_export.py`, it executes the following pipeline:

1. **Connect to Chrome (CDP):**
   Connects via Playwright to a running Chrome instance with remote debugging enabled on `http://localhost:9222` (started via `launch_chrome.ps1` using a dedicated `chrome_debug_profile`).
2. **Trigger Claude.ai Export:**
   Navigates to `https://claude.ai/new#settings/data-privacy-controls/export-data`, selects **Custom** date range, and sets the range to **yesterday** (or a specific date if `--date YYYY-MM-DD` is passed).
   - If Claude prompts for an email **OTP verification code**, the script automatically polls your inbox via IMAP, extracts the code, and submits it.
3. **Poll Email for Export Link:**
   Polls your configured IMAP inbox (e.g., Gmail) until the Claude.ai data export email arrives and extracts the download URL.
4. **Download & Extract:**
   Downloads the `.zip` archive to `exports/archives/` (falling back to downloading through the authenticated Chrome page if needed) and extracts the contents into `exports/YYYY-MM-DD/`.
5. **Sync to Google Sheets (Optional):**
   If `GOOGLE_SHEET_URL` and a Google service account JSON file are configured, parses the exported conversations and appends new threads to the first worksheet of your Google Sheet (deduplicating by `Conversation ID`).

---

## Project Structure

| File / Folder | Purpose |
| :--- | :--- |
| `daily_export.py` | Main automation script (Playwright export trigger, IMAP polling, download/extract, Google Sheets sync). |
| `launch_chrome.ps1` | Launches Chrome with `--remote-debugging-port=9222` and a dedicated `chrome_debug_profile` directory. |
| `setup_login.py` | Legacy/alternative one-time Playwright login script using `browser_profile/`. |
| `setup_scheduler.ps1` | Registers a daily Windows Task Scheduler job (`ClaudeDailyThreadExport`). |
| `.env.example` | Template for environment variables. Copy this to `.env` before running. |
| `.env` | Your local configuration (IMAP credentials, export directory, optional Google Sheets settings). |
| `service_account.json` | *(Optional)* Google Cloud service account credentials for Google Sheets sync (also supports `service_account.json.json` or `GOOGLE_SERVICE_ACCOUNT_FILE` in `.env`). |
| `exports/` | Output directory containing `archives/` (`.zip` files) and `YYYY-MM-DD/` (extracted thread files). |
| `export.log` | Detailed execution log for all runs. |

---

## Prerequisites & Setup

### 1. Python Environment
Ensure the virtual environment (`.venv`) is set up with the required dependencies (`playwright`, `python-dotenv`, `requests`, `gspread`, etc.).

### 2. Configure `.env`
Copy `.env.example` to `.env`:
```powershell
Copy-Item .env.example .env
```

Edit `.env` and fill in your email settings:
```ini
IMAP_SERVER=imap.gmail.com
IMAP_PORT=993
EMAIL_ADDRESS=your_email@gmail.com
EMAIL_APP_PASSWORD=your_16_char_app_password

EMAIL_TIMEOUT_MINUTES=60
EMAIL_POLL_INTERVAL_SECONDS=30
EXPORT_DIR=d:\Askcruz_tasks\Thread_save\exports

# Session notification emails (SMTP)
SMTP_SERVER=smtp.gmail.com
SMTP_PORT=465
NOTIFY_FROM_EMAIL=uditsharma1508@gmail.com
NOTIFY_TO_EMAIL=utkarsh@askcruz.com
```
> **Gmail users:** You must enable **2-Factor Authentication (2FA)** on your Google account and generate a 16-character **App Password** for `EMAIL_APP_PASSWORD`.

### 3. *(Optional)* Configure Google Sheets Sync
To automatically append exported threads to a Google Sheet:
1. Create a Google Cloud Service Account and download its JSON key file as `service_account.json` in the project root (or set `GOOGLE_SERVICE_ACCOUNT_FILE` in `.env`).
2. Share your target Google Sheet with the service account's `client_email` (with **Editor** access).
3. Add `GOOGLE_SHEET_URL=<your-sheet-url>` to `.env`.

The script will automatically create the header row (`Export Date`, `Conversation ID`, `Title`, `Created At`, `Updated At`, `Message Count`, `First User Message`, `Chat Thread`) if the sheet is empty.

---

## Usage

### Step 1: Launch Chrome with Remote Debugging
Start the dedicated Chrome instance:
```powershell
.\launch_chrome.ps1
```
In the Chrome window that opens, make sure you are logged in to [claude.ai](https://claude.ai). Keep this Chrome window running in the background.

### Step 2: Run the Export Manually
Export yesterday's threads:
```powershell
.\.venv\Scripts\python.exe daily_export.py
```

Export a specific date (`YYYY-MM-DD`):
```powershell
.\.venv\Scripts\python.exe daily_export.py --date 2026-12-10
```

### Step 3: Schedule Daily Runs (Windows Task Scheduler)
Register a daily scheduled task (defaults to `23:50`):
```powershell
.\setup_scheduler.ps1 -RunTime "23:50"
```

Useful Task Scheduler commands:
- **Check task status:**
  ```powershell
  Get-ScheduledTask -TaskName "ClaudeDailyThreadExport"
  ```
- **Run immediately:**
  ```powershell
  Start-ScheduledTask -TaskName "ClaudeDailyThreadExport"
  ```
- **Remove task:**
  ```powershell
  Unregister-ScheduledTask -TaskName "ClaudeDailyThreadExport" -Confirm:$false
  ```

---

## Output & Logs

- **Zip archives:** `exports/archives/`
- **Extracted threads:** `exports/YYYY-MM-DD/`
- **Logs:** `export.log`

To watch logs in real time in PowerShell:
```powershell
Get-Content export.log -Wait -Tail 30
```

---

## Troubleshooting

- **"Could not connect to Chrome at http://localhost:9222":**
  Make sure you ran `.\launch_chrome.ps1` and that Chrome is still open. If port `9222` failed to bind, close all existing Chrome windows and run `.\launch_chrome.ps1` again.
- **"Not logged in to Claude.ai":**
  Open [claude.ai](https://claude.ai) in the Chrome window launched by `launch_chrome.ps1` and sign in.
- **Email polling times out:**
  Verify `IMAP_SERVER`, `EMAIL_ADDRESS`, and `EMAIL_APP_PASSWORD` in `.env`, and check `export.log` for IMAP connection errors.
- **Google Sheets sync skipped or fails:**
  Confirm `GOOGLE_SHEET_URL` is set in `.env`, `service_account.json` exists, and the sheet is shared with the service account email.
