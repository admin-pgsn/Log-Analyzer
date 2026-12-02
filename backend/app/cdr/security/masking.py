"""Display masking of identifiers (plan v2.1, section 3).

Display masking hides most digits for low-privilege views (Viewer role, masked reports),
for example ``9800000123`` -> ``98XXXXX123``. It is NOT a security control on its own:
the visible digits still leak some information and masked values must never be used to
link records. Use pseudonymisation (``app.cdr.security.pseudonymisation``) for linkable tokens.
"""

from __future__ import annotations

import re

_FORMATTING = re.compile(r"[\s\-.()/+]")
MIN_HIDDEN_DIGITS = 4


def mask_identifier(
    value: str, visible_prefix: int = 2, visible_suffix: int = 3, mask_char: str = "X"
) -> str:
    """Mask all but a few leading/trailing characters.

    Short values reveal less: if fewer than MIN_HIDDEN_DIGITS characters would be hidden,
    only the last 2 characters are shown (or nothing, for values of 4 characters or less).
    """
    cleaned = _FORMATTING.sub("", value.strip())
    length = len(cleaned)
    if length == 0:
        return ""
    if length - visible_prefix - visible_suffix >= MIN_HIDDEN_DIGITS:
        prefix = cleaned[:visible_prefix]
        suffix = cleaned[length - visible_suffix :] if visible_suffix else ""
        return prefix + mask_char * (length - visible_prefix - visible_suffix) + suffix
    if length > MIN_HIDDEN_DIGITS:
        return mask_char * (length - 2) + cleaned[-2:]
    return mask_char * length
