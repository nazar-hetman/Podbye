# Real cleanups on small test disks, one per file system.
#
#   pwsh tools/qualify_volumes.ps1 [-Python path] [-Out folder] [-FileSystems NTFS,exFAT,...]
#
# Creates an expandable VHDX per file system in a new temporary folder, formats
# it with the label PODBYETEST, runs tools/qualify_volume.py on it, and removes
# the disks. Needs administrator rights, for creating and attaching the disks.
param(
    [string]$Python = "python",
    [string]$Out = "qualification",
    [string[]]$FileSystems = @("NTFS", "exFAT", "FAT32", "FAT", "ReFS")
)
$ErrorActionPreference = "Stop"
trap { Write-Output "FAILED: $_ at line $($_.InvocationInfo.ScriptLineNumber)"; exit 1 }
$sizes = @{ NTFS = 2048; exFAT = 2048; FAT32 = 2048; FAT = 1024; ReFS = 5120 }

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { throw "Creating test disks needs administrator rights." }

New-Item -ItemType Directory -Force $Out | Out-Null
$work = Join-Path ([IO.Path]::GetTempPath()) ("podbye-disks-" + [guid]::NewGuid().ToString("N").Substring(0, 8))
New-Item -ItemType Directory $work | Out-Null

function Invoke-Diskpart([string[]]$Lines) {
    $file = Join-Path $work "diskpart.txt"
    Set-Content $file $Lines -Encoding ascii
    $text = (diskpart /s $file) -join "`n"
    [pscustomobject]@{ Ok = ($LASTEXITCODE -eq 0); Text = $text }
}

$failed = 0
try {
    foreach ($fs in $FileSystems) {
        $disk = Join-Path $work "$fs.vhdx"
        $used = (Get-PSDrive -PSProvider FileSystem).Name
        $letter = [char[]]"RSTUVWXYQPONML" | Where-Object { "$_" -notin $used } | Select-Object -First 1
        # Every command names the new file first, so none can reach another disk.
        $made = Invoke-Diskpart @(
            "create vdisk file=`"$disk`" maximum=$($sizes[$fs]) type=expandable",
            "select vdisk file=`"$disk`"", "attach vdisk", "convert gpt", "create partition primary",
            "assign letter=$letter")
        $problem = if ($made.Ok) { "" } else { $made.Text }
        if (-not $problem) {
            try {
                Format-Volume -DriveLetter $letter -FileSystem $fs -NewFileSystemLabel PODBYETEST -Confirm:$false | Out-Null
            }
            catch { $problem = $_.Exception.Message }
        }
        if ($problem) {
            Write-Output "`n=== ${fs}: this Windows could not make the disk`n$problem"
            @{ filesystem = $fs; error = "not made: $problem"; checks = @() } |
                ConvertTo-Json | Set-Content (Join-Path $Out "$fs.json") -Encoding utf8
            continue
        }
        Write-Output "`n=== $fs on ${letter}:"
        & $Python (Join-Path $PSScriptRoot "qualify_volume.py") "${letter}:\" $fs --json (Join-Path $Out "$fs.json")
        if ($LASTEXITCODE) { $failed++ }
    }
}
finally {
    foreach ($disk in Get-ChildItem $work -Filter *.vhdx) {
        Invoke-Diskpart @("select vdisk file=`"$($disk.FullName)`"", "detach vdisk") | Out-Null
        Remove-Item $disk.FullName -Force
    }
    Remove-Item $work -Recurse -Force
    Write-Output "`nAll test disks removed."
}
exit $failed
