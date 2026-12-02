"""Deny-by-default route guard (Step 7, Stage 7.3).

Every route must be either on the public allow-list or protected with
``app.cdr.security.dependencies.protect``; export operations must also carry the export tag
(``protect(..., export=True)``, Stage 7.5). ``assert_routes_classified`` runs in
``create_app()`` and again at application start-up (lifespan), so a route added later
without a declaration stops the application from starting.
"""

from __future__ import annotations

from collections.abc import Iterator

from fastapi import FastAPI
from fastapi.routing import APIRoute
from starlette.routing import Route

from app.cdr.core.location_config import Settings
from app.cdr.security.dependencies import (
    EXPORT_MARKER,
    EXPORT_OPERATIONS,
    OPERATION_MARKER,
    SECURITY_MARKER,
)


class RouteSecurityError(RuntimeError):
    pass


def _protections(route: APIRoute) -> list[object]:
    """All ``protect`` dependency callables declared on the route (searched recursively)."""
    found: list[object] = []
    stack = list(route.dependant.dependencies)
    while stack:
        dep = stack.pop()
        if getattr(dep.call, SECURITY_MARKER, None) == "protected":
            found.append(dep.call)
        stack.extend(dep.dependencies)
    return found


def _export_untagged(route: APIRoute) -> bool:
    """True if an export operation is protected without the mandatory export tag."""
    return any(
        getattr(call, OPERATION_MARKER, None) in EXPORT_OPERATIONS
        and getattr(call, EXPORT_MARKER, None) is not True
        for call in _protections(route)
    )


def public_routes(settings: Settings) -> set[tuple[str, str]]:
    """Explicit public allow-list: (method, path). Health only (no case data)."""
    health = f"{settings.api_prefix}/d3/health"
    return {("GET", health), ("HEAD", health)}


def _is_protected(route: APIRoute) -> bool:
    """``protect`` must be declared on the route itself (router-level dependencies of an
    ``include_router`` call are not counted, so such a route is refused - fail closed)."""
    return bool(_protections(route))


def _iter_routes(routes: list) -> Iterator[tuple[str, object]]:
    """Yield (full path, route) for every route, including routes of included routers.

    FastAPI >= 0.16x keeps included routers as ``_IncludedRouter`` entries; their effective
    routes are read through ``effective_route_contexts()``. Anything that cannot be
    inspected is yielded as-is and therefore reported as unclassified (fail closed).
    """
    for route in routes:
        contexts = getattr(route, "effective_route_contexts", None)
        if callable(contexts) and not isinstance(route, APIRoute):
            for ctx in contexts():
                yield getattr(ctx, "path", "?"), getattr(ctx, "original_route", None)
        else:
            yield getattr(route, "path", "?"), route


def unclassified_routes(app: FastAPI, settings: Settings) -> list[str]:
    allowed_public = public_routes(settings)
    problems: list[str] = []
    for path, route in _iter_routes(list(app.routes)):
        if isinstance(route, APIRoute):
            methods = route.methods or set()
            if all((m, path) in allowed_public for m in methods):
                continue
            if not _is_protected(route):
                problems.append(f"{','.join(sorted(methods))} {path}")
            elif _export_untagged(route):
                problems.append(f"{','.join(sorted(methods))} {path} (export route not tagged)")
        elif isinstance(route, Route) and app.openapi_url and path == app.openapi_url:
            continue  # OpenAPI document (disabled in production, decision D-06)
        else:
            problems.append(f"{type(route).__name__} {path}")
    return problems


def assert_routes_classified(app: FastAPI, settings: Settings) -> None:
    problems = unclassified_routes(app, settings)
    if problems:
        raise RouteSecurityError(
            "Refusing to start: routes without a security declaration: " + "; ".join(problems)
        )
