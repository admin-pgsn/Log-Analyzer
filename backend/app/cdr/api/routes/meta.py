"""Caller identity and import options for frontend integration."""

from fastapi import APIRouter
from pydantic import BaseModel

from app.cdr.core.config import get_settings
from app.cdr.services.msisdn_dispatch import supported_rule_versions
from app.cdr.models.cdr_record import CONTRACT_FIELDS
from app.cdr.parsers.asn1_profiles import list_profiles
from app.cdr.services.mapping_service import MAPPABLE_FIELDS
from app.cdr.models.enums import ErrorSeverity, ImportBatchStatus, SourceFileStatus
from app.cdr.security.auth import CurrentPrincipal

router = APIRouter(tags=["meta"], responses={401: {"description": "Missing or invalid token"}})


class MeResponse(BaseModel):
    subject: str
    authenticated: bool
    all_cases: bool
    case_ids: list[str]
    roles: list[str]


class ImportOptionsResponse(BaseModel):
    allowed_file_extensions: list[str]
    max_upload_size_mb: int
    max_files_per_upload: int
    contract_fields: list[str]
    duplicate_record_action: str
    import_statuses: list[str]
    file_statuses: list[str]
    error_severities: list[str]
    process_options: dict[str, str]
    operators: list[str] = []
    format_overrides: list[str] = []
    date_range_modes: list[str] = []
    mappable_fields: list[str] = []
    call_directions: list[str] = []
    service_types: list[str] = []
    asn1_profiles: list[dict] = []  # team-supplied decoding profiles (ASN1_PROFILE_DIR)
    required_fields: list[str] = []  # REQUIRED_CDR_FIELDS (shared contract)
    # Deployment profile (India migration): the rule used for NEW canonical numbers and the source
    # time zone PROPOSED in the wizard. Preselection only: it is never applied unconfirmed.
    msisdn_rule: str = "np-msisdn.v1"
    supported_msisdn_rules: list[str] = []
    default_source_timezone: str = "Asia/Kathmandu"


@router.get("/auth/me", response_model=MeResponse, summary="The authenticated caller")
def me(principal: CurrentPrincipal) -> MeResponse:
    return MeResponse(subject=principal.subject, authenticated=principal.authenticated,
                      all_cases=principal.all_cases, case_ids=sorted(principal.case_ids),
                      roles=sorted(principal.roles))


@router.get("/meta/import-options", response_model=ImportOptionsResponse,
            summary="Upload limits, contract fields and enumerations for the frontend")
def import_options(principal: CurrentPrincipal) -> ImportOptionsResponse:
    settings = get_settings()
    return ImportOptionsResponse(
        allowed_file_extensions=sorted(settings.allowed_extensions),
        max_upload_size_mb=settings.max_upload_size_mb,
        max_files_per_upload=settings.max_files_per_upload,
        contract_fields=list(CONTRACT_FIELDS),
        duplicate_record_action=settings.duplicate_record_action,
        import_statuses=[s.value for s in ImportBatchStatus],
        file_statuses=[s.value for s in SourceFileStatus],
        error_severities=[s.value for s in ErrorSeverity],
        operators=settings.operators,
        format_overrides=["auto", *sorted(settings.allowed_extensions)],
        date_range_modes=["flag", "exclude"],
        mappable_fields=list(MAPPABLE_FIELDS),
        call_directions=["incoming", "outgoing"],
        service_types=["voice", "sms", "data"],
        asn1_profiles=list_profiles(settings.asn1_profile_dir),
        required_fields=list(settings.required_fields),
        msisdn_rule=settings.cdr_active_msisdn_rule,
        supported_msisdn_rules=list(supported_rule_versions()),
        default_source_timezone=settings.default_source_timezone,
        process_options={
            "field_mapping": "object {target: source column | null}; null = unmapped; others map by name",
            "source_timezone": ("IANA zone for timestamps without offset, e.g. Asia/Kolkata; "
                                "applied only with source_timezone_confirmed=true (no default)"),
            "source_timezone_confirmed": ("true = the analyst confirmed source_timezone; a file "
                                          "with a naive timestamp and no confirmed zone fails "
                                          "with SOURCE_TIMEZONE_REQUIRED"),
            "date_from / date_to": "inclusive dates, compared with the timestamp as written",
            "date_range_mode": "flag (keep + warn) or exclude (reject row with TIMESTAMP_OUT_OF_RANGE)",
            "csv_delimiter": "single character, default ','",
            "encoding": "text encoding, default UTF-8 / BOM detection",
            "sheet_name": "Excel worksheet, default first",
            "asn1_profile": "ASN.1 decoding profile (required for asn1 files)",
        },
    )
