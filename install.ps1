param(
    [string]$Python,
    [switch]$InstallFFmpeg
)

$ErrorActionPreference = 'Stop'
$versionCheck = "import struct, sys; sys.exit(0 if sys.implementation.name == 'cpython' and (3, 10) <= sys.version_info[:2] <= (3, 14) and struct.calcsize('P') == 8 else 1)"

function Test-PythonRuntime([string]$Executable, [string[]]$Arguments) {
    # Windows PowerShell can surface native stderr as a terminating error during probes.
    $ErrorActionPreference = 'SilentlyContinue'
    if (-not (Get-Command $Executable -CommandType Application -ErrorAction SilentlyContinue)) { return $false }
    & $Executable @Arguments -c $versionCheck *> $null
    return ($LASTEXITCODE -eq 0)
}

Push-Location -LiteralPath $PSScriptRoot
try {
    $venvPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $venvPython)) {
        $pythonArgs = @()
        if (-not $Python) {
            $launcher = Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue
            if ($launcher) {
                foreach ($version in @('3.13', '3.14', '3.12', '3.11', '3.10')) {
                    if (Test-PythonRuntime $launcher.Source @("-$version")) {
                        $Python = $launcher.Source
                        $pythonArgs = @("-$version")
                        break
                    }
                }
            }
            if (-not $Python) {
                $pathPython = Get-Command python.exe -CommandType Application -ErrorAction SilentlyContinue
                if ($pathPython -and (Test-PythonRuntime $pathPython.Source @())) {
                    $Python = $pathPython.Source
                }
            }
            if (-not $Python) {
                throw 'No supported 64-bit Python runtime found. Use the Windows portable ZIP or install Python 3.13 x64 from python.org and rerun install.cmd.'
            }
        }
        if (-not (Test-PythonRuntime $Python $pythonArgs)) { throw '64-bit CPython 3.10-3.14 is required.' }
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
    Write-Host 'Ready. Activate .venv in your terminal, then run: python -m acq'
} finally {
    Pop-Location
}
