from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from whatsapp_assistant.api.dependencies import get_session
from whatsapp_assistant.core.security import token_hash
from whatsapp_assistant.db.business import AccessToken, User
from whatsapp_assistant.schemas.business import AuthOut, BusinessCreate, Login, UserOut
from whatsapp_assistant.services import business
from whatsapp_assistant.services.common import DomainError, atomic

router = APIRouter(prefix="/api/v1", tags=["authentication"])
DB = Annotated[Session, Depends(get_session)]
bearer = HTTPBearer(auto_error=False)


def current_user(
    session: DB,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> User:
    from datetime import UTC, datetime

    if credentials is None:
        raise DomainError(401, "Bearer authentication required")
    user = session.scalar(
        select(User)
        .join(
            AccessToken,
            ((AccessToken.user_id == User.id) & (AccessToken.business_id == User.business_id)),
        )
        .where(
            AccessToken.token_hash == token_hash(credentials.credentials),
            AccessToken.expires_at > datetime.now(UTC),
            User.active.is_(True),
        )
    )
    if user is None:
        raise DomainError(401, "Invalid or expired token")
    return user


def owner(user: Annotated[User, Depends(current_user)]) -> User:
    if user.role != "owner":
        raise DomainError(403, "Owner permission required")
    return user


Actor = Annotated[User, Depends(current_user)]
Owner = Annotated[User, Depends(owner)]


@router.post("/businesses", response_model=AuthOut, status_code=201)
def register(payload: BusinessCreate, session: DB):
    return business.register(session, payload)


@router.post("/auth/login", response_model=AuthOut)
def login(payload: Login, session: DB):
    return business.login(session, payload)


@router.get("/auth/me", response_model=UserOut)
def me(user: Actor):
    return user


@router.post("/auth/logout", status_code=204)
def logout(
    session: DB, user: Actor, credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)]
):
    with atomic(session):
        token = session.scalar(
            select(AccessToken).where(
                AccessToken.token_hash == token_hash(credentials.credentials),
                AccessToken.business_id == user.business_id,
            )
        )
        session.delete(token)
