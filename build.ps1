# Builds Net Merger, installs it for the current user and adds shortcuts.
$ErrorActionPreference = 'Stop'
$src = $PSScriptRoot
$build = "$env:LOCALAPPDATA\NetMerger-build"
$programs = "$env:LOCALAPPDATA\Programs"
$exe = "$programs\NetMerger\NetMerger.exe"

if (-not (Test-Path "$build\Scripts\python.exe")) { py -3 -m venv $build }
& "$build\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r "$src\requirements.txt" pyinstaller
if ($LASTEXITCODE) { throw 'Could not install the build tools.' }

if (Get-Process NetMerger -ErrorAction SilentlyContinue) {
    Stop-Process -Name NetMerger -Force
    Start-Sleep 1
    Start-Process $exe -ArgumentList '--restore' -Wait
}

Push-Location $src
$ErrorActionPreference = 'Continue'
& "$build\Scripts\pyinstaller.exe" --noconfirm --clean --log-level ERROR --windowed --name NetMerger --icon "$src\icon.ico" --distpath $programs --workpath "$build\work" --specpath $build "$src\app.py"
$failed = $LASTEXITCODE
$ErrorActionPreference = 'Stop'
Pop-Location
if ($failed) { throw 'Build failed.' }

$shell = New-Object -ComObject WScript.Shell
foreach ($folder in [Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs')) {
    $link = $shell.CreateShortcut("$folder\Net Merger.lnk")
    $link.TargetPath = $exe
    $link.WorkingDirectory = "$programs\NetMerger"
    $link.IconLocation = $exe
    $link.Save()
}
Write-Output "Installed: $exe"
