<#
.SYNOPSIS
    Builds Gold WinPE (boot.wim) natively using DISM.exe on a Windows host.
    Exports Index 1 (pure WinPE) from stock Windows 11 LTSC boot.wim, injects
    VirtIO + Intel/Realtek NIC + Intel VMD/RST drivers, verifies curl.exe,
    and writes clean startnet.cmd fallback.
#>
param(
    [string]$WorkDir = "C:\MarelWinPE",
    [string]$StockBootWim = "C:\MarelWinPE\boot-stock.wim",
    [string]$DriversDir = "C:\MarelWinPE\drivers",
    [string]$OutBootWim = "C:\MarelWinPE\boot.wim",
    [string]$ServerIp = "",
    [int]$ApiPort = 8085
)

$ErrorActionPreference = "Stop"
if ([string]::IsNullOrWhiteSpace($ServerIp)) {
    throw "Parameter -ServerIp is required (pass your MAREL-Deploy server IP, e.g. -ServerIp 10.0.0.10)."
}
$MountDir = Join-Path $WorkDir "mount"
$ExportWim = Join-Path $WorkDir "boot-index1.wim"

New-Item -ItemType Directory -Force -Path $WorkDir, $MountDir | Out-Null

# Ensure no stale mounts remain
dism /Cleanup-Mountpoints | Out-Null

if (Test-Path $ExportWim) { Remove-Item -Force $ExportWim }
if (Test-Path $OutBootWim) { Remove-Item -Force $OutBootWim }

Write-Host "[1/5] Exporting Index 1 (Microsoft Windows PE) from stock boot.wim..."
& dism /Export-Image /SourceImageFile:$StockBootWim /SourceIndex:1 /DestinationImageFile:$ExportWim /Compress:max
if ($LASTEXITCODE -ne 0) { throw "DISM Export-Image failed with exit code $LASTEXITCODE" }

Write-Host "[2/5] Mounting Gold WinPE image..."
& dism /Mount-Wim /WimFile:$ExportWim /Index:1 /MountDir:$MountDir
if ($LASTEXITCODE -ne 0) { throw "DISM Mount-Wim failed with exit code $LASTEXITCODE" }

try {
    Write-Host "[3/5] Injecting drivers from $DriversDir ..."
    $driverReport = & dism /Image:$MountDir /Add-Driver /Driver:$DriversDir /Recurse /ForceUnsigned
    $driverReport | Out-File -FilePath (Join-Path $WorkDir "dism-drivers.log") -Encoding utf8
    Write-Host ($driverReport -join "`n")

    Write-Host "[4/5] Ensuring curl.exe, tar.exe (+ archiveint.dll) & universal startnet.cmd inside WinPE..."
    foreach ($tool in @("curl.exe", "tar.exe", "archiveint.dll")) {
        $winpeTool = Join-Path $MountDir "Windows\System32\$tool"
        if (-not (Test-Path $winpeTool)) {
            Copy-Item "C:\Windows\System32\$tool" $winpeTool -Force
            Write-Host "Copied C:\Windows\System32\$tool into WinPE."
        } else {
            Write-Host "$tool already present in WinPE."
        }
    }

    # Remove setup winpeshl.ini if present so startnet.cmd always runs
    $winpeshl = Join-Path $MountDir "Windows\System32\winpeshl.ini"
    if (Test-Path $winpeshl) {
        Remove-Item -Force $winpeshl
    }

    $startnetPath = Join-Path $MountDir "Windows\System32\startnet.cmd"
    $startnetContent = @"
@echo off
setlocal enabledelayedexpansion
echo [marel-deploy] Gold WinPE universal startnet.cmd
wpeinit
set NET_OK=0
for /L %%i in (1,1,20) do (
  curl.exe -sS --max-time 3 http://$ServerIp`:$ApiPort/health >NUL 2>&1 && (
    set NET_OK=1
    goto :net_ok
  )
  ping -n 2 127.0.0.1 >NUL
)
:net_ok
if "!NET_OK!"=="0" (
  echo [marel-deploy] ERROR: API unreachable. Dropping to shell.
  cmd /k
  exit /b 1
)
set "MAC="
for /f "tokens=1 delims=," %%a in ('getmac /fo csv /nh') do (
  if not defined MAC set "MAC=%%~a"
)
set "MAC=!MAC:-=:!"
curl.exe -fsS --max-time 10 "http://$ServerIp`:$ApiPort/api/winpe/stage/!MAC!.cmd" -o X:\stage.cmd
if errorlevel 1 (
  cmd /k
  exit /b 1
)
call X:\stage.cmd
"@
    [System.IO.File]::WriteAllText($startnetPath, ($startnetContent -replace "`r?`n", "`r`n"), [System.Text.Encoding]::ASCII)

    $installedDrivers = & dism /Image:$MountDir /Get-Drivers
    $installedDrivers | Out-File -FilePath (Join-Path $WorkDir "installed-drivers.txt") -Encoding utf8

    Write-Host "[5/5] Committing and unmounting Gold WinPE..."
    & dism /Unmount-Wim /MountDir:$MountDir /Commit
    if ($LASTEXITCODE -ne 0) { throw "DISM Unmount-Wim /Commit failed with exit code $LASTEXITCODE" }
} catch {
    Write-Warning "Build failed, discarding mount..."
    & dism /Unmount-Wim /MountDir:$MountDir /Discard | Out-Null
    throw
}

# Re-export for maximum compression & clean WIM metadata
& dism /Export-Image /SourceImageFile:$ExportWim /SourceIndex:1 /DestinationImageFile:$OutBootWim /Compress:max /Bootable
if ($LASTEXITCODE -ne 0) { throw "Final DISM Export-Image failed with exit code $LASTEXITCODE" }

$info = Get-Item $OutBootWim
Write-Host "SUCCESS: Gold WinPE created at $OutBootWim ($($info.Length) bytes)"
