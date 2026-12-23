param(
    [string]$Python,
    [switch]$InstallFFmpeg
)

$ErrorActionPreference = 'Stop'
$versionCheck = "import struct, sys; sys.exit(0 if sys.implementation.name == 'cpython' and (3, 10) <= sys.version_info[:2] <= (3, 14) and struct.calcsize('P') == 8 else 1)"

Push-Location -LiteralPath $PSScriptRoot
try {
    $venvPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $venvPython)) {
        $pythonArgs = @()
        if (-not $Python) {
            if (Get-Command py -ErrorAction SilentlyContinue) {
                $Python = 'py'
                foreach ($version in @('3.13', '3.14', '3.12', '3.11', '3.10')) {
                    $candidate = & py "-$version" -c 'import sys; print(sys.executable)' 2>$null
                    if ($LASTEXITCODE -eq 0 -and $candidate) {
                        $pythonArgs = @("-$version")
                        break
                    }
                }
            } elseif (Get-Command python -ErrorAction SilentlyContinue) {
                $Python = 'python'
            } else {
                throw 'Install 64-bit Python 3.13 from https://www.python.org/downloads/windows/ first.'
            }
        }
        & $Python @pythonArgs -c $versionCheck
        if ($LASTEXITCODE -ne 0) { throw '64-bit CPython 3.10-3.14 is required.' }
        & $Python @pythonArgs -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw 'Could not create .venv.' }
    }
    & $venvPython -c $versionCheck
    if ($LASTEXITCODE -ne 0) { throw 'The existing .venv needs 64-bit CPython 3.10-3.14.' }
    & $venvPython -m pip --disable-pip-version-check install --only-binary=:all: -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
    & $venvPython -m pip check
    if ($LASTEXITCODE -ne 0) { throw 'Dependency check failed.' }

    if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
        if ($InstallFFmpeg) {
            if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
                throw 'WinGet is unavailable. Install FFmpeg and add its bin folder to PATH.'
            }
            & winget install --id Gyan.FFmpeg --exact --source winget --accept-package-agreements --accept-source-agreements
            if ($LASTEXITCODE -ne 0) { throw 'FFmpeg installation failed.' }
            Write-Host 'Open a new terminal so PATH includes FFmpeg.'
        } else {
            Write-Host 'FFmpeg is needed for AT600P. Rerun with -InstallFFmpeg to install it.'
        }
    }
    Write-Host 'Ready. Start the mock GUI with: .\.venv\Scripts\python.exe -m acq --mock --output .\WinterP1_mock'
} finally {
    Pop-Location
}
