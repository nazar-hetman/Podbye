# Installs an older release, gives it data, upgrades it, and compares.
#
#   pwsh tools/upgrade_check.ps1 -OldTag v1.0.0-beta.9 -OldSource <checkout of that tag>
#       -NewSetup installer\Output\PodbyeSetup-<version>.exe -NewFolder dist\Podbye
#
# Only for GitHub's disposable machines: it installs Podbye and replaces the
# account's Podbye settings, saved scans and History.
param([string]$OldTag, [string]$OldSource, [string]$NewSetup, [string]$NewFolder, [string]$Python = "python")
$ErrorActionPreference = "Stop"
trap { Write-Output "FAILED: $_ at line $($_.InvocationInfo.ScriptLineNumber)"; exit 1 }
if ($env:GITHUB_ACTIONS -ne "true") { throw "This replaces Podbye's data. It runs on GitHub's machines only." }

$version = $OldTag.TrimStart("v")
$work = New-Item -ItemType Directory (Join-Path ([IO.Path]::GetTempPath()) "podbye-upgrade-$version")
$data = Join-Path $PSScriptRoot "upgrade_data.py"
$app = Join-Path $env:LOCALAPPDATA "Programs\Podbye"
$env:QT_QPA_PLATFORM = "offscreen"; $env:PYTHONUTF8 = "1"

function Invoke-Data([string]$Source) {
    $env:PYTHONPATH = $Source
    & $Python -X faulthandler -P $data @args 2>&1 | ForEach-Object { "$_" } | Write-Output
    if ($LASTEXITCODE) { throw "upgrade_data.py $($args[0]) failed ($LASTEXITCODE)" }
}
function Install([string]$Setup) {
    $p = Start-Process $Setup "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CURRENTUSER" -PassThru
    if (-not $p.WaitForExit(180000)) { $p.Kill(); throw "$Setup did not finish" }
    if ($p.ExitCode) { throw "$Setup ended with code $($p.ExitCode)" }
}
function Open-Podbye {
    $env:QT_QPA_PLATFORM = ""
    $p = Start-Process "$app\Podbye.exe" -PassThru
    $env:QT_QPA_PLATFORM = "offscreen"
    for ($i = 0; $i -lt 60 -and $p.MainWindowTitle -cne "PODBYE"; $i++) { Start-Sleep -Milliseconds 500; $p.Refresh() }
    if ($p.HasExited -or $p.MainWindowTitle -cne "PODBYE") { throw "Podbye did not open" }
    Start-Sleep 3
    $p
}
function Close-Podbye($p) {
    # Ask again which window it is: older versions show another one for a moment
    # at start, and a request to that one is lost.
    $p.Refresh()
    $asked = $p.CloseMainWindow()
    if (-not $asked -or -not $p.WaitForExit(60000)) {
        # What it is waiting for: the stack of every thread.
        py-spy dump --pid $p.Id 2>&1 | ForEach-Object { "$_" } | Write-Output
        throw "Podbye did not close (the window took the request: $asked)"
    }
}

$release = "https://github.com/nazar-hetman/Podbye/releases/download/$OldTag"
$setup = "PodbyeSetup-$version.exe"
Invoke-WebRequest "$release/$setup" -OutFile "$work\$setup"
Invoke-WebRequest "$release/SHA256SUMS.txt" -OutFile "$work\SHA256SUMS.txt"
$sum = (Get-FileHash "$work\$setup" -Algorithm SHA256).Hash.ToLower()
if (-not (Select-String -Path "$work\SHA256SUMS.txt" -SimpleMatch "$sum  $setup")) { throw "checksum of $setup differs" }

foreach ($folder in "$env:APPDATA\Podbye", "$env:LOCALAPPDATA\Podbye", $app) {
    if (Test-Path $folder) { Remove-Item $folder -Recurse -Force }
}
Install "$work\$setup"
Invoke-Data $OldSource fill "$work\files"
Close-Podbye (Open-Podbye)
Invoke-Data $OldSource read "$work\files" "$work\before.json"

# The new one is installed while the old one is open, as people do.
$running = Open-Podbye
Install (Resolve-Path $NewSetup).Path
$running.Refresh()
Write-Output "the open old version was closed by Setup: $($running.HasExited)"
if (-not $running.HasExited) { Close-Podbye $running; Install (Resolve-Path $NewSetup).Path }
$installed = (Get-Item "$app\Podbye.exe").VersionInfo.ProductVersion
Write-Output "installed after the upgrade: $installed"
1..6 | ForEach-Object { $closing = Open-Podbye; $since = Get-Date; Close-Podbye $closing
    Write-Output ("closed in {0:N1} s" -f ((Get-Date) - $since).TotalSeconds) }
Invoke-Data (Split-Path $PSScriptRoot) read "$work\files" "$work\after.json"

$root = (Resolve-Path $NewFolder).Path
$wanted = Get-ChildItem $root -Recurse -File | ForEach-Object { $_.FullName.Substring($root.Length + 1) }
$found = Get-ChildItem $app -Recurse -File | ForEach-Object { $_.FullName.Substring($app.Length + 1) } |
    Where-Object { $_ -notlike "unins*" }
$different = @($wanted | Where-Object {
    -not (Test-Path "$app\$_") -or (Get-FileHash "$app\$_").Hash -ne (Get-FileHash "$root\$_").Hash })
$left = @($found | Where-Object { $_ -notin $wanted })
Write-Output "files of the new version missing or different: $($different.Count) $($different -join ', ')"
Write-Output "files left over from ${version}: $($left.Count) $($left -join ', ')"

& $Python $data compare "$work\before.json" "$work\after.json"
$lost = $LASTEXITCODE
# Removing Podbye without anyone to ask must keep the data.
Start-Process "$app\unins000.exe" "/VERYSILENT /SUPPRESSMSGBOXES" -Wait
Start-Sleep 3
$kept = Test-Path "$env:APPDATA\Podbye\config.json"
Write-Output "an unattended uninstall keeps the data: $kept"
if ($lost -or $different.Count -or $left.Count -or -not $kept) { exit 1 }
