"""Subscriber identity verification interface.

The CDR data only proves that a number/IMEI appeared in records – it does not
identify a person. Verified subscriber identity (e.g. KYC/CAF records, case
person master) is owned outside Developer 2. Until a provider is integrated,
every number is reported as ``identity_status = "unverified"``.

To integrate, implement ``lookup`` (return ``{normalised_number: {...}}`` only
for numbers whose identity has been verified by the owning system) and
override ``get_identity_provider`` via ``app.dependency_overrides``.
"""

from typing import Any, Protocol


class IdentityProvider(Protocol):
    def lookup(self, case_id: str, numbers: list[str]) -> dict[str, dict[str, Any]]: ...


class NoIdentityProvider:
    def lookup(self, case_id: str, numbers: list[str]) -> dict[str, dict[str, Any]]:
        return {}


def get_identity_provider() -> IdentityProvider:
    return NoIdentityProvider()
