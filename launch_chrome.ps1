# Launches your real Chrome with remote debugging enabled on port 9222.
$ProfileDir = Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) "chrome_debug_profile"
Start-Process "chrome.exe" "--remote-debugging-port=9222 --user-data-dir=`"$ProfileDir`""
Write-Host "Chrome launched with remote debugging on port 9222."
