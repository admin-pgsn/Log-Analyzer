"""FastAPI application entry point.

Run locally (from the backend folder):
    uv run uvicorn app.main:app --reload --port 8000
"""

import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from app.api.audit import router as audit_router
from app.api.auth import router as auth_router
from app.api.cases import router as cases_router
from app.api.health import router as health_router
from app.api.search import router as search_router
from app.api.uploads import router as uploads_router
from app.casemgmt.api import router as case_management_router
from app.casemgmt.errors import CaseManagementError
from app.casemgmt.chat_api import router as chat_router
from app.casemgmt.collab_api import router as collaboration_router
from app.casemgmt.evidence_api import router as evidence_router
from app.casemgmt.intelligence.api import router as intelligence_router
from app.casemgmt.governance.api import router as governance_router
from app.casemgmt.integrations.api import router as integrations_router
from app.casemgmt.workspace_api import router as workspace_router
from app.casemgmt.dashboards_api import router as dashboards_router
from app.casemgmt.people_api import router as people_router
from app.cdr.main import create_analytics_app, create_import_app, create_location_app, prepare as prepare_cdr, shutdown as shutdown_cdr
from app.api.cdr_session import router as cdr_session_router
from app.api.cdr_ui import router as cdr_ui_router
from app.api.ipdr_proxy import router as ipdr_proxy_router
from app.api.web_ui import router as web_ui_router
from app.cdr_host.provisioner import CdrProvisioner
from app.core.config import get_settings
from app.core.headers import ApiResponseHeaders, RequestSizeLimit
from app.embeddings.model import get_embedder
from app.ipdr.main import create_app as create_ipdr_app


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    if settings.preload_models:
        # In the background, so the API starts answering (e.g. keyword search) immediately.
        threading.Thread(target=get_embedder, name="preload-embedder", daemon=True).start()
    prepare_cdr()  # CDR Analysis' own folders (a mounted application's start-up does not run)
    provisioner = None
    if settings.cdr_autostart:
        # CDR Analysis runs inside this application (app/cdr); this prepares its roles, schemas and migrations, in the background.
        provisioner = CdrProvisioner(settings)
        app.state.cdr_provisioner = provisioner
        provisioner.start()
    try:
        yield
    finally:
        shutdown_cdr()
        if provisioner is not None:
            provisioner.stop()


async def case_management_error(_request: Request, exc: CaseManagementError) -> JSONResponse:
    """404 / 403 / 409 / 422 from the Case Management module. `exists` is for the audit log only."""
    body = {"detail": str(exc), **{key: value for key, value in exc.extra.items() if key != "exists"}}
    return JSONResponse(status_code=exc.status, content=jsonable_encoder(body))


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        lifespan=lifespan,
        # The interactive docs list every endpoint: only offered in development.
        docs_url="/docs" if settings.show_api_docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.show_api_docs else None,
    )
    app.add_middleware(ApiResponseHeaders)
    if settings.serve_web_ui:
        app.add_middleware(RequestSizeLimit)
    # All API routes live under /api so the frontend can proxy them in one place.
    # /api/health and /api/auth/token are the only routes that work without logging in.
    app.include_router(health_router, prefix="/api")
    app.include_router(auth_router, prefix="/api")
    app.include_router(audit_router, prefix="/api")
    app.include_router(cases_router, prefix="/api")
    app.include_router(search_router, prefix="/api")
    app.include_router(uploads_router, prefix="/api")
    # Case Management (docs/case-management/): everything under /api/v1.
    app.add_exception_handler(CaseManagementError, case_management_error)
    # Evidence and collaboration routes first: the module's main router ends with catch-alls that refuse deletions (405).
    app.include_router(evidence_router, prefix="/api")
    app.include_router(collaboration_router, prefix="/api")
    app.include_router(chat_router, prefix="/api")
    app.include_router(workspace_router, prefix="/api")
    app.include_router(people_router, prefix="/api")
    app.include_router(dashboards_router, prefix="/api")
    app.include_router(intelligence_router, prefix="/api")
    app.include_router(integrations_router, prefix="/api")
    app.include_router(governance_router, prefix="/api")
    # CDR Analysis: session first (it owns /api/cdr/session, /shell/*, /status), then the proxy, whose last routes catch /api/cdr/{d3|towers|evidence}...
    app.include_router(cdr_session_router, prefix="/api")
    # CDR import (D1), search & analytics (D2) and location & reports (D3) run inside this process (app/cdr), behind the CDR session checks. Mounted BEFORE the
    # proxy, whose catch-all routes would otherwise answer /api/cdr/proxy/d1/... The URLs are the ones the screens already call.
    app.mount("/api/cdr/proxy/d1", create_import_app())
    app.mount("/api/cdr/proxy/d2", create_analytics_app())
    # Location & reports (D3): cases/<case>/..., d3/..., towers/..., evidence/... Mounted last of the /api/cdr routes: a mount takes
    # every path below it, so the session routes above and the two mounts above must match first.
    app.mount("/api/cdr", create_location_app())
    app.include_router(ipdr_proxy_router, prefix="/api")
    app.include_router(case_management_router, prefix="/api")
    # Mount the IPDR module as a sub-app at /ipdr-ui.
    # Starlette strips the mount prefix before dispatching, so IPDR's own routers
    # (all prefixed /api/v1) and its StaticFiles mount (/) see their original paths.
    app.mount("/ipdr-ui", create_ipdr_app())
    # The CDR Analysis screens (built web apps) at /cdr-ui; their data comes through /api/cdr/*.
    app.include_router(cdr_ui_router)
    if settings.serve_web_ui:
        # One service: the pages come from here. Declared LAST: its catch-all must not shadow any route or mount above.
        app.include_router(web_ui_router)
    return app


app = create_app()
