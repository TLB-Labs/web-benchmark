from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
import re
from secrets import token_urlsafe
from typing import Annotated

import bcrypt
from fastapi import Depends, Request
from sqlalchemy import delete
from sqlmodel import Session, select

from ..clock import utc_now
from ..db import Database
from ..models import Token
from ..problems import Problem
from ..wire import path_id
from . import repository as repo
from .schemas import Credentials, PermissionName


BEARER = re.compile(r"(?i:Bearer) ([A-Za-z0-9_-]{42}[AEIMQUYcgkosw048])", re.ASCII)
# Public, throwaway bcrypt value. Unknown emails perform the same bcrypt work.
DUMMY_HASH = b"$2b$12$W1U/qlsBOCEy7v2/4aeTu.rKBMcbmEfq0FXUI3kQygFO3HGriO2H6"


def digest(token: str) -> str:
    return sha256(token.encode("ascii")).hexdigest()


def authenticate(request: Request, db: Database) -> Token:
    headers = request.headers.getlist("authorization")
    match = BEARER.fullmatch(headers[0]) if len(headers) == 1 else None
    if match is None:
        raise Problem("unauthenticated")
    token = db.exec(
        select(Token).where(Token.digest == digest(match[1]), Token.expires_at > utc_now())
    ).one_or_none()
    if token is None:
        raise Problem("unauthenticated")
    return token


Authenticated = Annotated[Token, Depends(authenticate)]


def sign_in(db: Session, credentials: Credentials) -> tuple[str, Token]:
    user = repo.user_by_email(db, credentials.email)
    user_id = user.id if user else None
    encoded_hash = user.password_hash.encode("ascii") if user else DUMMY_HASH
    db.rollback()  # Release the database connection while bcrypt runs.
    valid = bcrypt.checkpw(credentials.password.get_secret_value().encode("utf-8"), encoded_hash)
    if user_id is None or not valid:
        raise Problem("invalid_credentials")
    raw = token_urlsafe(32)
    now = utc_now()
    token = Token(user_id=user_id, digest=digest(raw), issued_at=now, expires_at=now + timedelta(hours=24),
                  created_at=now, updated_at=now)
    db.add(token)
    db.commit()
    return raw, token


def revoke(db: Session, token: Token) -> None:
    result = db.execute(delete(Token).where(Token.id == token.id).returning(Token.id)).scalar_one_or_none()
    if result is None:
        raise Problem("unauthenticated")
    db.commit()


@dataclass(frozen=True)
class Access:
    organisation_id: int
    user_id: int
    membership_id: int
    permissions: frozenset[PermissionName]

    def require(self, permission: PermissionName) -> None:
        if permission not in self.permissions:
            raise Problem("forbidden")

    def require_grants(self, grants) -> None:
        if not self.permissions.issuperset(grants):
            raise Problem("forbidden")


def current_access(db: Session, organisation_id: int, user_id: int) -> Access:
    membership = repo.active_membership(db, organisation_id, user_id)
    if membership is None:
        raise Problem("not_found")
    return Access(organisation_id, user_id, membership.id,
                  frozenset(repo.grants(db, organisation_id, membership.role_id)))


def organisation_access(organisationId: str, db: Database, token: Authenticated) -> Access:
    return current_access(db, path_id(organisationId, "organisationId"), token.user_id)


OrganisationAccess = Annotated[Access, Depends(organisation_access)]
