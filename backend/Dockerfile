# The backend API as a container image (Step 14.1).
# Built and started by:  docker compose --profile app up -d --build   (from the project root, which is also the build context)
FROM python:3.12.16-slim-trixie

# uv installs exactly the package versions recorded in uv.lock (PyTorch: the CPU-only build).
COPY --from=ghcr.io/astral-sh/uv:0.13.0 /uv /bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1

WORKDIR /srv/case-search/backend
# Packages first: this slow layer is reused as long as pyproject.toml and uv.lock don't change.
# The download cache is mounted only during the build, so it doesn't stay in the image (1.4 GB).
COPY backend/pyproject.toml backend/uv.lock backend/.python-version ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev
# CDR Analysis (import, search & analytics, location & reports) runs inside this application (app/cdr): its packages are in
# pyproject.toml, nothing extra is installed here.
COPY backend/ .
# The built screens live in the project's frontend folder, and at the same place in the image (the settings look in <project>/frontend):
# IPDR at /ipdr-ui (frontend/ipdr-dist) and the three CDR screens at /cdr-ui (frontend/cdr-dist).
COPY frontend/ipdr-dist/ /srv/case-search/frontend/ipdr-dist/
COPY frontend/cdr-dist/ /srv/case-search/frontend/cdr-dist/

# Run as an ordinary user, not root. backend/data (uploads, evidence, keys, downloads) and backend/models (the search model) are volumes:
# they are not part of the image (see Dockerfile.dockerignore) and are mounted at run time (docker-compose.yml).
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin app \
 && mkdir -p /srv/case-search/backend/data /srv/case-search/backend/models \
 && chown app /srv/case-search/backend/data /srv/case-search/backend/models
USER app

EXPOSE 8000
# Bring the database tables up to date (the application's, then IPDR's), make sure IPDR has the one account the main
# application opens it with (a new installation has none; does nothing when an account exists), then serve the API.
# --proxy-headers: the audit log records the user's address, not the web server's. Safe because only the web server
# can reach this port. scripts.db_schemas prepares IPDR's schema; CDR Analysis's schemas and services are prepared by the API itself at its start.
CMD ["sh", "-c", "alembic upgrade head && python -m scripts.db_schemas && python -m alembic -c ipdr_alembic.ini upgrade head && (python -m app.ipdr.admin ensure-embed-user || echo 'WARNING: could not prepare the IPDR embed account; IPDR Analysis will not open') && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips='*'"]
