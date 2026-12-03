import re
from datetime import timedelta
from hashlib import sha256
from secrets import token_urlsafe

import bcrypt
from django.utils.timezone import now
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.exceptions import AuthenticationFailed

from .models import Token


PORTABLE_BCRYPT = re.compile(rb"\$2[by]\$12\$[./A-Za-z0-9]{53}")
# Fixed public bcrypt value for equivalent work when no user is found.
DUMMY_HASH = b"$2b$12$LQv3c1yqBWVHxkd0LHAkCOYz6TtxH2Xb5aTAq2sTpgozuPGjMXHKi"
BEARER = re.compile(rb"Bearer +([A-Za-z0-9_-]{42}[AEIMQUYcgkosw048])", re.IGNORECASE)


def hash_password(password):
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("ascii")


def verify_password(user, password):
    stored = user.password_hash.encode("utf-8") if user else DUMMY_HASH
    usable = PORTABLE_BCRYPT.fullmatch(stored) is not None
    try:
        matches = bcrypt.checkpw(password.encode("utf-8"), stored if usable else DUMMY_HASH)
    except ValueError:
        # A structurally matching stored value can still have an invalid salt.
        bcrypt.checkpw(password.encode("utf-8"), DUMMY_HASH)
        return False
    return user is not None and usable and matches


def issue_token(user):
    encoded = token_urlsafe(32)
    issued = now()
    token = Token.objects.create(
        user=user, digest=sha256(encoded.encode("ascii")).hexdigest(),
        issued_at=issued, expires_at=issued + timedelta(hours=24),
        created_at=issued, updated_at=issued,
    )
    return encoded, token


class BearerAuthentication(BaseAuthentication):
    def authenticate(self, request):
        header = get_authorization_header(request)
        if not header:
            return None
        match = BEARER.fullmatch(header)
        if match is None:
            raise AuthenticationFailed()
        digest = sha256(match[1]).hexdigest()
        token = (Token.objects.select_related("user").defer("user__password_hash")
                 .filter(digest=digest, expires_at__gt=now()).first())
        if token is None:
            raise AuthenticationFailed()
        return token.user, token

    def authenticate_header(self, request):
        return "Bearer"
