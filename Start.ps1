$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
if (-not (Test-Path -LiteralPath $python)) {
    Write-Host 'For the source checkout, run Setup.ps1 first. For the portable edition, use the ZIP from Releases.'
    Read-Host 'Press Enter to close'
    exit 1
}
Start-Process -FilePath $python -ArgumentList '-X','utf8','-m','meeting_capture' -WorkingDirectory $PSScriptRoot -WindowStyle Hidden
