# Cross-Platform Windows PowerShell Launcher for CropModel Cloud Compute
param(
    [string]$Mode = "smoke-test",
    [string]$Provider = "gcp",
    [string]$Payload = "",
    [string]$RunCmd = "",
    [string]$RunId = "",
    [string]$Project = "",
    [string]$CompartmentId = "",
    [string]$TenancyId = "",
    [string]$Region = "",
    [string]$Zone = "",
    [string]$MachineType = "",
    [string]$SubnetId = "",
    [string]$ImageId = "",
    [int]$Ocpus = 0,
    [int]$MemoryGb = 0,
    [string]$SshKeyFile = "",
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
    [switch]$OnDemand,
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
if ($Provider) { $cmdArgs += @("--provider", $Provider) }
if ($Payload) { $cmdArgs += @("--payload", $Payload) }
if ($RunCmd) { $cmdArgs += @("--run-cmd", $RunCmd) }
if ($RunId) { $cmdArgs += @("--run-id", $RunId) }
if ($Project) { $cmdArgs += @("--project", $Project) }
if ($CompartmentId) { $cmdArgs += @("--compartment-id", $CompartmentId) }
if ($TenancyId) { $cmdArgs += @("--tenancy-id", $TenancyId) }
if ($Region) { $cmdArgs += @("--region", $Region) }
if ($Zone) { $cmdArgs += @("--zone", $Zone) }
if ($MachineType) { $cmdArgs += @("--machine-type", $MachineType) }
if ($SubnetId) { $cmdArgs += @("--subnet-id", $SubnetId) }
if ($ImageId) { $cmdArgs += @("--image-id", $ImageId) }
if ($Ocpus -gt 0) { $cmdArgs += @("--ocpus", "$Ocpus") }
if ($MemoryGb -gt 0) { $cmdArgs += @("--memory-gb", "$MemoryGb") }
if ($SshKeyFile) { $cmdArgs += @("--ssh-key-file", $SshKeyFile) }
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
if ($OnDemand) { $cmdArgs += "--on-demand" }
if ($NoWait) { $cmdArgs += "--no-wait" }

Write-Host ">>> Invoking CropModel Cloud Orchestrator via Python on Windows..."
& $pythonExe $cmdArgs
