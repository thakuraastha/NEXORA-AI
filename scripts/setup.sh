#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
"${PYTHON:-python3.13}" -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
if [ ! -f .env ]; then
  cp .env.example .env
  .venv/bin/python -c 'from pathlib import Path; import secrets; p=Path(".env"); p.write_text(p.read_text().replace("ADMIN_TOKEN=", "ADMIN_TOKEN="+secrets.token_urlsafe(32),1))'
  chmod 600 .env
fi
.venv/bin/python -c 'from backend.core.database import initialize; initialize()'
printf '%s\n' 'Run .venv/bin/uvicorn backend.main:app --host 127.0.0.1 in one terminal.' 'Run .venv/bin/streamlit run frontend/app.py in another.'
