# Auto-starts the F&O scanner (recorder + dashboard + NIFTY futures orderflow collector, plus tunnel if needed)
# every Monday-Friday at 09:14 local time (IST), with catch-up if the PC wakes up during market hours (09:14-15:35).
$ErrorActionPreference = 'Continue'
$created = $false
$m = New-Object System.Threading.Mutex($true, 'Local\fo-scanner-autostart-loop', [ref]$created)
if (-not $created) { exit 0 }

Set-Location 'C:\Users\priya\OneDrive\Desktop\scanner'
if (-not (Test-Path 'logs')) { New-Item -ItemType Directory -Path 'logs' | Out-Null }
$logFile = Join-Path 'C:\Users\priya\OneDrive\Desktop\scanner' 'logs\autostart.log'

function Write-AutoLog([string]$msg) {
    Add-Content -Path $logFile -Value "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $msg"
}

function Test-ScriptRunning([string]$pattern) {
    $p = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -like 'python*' -and $_.CommandLine -match $pattern }
    return ($null -ne $p)
}

Write-AutoLog "autostart daemon started (PID $PID); schedule Mon-Fri 09:14-15:35 local time"

$lastRecorderLaunch = [datetime]::MinValue
$lastDashboardLaunch = [datetime]::MinValue
$lastOrderflowLaunch = [datetime]::MinValue

while ($true) {
    try {
        $now = Get-Date
        $isWeekday = ($now.DayOfWeek -ge [DayOfWeek]::Monday) -and ($now.DayOfWeek -le [DayOfWeek]::Friday)
        $mins = $now.Hour * 60 + $now.Minute
        $inWindow = ($mins -ge (9 * 60 + 14)) -and ($mins -le (15 * 60 + 35))

        if ($isWeekday -and $inWindow) {
            # 1. Ensure SSH tunnel is running first
            if (-not (Test-ScriptRunning 'run_tunnel\.py')) {
                Write-AutoLog "tunnel not running; starting fo-scanner-tunnel"
                if (Test-Path 'C:\Users\priya\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup\fo-scanner-tunnel.lnk') {
                    Start-Process -FilePath 'C:\Users\priya\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup\fo-scanner-tunnel.lnk'
                } else {
                    Start-Process -FilePath 'powershell.exe' -ArgumentList '-NoProfile','-WindowStyle','Hidden','-ExecutionPolicy','Bypass','-File','C:\Users\priya\OneDrive\Desktop\scanner\scripts\tunnel_keepalive.ps1' -WorkingDirectory 'C:\Users\priya\OneDrive\Desktop\scanner' -WindowStyle Hidden
                }
                Start-Sleep -Seconds 5
            }

            # 2. Ensure option-chain recorder is running (30s cooldown between restarts)
            if ((-not (Test-ScriptRunning 'run_recorder\.py')) -and (($now - $lastRecorderLaunch).TotalSeconds -ge 30)) {
                Write-AutoLog "starting run_recorder.py"
                Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', '""C:\Users\priya\AppData\Local\Microsoft\WindowsApps\python.exe" -u scripts\run_recorder.py >> "C:\Users\priya\OneDrive\Desktop\scanner\logs\recorder.log" 2>&1"' -WorkingDirectory 'C:\Users\priya\OneDrive\Desktop\scanner' -WindowStyle Hidden
                $lastRecorderLaunch = $now
            }

            # 3. Ensure local dashboard is running (30s cooldown between restarts)
            if ((-not (Test-ScriptRunning 'run_dashboard\.py')) -and (($now - $lastDashboardLaunch).TotalSeconds -ge 30)) {
                Write-AutoLog "starting run_dashboard.py"
                Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', '""C:\Users\priya\AppData\Local\Microsoft\WindowsApps\python.exe" -u scripts\run_dashboard.py >> "C:\Users\priya\OneDrive\Desktop\scanner\logs\dashboard.log" 2>&1"' -WorkingDirectory 'C:\Users\priya\OneDrive\Desktop\scanner' -WindowStyle Hidden
                $lastDashboardLaunch = $now
            }
            # 4. Ensure NIFTY futures orderflow collector is running (30s cooldown between restarts)
            if ((-not (Test-ScriptRunning 'run_orderflow\.py')) -and (($now - $lastOrderflowLaunch).TotalSeconds -ge 30)) {
                Write-AutoLog "starting run_orderflow.py"
                Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', '""C:\Users\priya\AppData\Local\Microsoft\WindowsApps\python.exe" -u scripts\run_orderflow.py --download-scrip-master >> "C:\Users\priya\OneDrive\Desktop\scanner\logs\orderflow.log" 2>&1"' -WorkingDirectory 'C:\Users\priya\OneDrive\Desktop\scanner' -WindowStyle Hidden
                $lastOrderflowLaunch = $now
            }
        }
    } catch {
        Write-AutoLog "loop error: $($_.Exception.Message)"
    }
    Start-Sleep -Seconds 15
}
