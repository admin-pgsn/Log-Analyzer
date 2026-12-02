"""Resource resolvers: protected resources built from STORED data (Step 7, Stage 7.4).

The case of an object is always read from the stored record (``d3_file_object.case_id``),
never from the request. Unknown ids, malformed ids, and objects of a purpose the route does
not serve all produce the same 404 (no existence oracle).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable

from fastapi import Request

from app.cdr.api.errors import ApiError, ErrorCode
from app.cdr.models.file_object import FilePurpose
from app.cdr.security.context import ResourceRef, ResourceType
from app.cdr.storage.errors import FileNotFoundInStore
from app.cdr.storage.file_store import FileStore, StoredFile

MSG_NOT_FOUND = "The requested resource was not found."

RESOURCE_TYPE_FOR_PURPOSE: dict[str, ResourceType] = {
    FilePurpose.REPORT.value: ResourceType.REPORT,
    FilePurpose.TOWER_SOURCE.value: ResourceType.FILE,
}


def not_found() -> ApiError:
    return ApiError(404, ErrorCode.NOT_FOUND, MSG_NOT_FOUND)


def parse_file_id(raw: object) -> uuid.UUID:
    try:
        return uuid.UUID(str(raw))
    except (ValueError, TypeError):
        raise not_found() from None


def stored_file(store: FileStore, file_id: uuid.UUID) -> StoredFile:
    try:
        return store.get(file_id)
    except FileNotFoundInStore:
        raise not_found() from None


def file_resource(info: StoredFile) -> ResourceRef:
    """ResourceRef for a stored file; the case comes from the stored row."""
    return ResourceRef(RESOURCE_TYPE_FOR_PURPOSE[info.purpose], str(info.file_id), info.case_id)


def file_resource_from_path(
    store_provider: Callable[[Request], FileStore],
    *,
    param: str = "file_id",
    purposes: Iterable[FilePurpose],
) -> Callable[[Request], ResourceRef]:
    """Resolver for ``protect(resource=...)``: path id -> stored file -> ResourceRef."""
    allowed = {FilePurpose(p).value for p in purposes}

    def resolve(request: Request) -> ResourceRef:
        info = stored_file(store_provider(request), parse_file_id(request.path_params.get(param)))
        if info.purpose not in allowed:
            raise not_found()
        return file_resource(info)

    return resolve
