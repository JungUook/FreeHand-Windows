# Install this checkout for the current Windows user. Do not switch to the unported package on PyPI.
[CmdletBinding()]
param([switch]$Desktop, [switch]$NoUpdateShell)
$ErrorActionPreference = 'Stop'

function Invoke-FreehandBuildStep {
    param([string]$Program, [string[]]$Arguments)
    $previous = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        & $Program @Arguments
        if ($LASTEXITCODE -ne 0) {
            throw "$Program failed with exit code $LASTEXITCODE."
        }
    } finally {
        $ErrorActionPreference = $previous
    }
}

function Get-FreehandToolBin {
    $previous = [Console]::OutputEncoding
    try {
        [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
        $bin = Invoke-FreehandBuildStep 'uv.exe' @('tool', 'dir', '--bin')
        if (-not $bin) { throw 'uv did not return a tool directory.' }
        return $bin
    } finally {
        [Console]::OutputEncoding = $previous
    }
}

foreach ($name in @('uv.exe', 'git.exe')) {
    if (-not (Get-Command $name -ErrorAction SilentlyContinue)) {
        throw "Install Git for Windows and uv before running this script. See docs/windows.ko.md."
    }
}

Push-Location -LiteralPath $PSScriptRoot
try {
    Invoke-FreehandBuildStep 'uv.exe' @('sync', '--locked', '--all-extras', '--python', '3.12')
    Invoke-FreehandBuildStep '.\.venv\Scripts\python.exe' @('-c',
        'from freehand.runtime.shellenv import shell_path; raise SystemExit(0 if shell_path() else 1)')
    Invoke-FreehandBuildStep 'uv.exe' @('tool', 'install', '--python', '3.12', '--editable', '.[copilot,vertex]')
    $bin = Get-FreehandToolBin
    Invoke-FreehandBuildStep (Join-Path $bin 'freehand.exe') @('--version')
    if (-not $NoUpdateShell) {
        Invoke-FreehandBuildStep 'uv.exe' @('tool', 'update-shell')
    }
    if ($Desktop) {
        Invoke-FreehandBuildStep 'npm.cmd' @('--prefix', 'desktop', 'ci', '--no-fund', '--no-audit')
        Invoke-FreehandBuildStep 'npm.cmd' @('--prefix', 'desktop', 'run', 'dist', '--',
            '--win', '--x64', '--publish', 'never')
    }
    if ($NoUpdateShell) {
        Write-Host "Installed freehand.exe in $bin without changing PATH."
    } else {
        Write-Host 'Open a new PowerShell window and run freehand login, then freehand or freehand web.'
    }
} finally {
    Pop-Location
}
