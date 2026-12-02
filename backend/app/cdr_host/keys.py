"""Keys and passwords of the CDR sidecars, all derived from one master secret (app/cdr/provisioning/common.py does the same)."""

import hashlib
import hmac

from app.core.config import Settings

# The labels are part of the contract with app/cdr/provisioning: change them there too.
LABEL_D1_JWT = "d1-jwt"
LABEL_INTERNAL = "internal"

# Fixed by the D1 API (it was built with these values; its tokens are checked against them).
D1_JWT_ISSUER = "cdr-it-session"
D1_JWT_AUDIENCE = "cdr-import-it"


def master_secret(settings: Settings) -> str:
    """CDR_SECRET, or one derived from JWT_SECRET so that nothing new has to be configured."""
    if settings.cdr_secret is not None:
        return settings.cdr_secret.get_secret_value()
    return hmac.new(settings.jwt_secret.get_secret_value().encode(), b"cdr-master-secret", hashlib.sha256).hexdigest()


def derive(settings: Settings, label: str) -> str:
    return hmac.new(master_secret(settings).encode(), label.encode(), hashlib.sha256).hexdigest()
