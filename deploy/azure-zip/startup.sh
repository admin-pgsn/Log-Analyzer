#!/bin/sh
# Startup command of the Azure App Service (Linux, Python 3.12) for the zip deployment:  sh /home/site/wwwroot/startup.sh
# The zip holds everything (code, built web pages, installed Python packages, search model): Azure builds nothing.
ROOT=/home/site/wwwroot
export PYTHONPATH="$ROOT/.python_packages/lib/site-packages:$ROOT/backend"
export KEEP_PYTHONPATH=1                      # the CDR set-up step runs as a child process that needs the packages too
export SERVE_WEB_UI=true                      # this one service serves the web pages and the API
export DATA_DIR="${DATA_DIR:-/home/data}"     # /home survives restarts and new deployments; the zip's folders do not
export MODEL_CACHE_DIR="$ROOT/models"
export HF_HUB_OFFLINE=1
export IPDR_FRONTEND_DIST="$ROOT/frontend/ipdr-dist"
export PYTHONUNBUFFERED=1
mkdir -p "$DATA_DIR"
cd "$ROOT/backend" || exit 1
PY=$(command -v python3 || command -v python)
$PY -m alembic upgrade head \
 && $PY -m scripts.db_schemas \
 && $PY -m alembic -c ipdr_alembic.ini upgrade head \
 && ($PY -m app.ipdr.admin ensure-embed-user || echo 'WARNING: could not prepare the IPDR embed account; IPDR Analysis will not open') \
 && exec $PY -m uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" --proxy-headers --forwarded-allow-ips='*'
