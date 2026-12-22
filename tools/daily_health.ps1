<#
.SYNOPSIS
    Runs the daily health data jobs with default arguments:
      1. copy_oscar.py
      2. ../oura/main.py (Oura export)
      3. import_oscar.py
      4. copy_smb.py

    All scripts run with the "oura" conda environment's Python. Each one runs from its
    own folder so relative paths (.env, oura.csv, token file) resolve correctly.
    A failure in one script does not stop the others.

    If the Oura export writes at least one row, the file named in its last
    "Exported <N> total rows to <path>" message is opened right away, without
    waiting for the remaining jobs.

    When launched from File Explorer (double-click on daily_health.cmd, or
    "Run with PowerShell"), the window waits for a key press before closing.
#>

$ErrorActionPreference = 'Stop'

$python = Join-Path $env:USERPROFILE 'anaconda3\envs\oura\python.exe'
$datalogDir = $PSScriptRoot
$ouraDir = Join-Path (Split-Path $PSScriptRoot -Parent) 'oura'

$jobs = @(
    # Backup OSCAR data (today's imports will be backed up tomorrow)
    @{ Name = 'Backup OSCAR'; Dir = $datalogDir; Script = 'copy_oscar.py' }

    # Export Oura CSV file and Oura sleep staging
    @{ Name = 'Export Oura'; Dir = $ouraDir; Script = 'export_oura.py'; OpenOnExport = $true }

    # Import enabled sources (AirBridge, SomnoTrace, Oura sleep staging) into OSCAR
    # (must be done after the Oura export)
    @{ Name = 'Import OSCAR'; Dir = $datalogDir; Script = 'import_oscar.py' }

    # Backup enabled SMB shares (AirBridge, SomnoTrace) to Dropbox directory
    @{ Name = 'Backup SMB'; Dir = $datalogDir; Script = 'copy_smb.py' }
)

function Test-LaunchedFromExplorer {
    # Walk up the parent process chain (powershell -> cmd -> explorer, or powershell -> explorer).
    try {
        $id = $PID
        for ($i = 0; $i -lt 3; $i++) {
            $proc = Get-CimInstance Win32_Process -Filter "ProcessId = $id"
            if (-not $proc) { return $false }
            $parent = Get-CimInstance Win32_Process -Filter "ProcessId = $($proc.ParentProcessId)"
            if (-not $parent) { return $false }
            if ($parent.Name -ieq 'explorer.exe') { return $true }
            if ($parent.Name -inotin @('cmd.exe', 'powershell.exe', 'pwsh.exe')) { return $false }
            $id = $parent.ProcessId
        }
    } catch { }
    return $false
}

$failed = @()

if (-not (Test-Path $python)) {
    Write-Host "Python not found: $python" -ForegroundColor Red
    $failed += 'all (missing Python)'
} else {
    foreach ($job in $jobs) {
        Write-Host ''
        Write-Host "=== $($job.Name): $($job.Script) ===" -ForegroundColor Cyan
        Push-Location $job.Dir
        try {
            # -u: unbuffered so output appears live while it is also captured.
            & $python -u $job.Script | Tee-Object -Variable output | Out-Host
            if ($LASTEXITCODE -ne 0) {
                Write-Host "$($job.Name) failed (exit code $LASTEXITCODE)" -ForegroundColor Red
                $failed += $job.Name
            } elseif ($job.OpenOnExport) {
                # Open the file from the last "Exported <N> total rows to <path>" message.
                # A relative path resolves against $job.Dir, the current location here.
                $exported = $output | Select-String -Pattern 'Exported (\d+) total rows to (.+)$' | Select-Object -Last 1
                if ($exported -and [int]$exported.Matches[0].Groups[1].Value -ge 1) {
                    Invoke-Item -LiteralPath $exported.Matches[0].Groups[2].Value.Trim()
                }
            }
        } catch {
            Write-Host "$($job.Name) failed: $_" -ForegroundColor Red
            $failed += $job.Name
        } finally {
            Pop-Location
        }
    }
}

Write-Host ''
if ($failed.Count -eq 0) {
    Write-Host 'All jobs completed successfully.' -ForegroundColor Green
    $exitCode = 0
} else {
    Write-Host "Failed: $($failed -join ', ')" -ForegroundColor Red
    $exitCode = 1
}

if (Test-LaunchedFromExplorer) {
    Write-Host ''
    Write-Host 'Press any key to exit...'
    [void][System.Console]::ReadKey($true)
}

exit $exitCode
