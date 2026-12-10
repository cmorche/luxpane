# Build a standalone single-file Windows executable (LuxPane.exe)
# Run from the repository root or windows/ folder in PowerShell:
#   pip install -r windows\requirements.txt pyinstaller
#   .\windows\build_exe.ps1

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot

pyinstaller `
    --noconfirm `
    --onefile `
    --windowed `
    --name LuxPane `
    --paths "$RepoRoot" `
    --paths "$PSScriptRoot" `
    "$PSScriptRoot\luxpane_win.py"

Write-Host "Built standalone executable: dist\LuxPane.exe"
