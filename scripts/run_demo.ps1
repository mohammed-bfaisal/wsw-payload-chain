# Start ground, OBC and payload on this laptop (localhost profile) and open the display.
#   powershell -ExecutionPolicy Bypass -File scripts\run_demo.ps1            # interactive, Ctrl+C stops all three
#   powershell -ExecutionPolicy Bypass -File scripts\run_demo.ps1 -Auto      # one capture in 15 s, print result, exit
param([switch]$Auto, [double]$Ahead = 15, [string]$Mode = "dual", [string]$Ports = "config")
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$env:PYTHONUTF8 = "1"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:PYTHONPATH = "$root\src;$env:PYTHONPATH"
$demoArgs = @("$root\scripts\run_demo.py", "--channel-mode", $Mode, "--ahead", "$Ahead", "--ports", $Ports)
if ($Auto) { $demoArgs += "--auto" } else { Start-Process "http://127.0.0.1:7844" }
python @demoArgs
exit $LASTEXITCODE
