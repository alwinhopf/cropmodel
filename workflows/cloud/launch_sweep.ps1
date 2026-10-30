# Cross-Platform Windows PowerShell Launcher for CropModel Cloud Compute
param(
    [string]$Mode = "smoke-test",
    [string]$Payload = "",
    [string]$RunCmd = "",
    [string]$RunId = "",
    [string]$Project = "",
    [string]$Region = "europe-west1",
    [string]$Zone = "europe-west1-b",
    [string]$MachineType = "c2d-highcpu-16",
    [string]$OutputDir = "",
    [string]$ResumeDir = "",
    [string]$SourceDir = "",
    [int]$Timeout = 0,
    [int]$CheckpointInterval = 0,
    [int]$CollectionTimeoutSeconds = 0,
    [int]$BootDiskGb = 0,
    [string]$BucketName = "",
    [switch]$WeatherOnDisk,
    [switch]$ResultsOnDisk,
    [switch]$StoreResultsInCloud,
    [switch]$NoWait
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
if ($Payload) { $cmdArgs += @("--payload", $Payload) }
if ($RunCmd) { $cmdArgs += @("--run-cmd", $RunCmd) }
if ($RunId) { $cmdArgs += @("--run-id", $RunId) }
if ($Project) { $cmdArgs += @("--project", $Project) }
if ($Region) { $cmdArgs += @("--region", $Region) }
if ($Zone) { $cmdArgs += @("--zone", $Zone) }
if ($MachineType) { $cmdArgs += @("--machine-type", $MachineType) }
if ($OutputDir) { $cmdArgs += @("--output-dir", $OutputDir) }
if ($ResumeDir) { $cmdArgs += @("--resume-dir", $ResumeDir) }
if ($SourceDir) { $cmdArgs += @("--source-dir", $SourceDir) }
if ($Timeout -gt 0) { $cmdArgs += @("--timeout", "$Timeout") }
if ($CheckpointInterval -gt 0) { $cmdArgs += @("--checkpoint-interval", "$CheckpointInterval") }
if ($CollectionTimeoutSeconds -gt 0) { $cmdArgs += @("--collection-timeout-seconds", "$CollectionTimeoutSeconds") }
if ($BootDiskGb -gt 0) { $cmdArgs += @("--boot-disk-gb", "$BootDiskGb") }
if ($BucketName) { $cmdArgs += @("--bucket-name", $BucketName) }
if ($WeatherOnDisk) { $cmdArgs += "--weather-on-disk" }
if ($ResultsOnDisk) { $cmdArgs += "--results-on-disk" }
if ($StoreResultsInCloud) { $cmdArgs += "--store-results-in-cloud" }
if ($NoWait) { $cmdArgs += "--no-wait" }

Write-Host ">>> Invoking CropModel Cloud Orchestrator via Python on Windows..."
& $pythonExe $cmdArgs
