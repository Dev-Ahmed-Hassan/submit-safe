#!/usr/bin/env bash
set -euo pipefail

# SubmitSafe cross-platform installer for Linux (Arch/Ubuntu/Fedora) and macOS.
# Respects PEP 668 (never runs bare system `pip install`).

echo "==> Installing SubmitSafe..."

if command -v uv >/dev/null 2>&1; then
    echo "Using uv tool install..."
    uv tool install --force .
    echo "Installed! Run 'submitsafe init' or 'submitsafe doctor'."
    exit 0
fi

if command -v pipx >/dev/null 2>&1; then
    echo "Using pipx install..."
    pipx install --force .
    echo "Installed! Run 'submitsafe init' or 'submitsafe doctor'."
    exit 0
fi

echo "Neither uv nor pipx found — creating isolated local .venv..."
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/pip install -e .
echo ""
echo "Installed inside ./.venv!"
echo "Activate with: source .venv/bin/activate"
echo "Then run:      submitsafe init"
