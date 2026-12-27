# SubmitSafe installer for Windows (PowerShell)
$ErrorActionPreference = "Stop"

Write-Host "==> Installing SubmitSafe..." -ForegroundColor Cyan

if (Get-Command uv -ErrorAction SilentlyContinue) {
    Write-Host "Using uv tool install..."
    uv tool install --force .
    Write-Host "Installed! Run 'submitsafe init' or 'submitsafe doctor'." -ForegroundColor Green
    exit 0
}

if (Get-Command pipx -ErrorAction SilentlyContinue) {
    Write-Host "Using pipx install..."
    pipx install --force .
    Write-Host "Installed! Run 'submitsafe init' or 'submitsafe doctor'." -ForegroundColor Green
    exit 0
}

Write-Host "Creating isolated local .venv..."
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\pip.exe install -e .
Write-Host ""
Write-Host "Installed inside .\.venv!" -ForegroundColor Green
Write-Host "Activate with: .\.venv\Scripts\Activate.ps1"
Write-Host "Then run:      submitsafe init"
