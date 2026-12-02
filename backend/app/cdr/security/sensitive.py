"""Sensitive CDR / subscriber identifiers in API responses (Step 7, Stage 7.6).

``MaskedIdentifier`` wraps a phone number (MSISDN), IMEI or IMSI that BELONGS TO A CASE.
It serialises **masked by default** (e.g. ``98XXXXX123``). It serialises the full value only
when the current request's SecurityContext holds an ALLOW decision for
``cdr.d3.identifier.unmask`` on exactly that case, and that decision carries no
``mask_identifiers`` obligation. Unmask decisions are audited (``identifier.unmasked``)
before the handler runs (see ``app.cdr.security.dependencies.enforce``).

The original evidence is never modified: masking only affects how a value is rendered.
``repr``/``str`` are always masked, so identifiers do not leak into logs or error messages.
Display masking is not pseudonymisation; use ``app.cdr.security.pseudonymisation`` for
linkable tokens.
"""

from __future__ import annotations

from typing import Any

from pydantic import GetCoreSchemaHandler, GetJsonSchemaHandler
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import core_schema

from app.cdr.security.dependencies import current_security_context
from app.cdr.security.masking import mask_identifier
from app.cdr.security.operations import ProtectedOperation
from app.cdr.security.pseudonymisation import IdentifierType

MASK_OBLIGATION = "mask_identifiers"
IDENTIFIER_FIELD_NAMES = frozenset(
    {"msisdn", "imei", "imsi", "phone", "phone_number", "a_party", "b_party", "counterpart"}
)


class MaskedIdentifier:
    __slots__ = ("_case_id", "_kind", "_value")

    def __init__(self, kind: IdentifierType, value: str, *, case_id: str | None) -> None:
        if not isinstance(value, str):
            raise TypeError("identifier value must be a string")
        self._kind = IdentifierType(kind)
        self._value = value
        self._case_id = case_id

    @property
    def kind(self) -> IdentifierType:
        return self._kind

    @property
    def case_id(self) -> str | None:
        return self._case_id

    def masked(self) -> str:
        return mask_identifier(self._value)

    def reveal_allowed(self) -> bool:
        ctx = current_security_context()
        if ctx is None or self._case_id is None:
            return False
        op = ProtectedOperation.IDENTIFIER_UNMASK
        return ctx.allowed(op, self._case_id) and MASK_OBLIGATION not in ctx.obligations_for(
            op, self._case_id
        )

    def rendered(self) -> str:
        return self._value if self.reveal_allowed() else self.masked()

    def __repr__(self) -> str:
        return f"MaskedIdentifier({self._kind.value}, {self.masked()})"

    __str__ = __repr__

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, MaskedIdentifier)
            and other._kind is self._kind
            and other._value == self._value
            and other._case_id == self._case_id
        )

    def __hash__(self) -> int:
        return hash((self._kind, self._value, self._case_id))

    # ------------------------------------------------------------------ pydantic support
    @classmethod
    def __get_pydantic_core_schema__(
        cls, _source: Any, _handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        return core_schema.is_instance_schema(
            cls,
            serialization=core_schema.plain_serializer_function_ser_schema(
                lambda value: value.rendered(), return_schema=core_schema.str_schema()
            ),
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, _schema: core_schema.CoreSchema, _handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return {"type": "string", "description": "Identifier, masked unless unmasking is allowed"}
