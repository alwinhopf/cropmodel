# Cross-Platform Windows PowerShell Launcher for CropModel Cloud Compute
param(
    [string]$Mode = "smoke-test",
    [string]$Project = "",
    [string]$Region = "europe-west1",
    [string]$Zone = "europe-west1-b",
    [string]$MachineType = "c2d-highcpu-16",
    [string]$OutputDir = ""
)

$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$pythonExe = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $pythonExe) {
    $pythonExe = (Get-Command py -ErrorAction SilentlyContinue).Source
}

if (-not $pythonExe) {
    Write-Error "Python was not found in PATH. Please install Python 3.10+ on Windows."
    exit 1
}

$runnerScript = Join-Path $scriptDir "cloud_runner.py"

$cmdArgs = @($runnerScript, $Mode)
if ($Project) { $cmdArgs += @("--project", $Project) }
if ($Region) { $cmdArgs += @("--region", $Region) }
if ($Zone) { $cmdArgs += @("--zone", $Zone) }
if ($MachineType) { $cmdArgs += @("--machine-type", $MachineType) }
if ($OutputDir) { $cmdArgs += @("--output-dir", $OutputDir) }

Write-Host ">>> Invoking CropModel Cloud Orchestrator via Python on Windows..."
& $pythonExe $cmdArgs
