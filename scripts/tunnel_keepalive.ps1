# Keeps the fo-scanner SSH tunnel watchdog running; restarts it if the process ever exits.
$ErrorActionPreference = 'Continue'
$created = $false
$m = New-Object System.Threading.Mutex($true, 'Local\fo-scanner-tunnel-loop', [ref]$created)
if (-not $created) { exit 0 }   # another copy is already running
Set-Location 'C:\Users\priya\OneDrive\Desktop\scanner'
while ($true) {
    & 'C:\Users\priya\AppData\Local\Microsoft\WindowsApps\python.exe' -u scripts\run_tunnel.py 2>> logs\tunnel_stderr.txt
    Add-Content logs\tunnel_stderr.txt "$(Get-Date -Format s) watchdog exited (code $LASTEXITCODE); restarting in 10s"
    Start-Sleep -Seconds 10
}
