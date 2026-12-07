param(
    [string]$BasePython = ""
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$venvPath = Join-Path $projectRoot ".venv"
$venvPython = Join-Path $venvPath "Scripts\python.exe"

if (-not $BasePython) {
    $thonnyPython = "C:\Program Files\Thonny\python.exe"
    if (Test-Path -LiteralPath $thonnyPython) {
        $BasePython = $thonnyPython
    } elseif (Get-Command py -ErrorAction SilentlyContinue) {
        $BasePython = "py"
    } else {
        throw "Install Python 3.14 x64 or Thonny, then pass its python.exe with -BasePython."
    }
}

if (-not (Test-Path -LiteralPath $venvPython)) {
    if ($BasePython -eq "py") {
        & py -3 -m venv $venvPath
    } else {
        & $BasePython -m venv $venvPath
    }
    if ($LASTEXITCODE -ne 0) { throw "Could not create the build virtual environment." }
}

Push-Location $projectRoot
try {
    & $venvPython -m pip install -r requirements.txt -r requirements-build.txt
    if ($LASTEXITCODE -ne 0) { throw "Could not install application and build dependencies." }

    & $venvPython -m PyInstaller --noconfirm --clean --onefile --windowed `
        --name "RP2040-Zero-QC" `
        --add-data ((Join-Path $projectRoot "desktop\rp2040_qc_burnin.py") + ";.") `
        --collect-all serial `
        --collect-submodules serial.tools `
        --distpath (Join-Path $projectRoot "build\dist") `
        --workpath (Join-Path $projectRoot "build\work") `
        --specpath (Join-Path $projectRoot "build\spec") `
        (Join-Path $projectRoot "desktop\rp2040_qc_ui.py")
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed." }

    $exePath = Join-Path $projectRoot "build\dist\RP2040-Zero-QC.exe"
    if (-not (Test-Path -LiteralPath $exePath)) { throw "Build finished without the expected executable." }
    Get-Item -LiteralPath $exePath | Select-Object FullName, Length, LastWriteTime
} finally {
    Pop-Location
}
