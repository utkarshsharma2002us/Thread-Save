# How to Run Claude Daily Thread Saver

This guide lists all commands needed to set up, run, and schedule the automated Claude.ai daily export.

---

## 1. Prerequisites & Configuration

1. **Create `.env` from `.env.example`:**
   ```powershell
   Copy-Item .env.example .env
   ```
   Fill in your email credentials in `.env`:
   - `IMAP_SERVER` (e.g., `imap.gmail.com`)
   - `IMAP_PORT` (default: `993`)
   - `EMAIL_ADDRESS`
   - `EMAIL_APP_PASSWORD` (for Gmail, enable 2FA and generate an App Password)
   - Optional: `EMAIL_TIMEOUT_MINUTES`, `EMAIL_POLL_INTERVAL_SECONDS`, `EXPORT_DIR`

---

## 2. Launch Chrome with Remote Debugging

`daily_export.py` connects to a running Chrome instance on port `9222`.

```powershell
powershell -ExecutionPolicy Bypass -File .\launch_chrome.ps1
```

> **Note:** Close any existing Chrome windows before running this if port `9222` fails to bind. In the Chrome window that opens, make sure you are logged in to [claude.ai](https://claude.ai).

---

## 3. One-Time Login Setup (Alternative / Legacy Profile)

If you need to save a Playwright browser profile session directly:

```powershell
.\.venv\Scripts\python.exe setup_login.py
```

Log in to your Claude.ai account in the browser window that opens, then press **Enter** in the terminal.

---

## 4. Run the Export Manually

With Chrome running via `launch_chrome.ps1` and logged in to Claude.ai:

```powershell
.\.venv\Scripts\python.exe daily_export.py
```

What it does:
1. Connects to Chrome at `http://localhost:9222`.
2. Navigates to Claude.ai's **Export Data** settings, selects **Custom**, and sets the date range to **yesterday**.
3. Polls your email inbox via IMAP for the Claude export email.
4. Downloads the export archive(s) and extracts them into `exports/YYYY-MM-DD/`.

---

## 5. Schedule Daily Runs (Windows Task Scheduler)

Register a daily scheduled task (default time is `23:00`):

```powershell
powershell -ExecutionPolicy Bypass -File .\setup_scheduler.ps1 -RunTime "23:00"
```

Replace `"23:00"` with your preferred daily time in 24-hour format.

### Useful Task Scheduler Commands

- **Check task status:**
  ```powershell
  Get-ScheduledTask -TaskName "ClaudeDailyThreadExport"
  ```
- **Run the scheduled task immediately:**
  ```powershell
  Start-ScheduledTask -TaskName "ClaudeDailyThreadExport"
  ```
- **Remove the scheduled task:**
  ```powershell
  Unregister-ScheduledTask -TaskName "ClaudeDailyThreadExport" -Confirm:$false
  ```

---

## 6. Output & Logs

- **Extracted threads:** `exports/YYYY-MM-DD/`
- **Downloaded archives:** `exports/archives/`
- **Execution logs:** `export.log`

To tail the log file in PowerShell:
```powershell
Get-Content export.log -Wait -Tail 30
```
