param([string]$PythonPath, [switch]$Transcription)
$ErrorActionPreference = 'Stop'
if (-not $PythonPath) {
    $PythonPath = (Get-Command python.exe -ErrorAction Stop).Source
}
& $PythonPath -c "import struct,sys,tkinter; assert sys.version_info[:2] == (3,12) and struct.calcsize('P') == 8, 'Use 64-bit CPython 3.12 with Tk'"
if ($LASTEXITCODE -ne 0) { throw 'Install 64-bit Python 3.12 with tkinter or specify -PythonPath.' }
$envPath = Join-Path $PSScriptRoot '.venv'
& $PythonPath -m venv $envPath
if ($LASTEXITCODE -ne 0) { throw 'Could not create the project environment.' }
$requirements = if ($Transcription) { 'requirements-transcription.txt' } else { 'requirements.txt' }
& (Join-Path $envPath 'Scripts\python.exe') -m pip install -r (Join-Path $PSScriptRoot $requirements)
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
Write-Host 'Ready. Open Start.cmd. Model weights can be copied from the portable release.'
