# Runs the public backend on this computer and restarts it if it stops.
# Only this computer can reach the port; Tailscale Funnel publishes it over HTTPS.
# See "Host on your own computer" in backend/README.md.
param(
    [int]$Port = 8000,
    # Start the backend hidden at every sign-in to Windows, then exit.
    [switch]$InstallStartup
)
$ErrorActionPreference = "Stop"

if ($InstallStartup) {
    $path = Join-Path ([Environment]::GetFolderPath("Startup")) "CV chatbot backend.lnk"
    $shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($path)
    $shortcut.TargetPath = "$PSHOME\powershell.exe"
    $shortcut.Arguments = "-NoProfile -WindowStyle Hidden -File `"$PSCommandPath`" -Port $Port"
    $shortcut.Save()
    Write-Output "The backend will start when you sign in to Windows. To undo this, delete: $path"
    exit
}

# These override backend/.env, so local development keeps its own settings.
$env:FRONTEND_ORIGIN = "https://hcosm.dev"
$env:FORWARDED_ALLOW_IPS = "127.0.0.1"

Set-Location (Join-Path $PSScriptRoot "..\..\backend")
New-Item -ItemType Directory -Force storage | Out-Null
$log = "storage\public-backend.log"
Write-Output "Backend running on http://127.0.0.1:$Port. Log: backend\$log. Press Ctrl+C to stop."
while ($true) {
    # Access logging is off so visitor addresses are not kept in the log.
    cmd /c ".venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port $Port --no-access-log >> $log 2>&1"
    Start-Sleep -Seconds 5
}
